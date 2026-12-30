"""压弯中心线提取、异常点清洗、大径直管段截除与单向弯曲检测截断模块。"""
from __future__ import annotations

import logging
import numpy as np
from scipy.interpolate import BSpline, CubicSpline, PchipInterpolator
from scipy.optimize import lsq_linear, minimize
from scipy.signal import savgol_filter

logger = logging.getLogger(__name__)


def _arc_length(points: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) == 0:
        return np.empty(0, dtype=float)
    if len(pts) == 1:
        return np.zeros(1, dtype=float)
    diffs = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return np.r_[0.0, np.cumsum(diffs)]


def _dedupe_consecutive_points(points: np.ndarray, min_step: float = 1e-6) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) <= 1:
        return pts.copy()
    keep = [pts[0]]
    for pt in pts[1:]:
        if float(np.linalg.norm(pt - keep[-1])) > min_step:
            keep.append(pt)
    return np.asarray(keep, dtype=float)


def _regularize_sparse_centerline(points: np.ndarray) -> np.ndarray:
    """去除粗中心线中为大小头判别插入的过密探针点（如 2–4.5 mm 间距），消除高节点比样条过冲。

    仅对粗采样中心线（点数 >= 6 且中位步长 >= 8 mm）生效；密集 1 mm 测量点原样保留。
    精确首点与末点始终保留。
    """
    pts = _dedupe_consecutive_points(np.asarray(points, dtype=float))
    if len(pts) < 6:
        return pts
    seg_lens = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    med_step = float(np.median(seg_lens))
    if med_step < 8.0:
        return pts
    min_gap = max(5.0, 0.45 * med_step)
    keep = [pts[0]]
    end_pt = pts[-1]
    for pt in pts[1:-1]:
        if float(np.linalg.norm(pt - keep[-1])) < min_gap:
            continue
        if float(np.linalg.norm(end_pt - pt)) < min_gap:
            continue
        keep.append(pt)
    keep.append(end_pt)
    out = np.asarray(keep, dtype=float)
    return out if len(out) >= 4 else pts


def extract_step_true_centerline(step_path: str) -> np.ndarray:
    """从源 STEP 文件按粗截面+法向校正提取真中心线，并转入规范 xOy 系（小径端→大径端）。"""
    from core.pp.tube.brep_sections import read_shape
    from core.pp.tube.canonical import (
        _coarse_step_centerline,
        apply_rigid_transform_points,
        compute_canonical_transform,
        identify_small_end_side,
    )

    shape = read_shape(step_path)
    centers, perims, end_planes = _coarse_step_centerline(shape)
    arc = _arc_length(centers)
    small_side = identify_small_end_side(arc, perims)
    small_normal = None
    if end_planes is not None and len(end_planes) == 2:
        small_normal = end_planes[-1 if small_side == 'end' else 0]['normal']
    tf = compute_canonical_transform(centers, perims, small_end_normal=small_normal)
    canon_centers = apply_rigid_transform_points(centers, tf['R'], tf['t'])
    if tf['small_end_side'] == 'end':
        canon_centers = canon_centers[::-1].copy()
    canon_centers = _regularize_sparse_centerline(canon_centers)
    if len(canon_centers) < 2:
        raise ValueError('从源 STEP 提取的有效真中心线点数不足')
    canon_centers[0] = 0.0
    return canon_centers


def _smooth_points_savgol(pts: np.ndarray) -> np.ndarray:
    """轻度保形 Savitzky-Golay 平滑，固定小径端原点，Z 近零时归零。"""
    n = len(pts)
    if n < 7:
        out = pts.copy()
        out[0] = 0.0
        return out
    max_win = min(11, max(5, n // 4))
    if max_win % 2 == 0:
        max_win -= 1
    if max_win < 5 or max_win >= n:
        out = pts.copy()
        out[0] = 0.0
        return out
    out = np.empty_like(pts, dtype=float)
    for k in range(3):
        out[:, k] = savgol_filter(pts[:, k], window_length=max_win, polyorder=2, mode='interp')
    # 轻微修正使首点严格落回原点且不破坏导数
    out[0] = 0.0
    if float(np.max(np.abs(out[:, 2]))) < 0.1:
        out[:, 2] = 0.0
    return out


def clean_section_centerline(
    sections_full,
    *,
    small_end: str = 'end',
) -> tuple[np.ndarray, np.ndarray, dict]:
    """清洗测量截面形心折线：过滤 needs_review 站位、剔除局部折返突跳并轻度光顺。

    返回 ``(points_can, arc_small, clean_info)``，其中 ``points_can`` 恒处于规范 xOy 系
    （小径端在原点、初始切向 +X、拱起朝 +Y）。
    """
    from core.rfm.processors import canonicalize_centerline_xoy

    valid_items = []
    for idx, sec in enumerate(sections_full or []):
        if not isinstance(sec, dict):
            continue
        pos = sec.get('position')
        if pos is None:
            continue
        try:
            pt = np.asarray(pos, dtype=float)
            s_val = float(sec.get('cumulative_length', idx))
        except (TypeError, ValueError):
            continue
        if pt.shape != (3,) or not np.all(np.isfinite(pt)) or not np.isfinite(s_val):
            continue
        valid_items.append((s_val, idx, pt, str(sec.get('measurement_status') or '')))

    if len(valid_items) < 2:
        raise ValueError('压弯缺少有效中心线截面坐标，请重新读取管件')

    valid_items.sort(key=lambda item: (item[0], item[1]))
    raw_count = len(valid_items)
    removed_review = 0
    removed_spikes = 0

    # 1) 过滤 needs_review 站位（如斜切边界擦边站），保证至少剩余 6 站
    filtered = []
    for i, item in enumerate(valid_items):
        s_val, _idx, _pt, status = item
        if status == 'needs_review' and raw_count >= 8:
            # 端点异常站仅在邻站距其 <= 2.5 mm 时剔除，避免大幅缩短有效长度
            if i == 0:
                if abs(valid_items[1][0] - s_val) <= 2.5:
                    removed_review += 1
                    continue
            elif i == raw_count - 1:
                if abs(s_val - valid_items[-2][0]) <= 2.5:
                    removed_review += 1
                    continue
            else:
                removed_review += 1
                continue
        filtered.append(item)

    if len(filtered) >= 6:
        items = filtered
    else:
        items = valid_items
        removed_review = 0

    pts = np.asarray([it[2] for it in items], dtype=float)
    s_arr = np.asarray([it[0] for it in items], dtype=float)

    # 2) 迭代剔除局部折返/尖刺离群点（最多 3 轮，累计剔除不超过总站数 15%）
    max_spike_total = max(2, int(0.15 * len(pts)))
    for _round in range(3):
        n = len(pts)
        if n < 6 or removed_spikes >= max_spike_total:
            break
        diffs = np.diff(pts, axis=0)
        seg_lens = np.linalg.norm(diffs, axis=1)
        mean_seg = float(np.median(seg_lens)) if len(seg_lens) else 1.0
        drop_mask = np.zeros(n, dtype=bool)
        for i in range(1, n - 1):
            lp = float(seg_lens[i - 1])
            ln = float(seg_lens[i])
            if lp < 1e-9 or ln < 1e-9:
                drop_mask[i] = True
                continue
            cos_a = float(np.dot(diffs[i - 1] / lp, diffs[i] / ln))
            mid = 0.5 * (pts[i - 1] + pts[i + 1])
            dev = float(np.linalg.norm(pts[i] - mid))
            if cos_a < 0.85 or dev > max(0.35, 0.35 * mean_seg):
                drop_mask[i] = True
        if not np.any(drop_mask):
            break
        allowed = max_spike_total - removed_spikes
        drop_indices = np.where(drop_mask)[0]
        if len(drop_indices) > allowed:
            # 优先剔除折返最严重的点
            scores = []
            for i in drop_indices:
                lp = max(float(seg_lens[i - 1]), 1e-9)
                ln = max(float(seg_lens[i]), 1e-9)
                scores.append(float(np.dot(diffs[i - 1] / lp, diffs[i] / ln)))
            order = np.argsort(scores)
            drop_indices = drop_indices[order[:allowed]]
            keep_mask = np.ones(n, dtype=bool)
            keep_mask[drop_indices] = False
        else:
            keep_mask = ~drop_mask
        if int(np.sum(keep_mask)) < 4:
            break
        removed_spikes += int(len(pts) - int(np.sum(keep_mask)))
        pts = pts[keep_mask]
        s_arr = s_arr[keep_mask]

    # 3) 剔除重合点，转入规范 xOy 系（小径端原点、初始切向 +X、拱起朝 +Y）
    pts = _dedupe_consecutive_points(pts)
    if len(pts) < 2:
        raise ValueError('清洗后的有效中心线点数不足，无法生成压弯模型')

    pts_can = canonicalize_centerline_xoy(pts, small_end=small_end)
    # 轻微平滑以消除截面法向噪声
    if len(pts_can) >= 7:
        pts_can = _smooth_points_savgol(pts_can)
        # 确保平滑后仍维持原点与初始切向大致沿 +X
        pts_can[0] = 0.0
    # 剔除首尾沿 +X 发生局部倒退折叠（dx <= 0）的端部外推伪点
    while len(pts_can) >= 4 and float(pts_can[1, 0] - pts_can[0, 0]) <= 0.0:
        pts_can = np.delete(pts_can, 1, axis=0)
    while len(pts_can) >= 4 and float(pts_can[-1, 0] - pts_can[-2, 0]) <= 0.0:
        pts_can = np.delete(pts_can, -1, axis=0)
    pts_can -= pts_can[0].copy()
    arc_small = _arc_length(pts_can)
    clean_info = {
        'raw_count': int(raw_count),
        'kept_count': int(len(pts_can)),
        'removed_needs_review': int(removed_review),
        'removed_spikes': int(removed_spikes),
    }
    return pts_can, arc_small, clean_info


def trim_centerline_large_end(points_small_to_large: np.ndarray, ls_mm: float) -> np.ndarray:
    """从按「小径端 s=0 → 大径端 s=L」排列的中心线末尾精确截除 ls_mm 长度。"""
    pts = _regularize_sparse_centerline(np.asarray(points_small_to_large, dtype=float))
    ls = float(ls_mm or 0.0)
    if len(pts) < 2 or ls <= 1e-6:
        return pts
    arc = _arc_length(pts)
    total = float(arc[-1])
    if ls >= total - 5.0:
        return pts
    target_len = total - ls
    keep = pts[arc < target_len - 1e-9]
    if len(keep) == 0:
        return pts
    if len(pts) >= 4:
        interp = PchipInterpolator(arc, pts, axis=0)
        end_pt = np.asarray(interp(target_len), dtype=float)
    else:
        end_pt = np.asarray([np.interp(target_len, arc, pts[:, k]) for k in range(3)], dtype=float)
    out = np.vstack([keep, end_pt[None, :]])
    return _regularize_sparse_centerline(_dedupe_consecutive_points(out))


def check_and_trim_monotonic_bend(
    points_can: np.ndarray,
    *,
    trim_enabled: bool = True,
    angle_tol_deg: float = 2.0,
    min_reverse_span_mm: float = 4.0,
    sharp_angle_deg: float = 4.0,
    curve_label: str = '中心线',
) -> tuple[np.ndarray, dict]:
    """检测规范 xOy 系中心线从小径端起是否保持单向弯曲（允许前直后弯，禁止反弯/S弯）。

    当检测到后段反弯/折返时：
    - ``trim_enabled=True``：物理截去反弯点 ``s_cut`` 之后的部分，只保留 ``[0, s_cut]``；
    - ``trim_enabled=False``：保留全长不截断，并在 ``message`` 中给出提示。
    """
    pts_in = _regularize_sparse_centerline(np.asarray(points_can, dtype=float))
    if len(pts_in) < 2:
        raise ValueError('中心线点数不足，无法执行单向弯曲检测')
    arc_in = _arc_length(pts_in)
    total_len = float(arc_in[-1])
    if total_len <= 1e-6:
        raise ValueError('中心线总长退化，无法执行单向弯曲检测')
    med_step_in = float(np.median(np.diff(arc_in))) if len(arc_in) >= 2 else 0.0

    # 按约 1.0 mm 均匀重采样（粗中心线用保形 PCHIP + 轻度 SavGol，消除末端过冲与节点折痕）
    n_u = max(4, min(2000, int(np.ceil(total_len / 1.0)) + 1))
    s_u = np.linspace(0.0, total_len, n_u)
    if len(pts_in) >= 4:
        interp = PchipInterpolator(arc_in, pts_in, axis=0)
        pts_u = np.asarray(interp(s_u), dtype=float)
    else:
        pts_u = np.column_stack([np.interp(s_u, arc_in, pts_in[:, k]) for k in range(3)])
    if med_step_in > 3.0 and len(pts_u) >= 15:
        for k in range(3):
            pts_u[:, k] = savgol_filter(pts_u[:, k], window_length=11, polyorder=2, mode='interp')
        pts_u[0] = pts_in[0]
        pts_u[-1] = pts_in[-1]
        if float(np.max(np.abs(pts_u[:, 2]))) < 0.1:
            pts_u[:, 2] = 0.0
    else:
        pts_u[0] = pts_in[0]

    # 计算 xOy 平面内解缠切向角（单位：度）
    dx = np.gradient(pts_u[:, 0], s_u)
    dy = np.gradient(pts_u[:, 1], s_u)
    theta_rad = np.unwrap(np.arctan2(dy, dx))
    theta_deg = np.degrees(theta_rad)
    theta_rel = theta_deg - float(theta_deg[0])
    max_abs_theta = float(np.max(np.abs(theta_rel)))
    max_abs_y = float(np.max(np.abs(pts_u[:, 1] - pts_u[0, 1])))

    # 直管：波动在死区内，直接判定为单向通过
    if max_abs_theta <= float(angle_tol_deg) and max_abs_y <= 0.5:
        return pts_u, {
            'is_monotonic': True,
            'is_straight': True,
            'truncated': False,
            'trim_enabled': bool(trim_enabled),
            'original_length_mm': round(total_len, 3),
            'final_length_mm': round(total_len, 3),
            'cut_station_mm': None,
            'removed_length_mm': 0.0,
            'max_reverse_angle_deg': 0.0,
            'message': '',
        }

    # 主导弯曲方向：取首个超过死区的转角符号
    bend_indices = np.where(np.abs(theta_rel) > float(angle_tol_deg))[0]
    first_bend = int(bend_indices[0]) if len(bend_indices) else int(np.argmax(np.abs(theta_rel)))
    sign = 1.0 if float(theta_rel[first_bend]) >= 0.0 else -1.0
    signed_theta = sign * theta_rel

    peak_val = float(signed_theta[0])
    peak_idx = 0
    cut_idx = None
    for i in range(1, len(s_u)):
        val = float(signed_theta[i])
        if val >= peak_val:
            peak_val = val
            peak_idx = i
            continue
        drop = peak_val - val
        span = float(s_u[i] - s_u[peak_idx])
        if drop > float(angle_tol_deg) and (span >= float(min_reverse_span_mm) or drop >= float(sharp_angle_deg)):
            cut_idx = peak_idx
            break

    if cut_idx is None:
        return pts_u, {
            'is_monotonic': True,
            'is_straight': False,
            'truncated': False,
            'trim_enabled': bool(trim_enabled),
            'original_length_mm': round(total_len, 3),
            'final_length_mm': round(total_len, 3),
            'cut_station_mm': None,
            'removed_length_mm': 0.0,
            'max_reverse_angle_deg': 0.0,
            'message': '',
        }

    s_cut = float(s_u[cut_idx])
    removed = total_len - s_cut
    max_rev = float(np.max(peak_val - signed_theta[cut_idx:]))

    # 极端保护：若反弯位置距起点不足 10 mm 或仅剩尾端不足 1 mm，不做破坏性截断
    can_truncate = s_cut >= 10.0 and removed >= 1.0
    if trim_enabled and can_truncate:
        out_pts = pts_u[:cut_idx + 1].copy()
        final_len = float(_arc_length(out_pts)[-1])
        msg = (
            f'{curve_label}非单向弯曲报警：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
            f'（最大反弯角 {max_rev:.1f}°），已自动截去后段 {removed:.1f} mm，'
            f'保留前段单向弯曲模型（总长 {final_len:.1f} mm）。'
            f'如需保留全长，可关闭「自动截断后段反弯」开关。'
        )
        return out_pts, {
            'is_monotonic': False,
            'is_straight': False,
            'truncated': True,
            'trim_enabled': True,
            'original_length_mm': round(total_len, 3),
            'final_length_mm': round(final_len, 3),
            'cut_station_mm': round(s_cut, 3),
            'removed_length_mm': round(removed, 3),
            'max_reverse_angle_deg': round(max_rev, 2),
            'message': msg,
        }

    msg = (
        f'{curve_label}非单向弯曲提示：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
        f'（最大反弯角 {max_rev:.1f}°），已按手动设置保留全长未截断（{total_len:.1f} mm）。'
    ) if not trim_enabled else (
        f'{curve_label}非单向弯曲提示：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
        f'（最大反弯角 {max_rev:.1f}°），因有效前段或尾段过短未执行截断。'
    )
    return pts_u, {
        'is_monotonic': False,
        'is_straight': False,
        'truncated': False,
        'trim_enabled': bool(trim_enabled),
        'original_length_mm': round(total_len, 3),
        'final_length_mm': round(total_len, 3),
        'cut_station_mm': round(s_cut, 3),
        'removed_length_mm': 0.0,
        'max_reverse_angle_deg': round(max_rev, 2),
        'message': msg,
    }


def extract_step_xoy_profile_lines(step_path: str) -> dict:
    """从原始 STEP 规范化后提取 xOy 上/下外表面型线（JSON 友好字典，含全长未切直管段标记）。"""
    from core.pp.tube.brep_sections import read_shape
    from core.pp.tube.canonical import (
        _coarse_step_centerline,
        compute_canonical_transform,
        identify_small_end_side,
        transform_ocp_shape,
    )
    from core.pp.tube.profile_engine import extract_xoy_profile_lines

    shape = read_shape(step_path)
    centers, perims, end_planes = _coarse_step_centerline(shape)
    arc = _arc_length(centers)
    small_side = identify_small_end_side(arc, perims)
    small_normal = None
    if end_planes is not None and len(end_planes) == 2:
        small_normal = end_planes[-1 if small_side == 'end' else 0]['normal']
    tf = compute_canonical_transform(centers, perims, small_end_normal=small_normal)
    aligned_shape = shape if tf['already_canonical'] else transform_ocp_shape(shape, tf['R'], tf['t'])
    plines = extract_xoy_profile_lines(aligned_shape, profile_reference='shorter')
    return {
        'upper': {
            'length_mm': round(float(plines['upper']['length_mm']), 4),
            'points': plines['upper']['preview_points'],
        },
        'lower': {
            'length_mm': round(float(plines['lower']['length_mm']), 4),
            'points': plines['lower']['preview_points'],
        },
        'reference_mode': plines['reference_mode'],
        'shorter_side': plines['shorter_side'],
        'reference_side': plines['reference_side'],
        'reference_length_mm': round(float(plines['reference_length_mm']), 4),
        'shorter_length_mm': round(float(plines['shorter_length_mm']), 4),
        'longer_length_mm': round(float(plines['longer_length_mm']), 4),
        'includes_straight_segment_mm': 0.0,
        'extracted_from_step': True,
    }


def _extract_profile_points_from_sections(sections_full) -> np.ndarray | None:
    """兼容历史无 profile_lines 字段的算法 A 记录：从 sections_full 提取 profile_point。"""
    items = []
    for idx, sec in enumerate(sections_full or []):
        if not isinstance(sec, dict):
            continue
        if bool(sec.get('end_straight_segment')) or sec.get('station_source') == 'end_straight_segment':
            continue
        pp = sec.get('profile_point')
        if pp is None:
            continue
        try:
            pt = np.asarray(pp, dtype=float)
            s_val = float(sec.get('cumulative_length', idx))
        except (TypeError, ValueError):
            continue
        if pt.shape != (3,) or not np.all(np.isfinite(pt)) or not np.isfinite(s_val):
            continue
        items.append((s_val, idx, pt))
    if len(items) < 2:
        return None
    items.sort(key=lambda item: (item[0], item[1]))
    return np.asarray([it[2] for it in items], dtype=float)


def _align_profile_curve_2d_xoy(points: np.ndarray) -> np.ndarray:
    """纯 2D xOy 刚体对齐（det=+1）：起点平移到原点，初始切向旋转对齐 +X，绝不翻转 Y 上/下侧。"""
    pts = np.asarray(points, dtype=float).copy()
    pts[:, 2] = 0.0
    pts = _dedupe_consecutive_points(pts)
    if len(pts) < 2:
        raise ValueError('基准型线有效点数不足，无法执行 2D 对齐')
    pts -= pts[0].copy()
    arc = _arc_length(pts)
    total = float(arc[-1])
    if total <= 1e-6:
        raise ValueError('基准型线总长退化，无法执行 2D 对齐')
    target_s = min(3.0, 0.25 * total)
    p_ahead = np.array([
        np.interp(target_s, arc, pts[:, 0]),
        np.interp(target_s, arc, pts[:, 1]),
    ], dtype=float)
    norm_t0 = float(np.linalg.norm(p_ahead))
    if norm_t0 < 1e-9:
        p_ahead = pts[1, :2].copy()
        norm_t0 = float(np.linalg.norm(p_ahead))
    if norm_t0 < 1e-9:
        return pts
    angle = -float(np.arctan2(p_ahead[1], p_ahead[0]))
    c, s = float(np.cos(angle)), float(np.sin(angle))
    x_new = c * pts[:, 0] - s * pts[:, 1]
    y_new = s * pts[:, 0] + c * pts[:, 1]
    out = np.column_stack([x_new, y_new, np.zeros(len(pts), dtype=float)])
    out[0] = 0.0
    return out


def prepare_profile_reference_curve(
    profile_lines,
    *,
    side: str = 'auto',
    exclude_large_end_straight: bool = False,
    ls_mm: float = 0.0,
    end_straight_segments=None,
    sections_full=None,
) -> tuple[np.ndarray, dict]:
    """解析并对齐压弯链路二基准型线（纯 xOy 2D 刚体对齐，绝不翻转上下型线）。"""
    side_norm = str(side or 'auto').strip().lower()
    if side_norm not in ('auto', 'upper', 'lower'):
        raise ValueError(f'无效的基准型线选项：{side}（可选 auto / upper / lower）')

    pl = profile_lines if isinstance(profile_lines, dict) else {}
    if side_norm == 'auto':
        cand = str(pl.get('reference_side') or pl.get('shorter_side') or 'lower').strip().lower()
        resolved_side = cand if cand in ('upper', 'lower') else 'lower'
    else:
        resolved_side = side_norm

    raw_pts = None
    side_entry = pl.get(resolved_side)
    if isinstance(side_entry, dict) and side_entry.get('points'):
        try:
            arr = np.asarray(side_entry['points'], dtype=float)
            if arr.ndim == 2 and arr.shape[1] == 3 and len(arr) >= 2 and np.all(np.isfinite(arr)):
                raw_pts = arr
        except (TypeError, ValueError):
            raw_pts = None

    if raw_pts is None:
        raw_pts = _extract_profile_points_from_sections(sections_full)

    if raw_pts is None or len(raw_pts) < 2:
        side_cn = '上型线 (+Y)' if resolved_side == 'upper' else '下型线 (-Y)'
        raise ValueError(
            f'缺少可用的{side_cn}点列数据，请确认源记录为算法 A 或已关联原始 STEP 文件。'
        )

    pts = raw_pts.copy()
    pts[:, 2] = 0.0
    pts = _dedupe_consecutive_points(pts)
    if len(pts) < 2:
        raise ValueError('基准型线去重后点数不足，无法生成压弯模型')

    # 统一排成「小径端 → 大径端」（规范 xOy 系下小径端在 x≈0，大径端在 +X）
    if float(pts[0, 0]) > float(pts[-1, 0]):
        pts = pts[::-1].copy()

    body_only_trimmed_mm = float(pl.get('includes_straight_segment_mm') or 0.0)
    ls_val = max(0.0, float(ls_mm or 0.0))
    straight_op = 'full_as_is'
    straight_extended_mm = 0.0
    straight_trimmed_mm = 0.0

    if body_only_trimmed_mm > 1e-6:
        if exclude_large_end_straight:
            straight_op = 'already_body_only'
        else:
            extend_len = ls_val if ls_val > 1e-6 else body_only_trimmed_mm
            t_end = pts[-1] - pts[-2]
            t_end[2] = 0.0
            t_end_norm = float(np.linalg.norm(t_end))
            t_end = (t_end / t_end_norm) if t_end_norm > 1e-9 else np.array([1.0, 0.0, 0.0], dtype=float)
            ext_dir = None
            le_meta = (end_straight_segments or {}).get('large_end') if isinstance(end_straight_segments, dict) else None
            if isinstance(le_meta, dict) and le_meta.get('axis'):
                try:
                    ax = -np.asarray(le_meta['axis'], dtype=float).reshape(3)
                    ax[2] = 0.0
                    ax_norm = float(np.linalg.norm(ax))
                    if ax_norm > 1e-9:
                        ax /= ax_norm
                        if float(np.dot(ax, t_end)) > 0.0:
                            ext_dir = ax
                except (TypeError, ValueError):
                    ext_dir = None
            if ext_dir is None:
                ext_dir = t_end
            n_ext = max(1, int(np.ceil(extend_len / 1.0)))
            ds = np.linspace(0.0, extend_len, n_ext + 1)[1:]
            tail = pts[-1][None, :] + ds[:, None] * ext_dir[None, :]
            pts = np.vstack([pts, tail])
            straight_op = 'extended_large_straight'
            straight_extended_mm = float(extend_len)
    elif exclude_large_end_straight and ls_val > 1e-6:
        before_len = float(_arc_length(pts)[-1])
        pts = trim_centerline_large_end(pts, ls_val)
        after_len = float(_arc_length(pts)[-1])
        straight_op = 'trimmed_large_straight'
        straight_trimmed_mm = max(0.0, before_len - after_len)

    pts_aligned = _align_profile_curve_2d_xoy(pts)
    profile_len = float(_arc_length(pts_aligned)[-1])
    side_label = '上型线 (+Y)' if resolved_side == 'upper' else '下型线 (-Y)'
    side_short = '上' if resolved_side == 'upper' else '下'
    meta = {
        'requested_side': side_norm,
        'resolved_side': resolved_side,
        'side_label': side_label,
        'side_short': side_short,
        'straight_op': straight_op,
        'profile_length_mm': round(profile_len, 3),
        'straight_extended_mm': round(straight_extended_mm, 3),
        'straight_trimmed_mm': round(straight_trimmed_mm, 3),
    }
    return pts_aligned, meta


def offset_sections_from_profile_curve(
    p_scaled: np.ndarray,
    grid: np.ndarray,
    dims: np.ndarray,
    horizontal: np.ndarray,
    *,
    side: str,
    bend_percent: float = 100,
) -> tuple[np.ndarray, np.ndarray, dict]:
    """按基准型线外壁相切贴靠生成截面中心与法向，并执行内弯曲率自交保护。

    - ``side='lower'``（下型线 -Y 侧）：内法向 ``N_in = (-Ty, +Tx, 0)``，向内弯曲曲率 ``+dθ/ds``；
    - ``side='upper'``（上型线 +Y 侧）：内法向 ``N_in = (+Ty, -Tx, 0)``，向内弯曲曲率 ``-dθ/ds``。
    """
    pts = np.asarray(p_scaled, dtype=float).copy()
    g = np.asarray(grid, dtype=float)
    ax = np.asarray(dims, dtype=float)
    horz = np.asarray(horizontal, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2:
        raise ValueError('基准型线点列无效，无法执行外壁贴靠偏置')
    if len(g) != len(pts) or len(ax) != len(pts) or len(horz) != len(pts):
        raise ValueError('基准型线、站位网格与截面尺寸长度不一致')
    if side not in ('upper', 'lower'):
        raise ValueError(f'未知的基准型线侧别：{side}')

    pts[:, 2] = 0.0
    tx = np.gradient(pts[:, 0], g)
    ty = np.gradient(pts[:, 1], g)
    tn = np.hypot(tx, ty)
    if np.any(tn <= 1e-12) or not np.all(np.isfinite(tn)):
        raise ValueError('基准型线存在退化切向，无法计算截面法向')
    normals = np.column_stack([tx / tn, ty / tn, np.zeros(len(pts), dtype=float)])

    if side == 'lower':
        n_in = np.column_stack([-normals[:, 1], normals[:, 0], np.zeros(len(pts), dtype=float)])
    else:
        n_in = np.column_stack([normals[:, 1], -normals[:, 0], np.zeros(len(pts), dtype=float)])

    # 逐站计算局部正交基 (u, v)，用椭圆支持函数求 xOy 平面内法向精确半轴 r_in
    r_in = np.empty(len(pts), dtype=float)
    for i in range(len(pts)):
        n_vec = normals[i]
        u_vec = horz[i] - n_vec * float(np.dot(horz[i], n_vec))
        u_norm = float(np.linalg.norm(u_vec))
        if u_norm <= 1e-9:
            alt = np.array([0.0, 0.0, 1.0]) if abs(float(n_vec[2])) <= 0.9 else np.array([0.0, 1.0, 0.0])
            u_vec = alt - n_vec * float(np.dot(alt, n_vec))
            u_norm = float(np.linalg.norm(u_vec))
        u_vec /= u_norm
        v_vec = np.cross(n_vec, u_vec)
        a_i, b_i = float(ax[i, 0]), float(ax[i, 1])
        r_in[i] = float(np.hypot(a_i * float(np.dot(u_vec, n_in[i])), b_i * float(np.dot(v_vec, n_in[i]))))

    theta = np.unwrap(np.arctan2(normals[:, 1], normals[:, 0]))
    kappa_signed = np.gradient(theta, g)
    kappa_in = kappa_signed if side == 'lower' else -kappa_signed

    centers = pts + r_in[:, None] * n_in
    shift = centers[0].copy()
    centers -= shift

    center_margin = 1.0 - kappa_in * r_in
    wall_margin = 1.0 - 2.0 * kappa_in * r_in
    if len(centers) >= 2:
        t_mid = 0.5 * (normals[:-1] + normals[1:])
        t_mid_norm = np.maximum(np.linalg.norm(t_mid, axis=1), 1e-12)
        t_mid /= t_mid_norm[:, None]
        step_fwd = np.sum(np.diff(centers, axis=0) * t_mid, axis=1)
        min_step_fwd = float(np.min(step_fwd))
        bad_step_idx = int(np.argmin(step_fwd))
    else:
        min_step_fwd = 1.0
        bad_step_idx = 0

    min_c_idx = int(np.argmin(center_margin))
    min_w_idx = int(np.argmin(wall_margin))
    min_c_margin = float(center_margin[min_c_idx])
    min_w_margin = float(wall_margin[min_w_idx])

    if min_c_margin <= 0.05 or min_w_margin <= 0.05 or min_step_fwd <= 0.0:
        if min_c_margin <= 0.05:
            idx_bad = min_c_idx
        elif min_w_margin <= 0.05:
            idx_bad = min_w_idx
        else:
            idx_bad = bad_step_idx
        s_bad = float(g[idx_bad])
        r_bad = float(r_in[idx_bad])
        k_bad = abs(float(kappa_in[idx_bad]))
        r_bend = (1.0 / k_bad) if k_bad > 1e-9 else float('inf')
        side_cn = '上型线 (+Y)' if side == 'upper' else '下型线 (-Y)'
        other_cn = '下型线 (-Y)' if side == 'upper' else '上型线 (+Y)'
        raise ValueError(
            f'链路二内弯自交阻断：{side_cn}在距小径端 {s_bad:.1f} mm 处向管内弯曲过急'
            f'（局部弯曲半径 {r_bend:.1f} mm，截面 xOy 半轴 {r_bad:.1f} mm / 全径 {2.0 * r_bad:.1f} mm，'
            f'当前弯度 {int(round(float(bend_percent)))}%），'
            f'继续生成会导致对侧管壁折返自交。请开启「自动截断后段反弯」、改选{other_cn}或调小弯度。'
        )

    max_kappa_in = float(np.max(kappa_in))
    min_bend_radius = (1.0 / max_kappa_in) if max_kappa_in > 1e-9 else None
    offset_info = {
        'min_center_margin': round(min_c_margin, 4),
        'min_wall_margin': round(min_w_margin, 4),
        'min_step_fwd_mm': round(min_step_fwd, 4),
        'min_bend_radius_mm': round(float(min_bend_radius), 2) if min_bend_radius is not None else None,
        'max_r_in_mm': round(float(np.max(r_in)), 3),
        'r_in_start_mm': round(float(r_in[0]), 3),
        'r_in_end_mm': round(float(r_in[-1]), 3),
        'origin_shift_y_mm': round(float(-shift[1]), 3),
    }
    return centers, normals, offset_info


def _compute_y_isocline_angles(
    grid: np.ndarray,
    spine_pts: np.ndarray,
    radii: np.ndarray,
    *,
    mode: str,
    side: str = 'lower',
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """解析估算 UG Y 向 0° 等斜度曲线（n_surf · e_y = 0）与中心线的解缠切向角（单位：度）。"""
    g = np.asarray(grid, dtype=float)
    sp = np.asarray(spine_pts, dtype=float)
    r = np.asarray(radii, dtype=float)
    tx = np.gradient(sp[:, 0], g)
    ty = np.gradient(sp[:, 1], g)
    tn = np.maximum(np.hypot(tx, ty), 1e-12)
    t_vec = np.column_stack([tx / tn, ty / tn, np.zeros(len(g), dtype=float)])
    n_up = np.column_stack([-t_vec[:, 1], t_vec[:, 0], np.zeros(len(g), dtype=float)])
    theta_s = np.unwrap(np.arctan2(t_vec[:, 1], t_vec[:, 0]))
    kappa_s = np.gradient(theta_s, g)
    dr = np.gradient(r, g)
    tan_t = np.tan(np.clip(theta_s, -1.35, 1.35))

    if mode == 'profile':
        sigma = 1.0 if side == 'lower' else -1.0
        centers = sp + (sigma * r)[:, None] * n_up
        c = np.clip(dr * tan_t / np.maximum(1.0 - sigma * dr * tan_t, 0.2), -0.95, 0.95)
        for _ in range(4):
            f = (1.0 - kappa_s * r * (sigma + c)) * c - dr * (1.0 + sigma * c) * tan_t
            df = (1.0 - kappa_s * r * (sigma + 2.0 * c)) - sigma * dr * tan_t
            c = np.clip(c - f / np.where(np.abs(df) > 1e-6, df, 1.0), -0.95, 0.95)
    else:
        centers = sp.copy()
        c = np.clip(dr * tan_t, -0.95, 0.95)
        for _ in range(4):
            f = (1.0 - kappa_s * r * c) * c - dr * tan_t
            df = 1.0 - 2.0 * kappa_s * r * c
            c = np.clip(c - f / np.where(np.abs(df) > 1e-6, df, 1.0), -0.95, 0.95)

    p_iso = centers + (r * c)[:, None] * n_up
    dx_iso = np.gradient(p_iso[:, 0], g)
    dy_iso = np.gradient(p_iso[:, 1], g)
    th_iso = np.degrees(np.unwrap(np.arctan2(dy_iso, dx_iso)))
    dx_c = np.gradient(centers[:, 0], g)
    dy_c = np.gradient(centers[:, 1], g)
    th_c = np.degrees(np.unwrap(np.arctan2(dy_c, dx_c)))
    return th_iso, th_c, p_iso


def smooth_large_end_isocline_perimeter(
    grid: np.ndarray,
    spine_pts: np.ndarray,
    perimeters: np.ndarray,
    *,
    mode: str = 'profile',
    side: str = 'lower',
    perimeter_offset_mm: float = 0.0,
    drop_tol_deg: float = 1.0,
    decay_tau_mm: float = 15.0,
    warn_delta_p_mm: float = 10.0,
    warn_span_pct: float = 25.0,
) -> tuple[np.ndarray, dict]:
    """大端 Y 向 0° 等斜度曲线及中心线的 C² 缓衰减保凸/保凹平滑自动修正。

    保留锚点 s0 之前全部站位的周长绝对不变；仅当尾部 [65%, 100%] 检测到方向回折超过
    ``drop_tol_deg`` 时，从拐点前光滑锚点做指数衰减 C² 延顺（允许略扩或略缩周长）。
    """
    g = np.asarray(grid, dtype=float)
    sp = np.asarray(spine_pts, dtype=float)
    p_in = np.asarray(perimeters, dtype=float)
    total_len = float(g[-1] - g[0]) if len(g) >= 2 else 0.0
    if len(g) < 10 or total_len < 10.0:
        return p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': 0.0,
            'after_max_drop_deg': 0.0,
            'warning': '',
            'reason': '站位数或管长不足，跳过修正',
        }

    offset = float(perimeter_offset_mm or 0.0)
    n_u = max(20, min(2500, int(round(total_len)) + 1))
    s_u = np.linspace(float(g[0]), float(g[-1]), n_u)
    sp_u = np.column_stack([np.interp(s_u, g, sp[:, k]) for k in range(3)])
    r_raw_u = np.interp(s_u, g, (p_in + offset) / (2.0 * np.pi))

    win = min(7, n_u if n_u % 2 == 1 else n_u - 1)
    r_det = savgol_filter(r_raw_u, window_length=win, polyorder=2) if win >= 5 else r_raw_u.copy()
    th_iso, th_c, _ = _compute_y_isocline_angles(s_u, sp_u, r_det, mode=mode, side=side)
    th_iso_rel = th_iso - float(th_iso[0])
    th_c_rel = th_c - float(th_c[0])

    # 主导凹凸方向取前 92% 管长内的最大偏角符号（+1 凸：导数递增；-1 凹：导数递减）
    end_ref = max(5, int(0.92 * n_u))
    peak_ref = int(np.argmax(np.abs(th_iso_rel[:end_ref])))
    conv_sign = 1.0 if float(th_iso_rel[peak_ref]) >= 0.0 else -1.0
    signed_iso = conv_sign * th_iso_rel
    signed_c = conv_sign * th_c_rel

    tail_start = max(5, int(0.65 * n_u))
    drops_iso = np.maximum.accumulate(signed_iso) - signed_iso
    drops_c = np.maximum.accumulate(signed_c) - signed_c
    before_drop_iso = float(np.max(drops_iso[tail_start:]))
    before_drop_c = float(np.max(drops_c[tail_start:])) if mode == 'profile' else 0.0
    before_max_drop = max(before_drop_iso, before_drop_c)

    if before_max_drop <= float(drop_tol_deg):
        return p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': round(before_max_drop, 2),
            'after_max_drop_deg': round(before_max_drop, 2),
            'warning': '',
            'reason': '大端等斜度曲线已光滑单调，无需修正',
        }

    # 定位尾部首次超阈值回落点及其前方的光滑峰点
    bad_thresh = 0.8 * float(drop_tol_deg)
    combined_drops = np.maximum(drops_iso, drops_c) if mode == 'profile' else drops_iso
    bad_tail = np.where(combined_drops[tail_start:] > bad_thresh)[0]
    first_bad = int(bad_tail[0]) + tail_start if len(bad_tail) else (n_u - 1)
    idx_peak = int(np.argmax(signed_iso[:first_bad + 1])) if before_drop_iso >= before_drop_c else int(np.argmax(signed_c[:first_bad + 1]))
    base_idx_fix = max(5, idx_peak - 3)

    tau = max(1.0, float(decay_tau_mm))
    r_floor = max(1.0, 0.3 * float(np.min(r_raw_u)))
    best = None

    for attempt in range(3):
        idx_fix = max(5, base_idx_fix - attempt * 3)
        if idx_fix >= n_u - 1:
            continue
        s0 = float(s_u[idx_fix])
        r0 = float(r_raw_u[idx_fix])
        win_lo = max(0, idx_fix - 12)
        ds_fit = s_u[win_lo:idx_fix + 1] - s0
        y_fit = r_raw_u[win_lo:idx_fix + 1] - r0
        if len(ds_fit) < 3:
            continue
        mat = np.column_stack([ds_fit, 0.5 * ds_fit ** 2])
        sol, _, _, _ = np.linalg.lstsq(mat, y_fit, rcond=None)
        v0 = float(sol[0])
        a0_raw = float(np.clip(sol[1], -0.005, 0.005))

        candidates = []
        for a_cand in (a0_raw, max(0.0, a0_raw), min(0.0, a0_raw), 0.0):
            if not any(abs(a_cand - prev) < 1e-9 for prev in candidates):
                candidates.append(a_cand)

        ds = s_u[idx_fix:] - s0
        for a_cand in candidates:
            r_cand = r_raw_u.copy()
            r_cand[idx_fix:] = r0 + v0 * ds + a_cand * tau * (ds - tau * (1.0 - np.exp(-ds / tau)))
            if float(np.min(r_cand)) <= r_floor or not np.all(np.isfinite(r_cand)):
                continue
            th_iso_a, th_c_a, _ = _compute_y_isocline_angles(s_u, sp_u, r_cand, mode=mode, side=side)
            s_iso_a = conv_sign * (th_iso_a - float(th_iso_a[0]))
            s_c_a = conv_sign * (th_c_a - float(th_c_a[0]))
            d_iso_a = float(np.max((np.maximum.accumulate(s_iso_a) - s_iso_a)[tail_start:]))
            d_c_a = float(np.max((np.maximum.accumulate(s_c_a) - s_c_a)[tail_start:])) if mode == 'profile' else 0.0
            after_drop = max(d_iso_a, d_c_a)
            # 优先选择回折角 <= 1.0° 且最接近原始拟合曲率 a0_raw、且锚点最靠后的最小侵入解
            score = (
                0 if after_drop <= float(drop_tol_deg) else 1,
                round(after_drop, 2) if after_drop > float(drop_tol_deg) else 0.0,
                abs(a_cand - a0_raw),
                attempt,
            )
            if best is None or score < best[0]:
                best = (score, idx_fix, s0, v0, a_cand, after_drop, r_cand)

        if best is not None and best[5] <= 1.2:
            break

    if best is None:
        return p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': round(before_max_drop, 2),
            'after_max_drop_deg': round(before_max_drop, 2),
            'warning': '',
            'reason': '未能找到合法的保凸/保凹延顺解，保留原周长',
        }

    _score, idx_fix, s0, v0, a_used, after_drop, r_new_u = best
    # 若修正后回折角未明显改善，保持原样避免无效改动
    if after_drop >= before_max_drop - 0.1:
        return p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': round(before_max_drop, 2),
            'after_max_drop_deg': round(before_max_drop, 2),
            'warning': '',
            'reason': '延顺修正未进一步改善尾部单调性，保留原周长',
        }

    delta_r_u = r_new_u - r_raw_u
    delta_r_grid = np.interp(g, s_u, delta_r_u)
    delta_r_grid[g < s0 - 1e-9] = 0.0
    p_new = p_in + 2.0 * np.pi * delta_r_grid
    # 安全防线：周长必须严格为正
    p_new = np.maximum(p_new, np.maximum(1.0, 0.3 * float(np.min(p_in))))

    s_end = float(g[-1])
    fix_span = max(0.0, s_end - s0)
    fix_ratio_pct = (100.0 * fix_span / total_len) if total_len > 1e-9 else 0.0
    max_dr_idx = int(np.argmax(np.abs(delta_r_grid)))
    max_delta_r = float(delta_r_grid[max_dr_idx])
    end_delta_r = float(delta_r_grid[-1])
    max_delta_p = float(2.0 * np.pi * max_delta_r)
    end_delta_p = float(2.0 * np.pi * end_delta_r)
    direction_label = '扩大' if end_delta_p >= 0.0 else '缩小'
    convexity = 'convex' if conv_sign > 0 else 'concave'
    convexity_label = '凸函数（导数单调递增）' if conv_sign > 0 else '凹函数（导数单调递减）'

    warn_parts = []
    if abs(max_delta_p) > float(warn_delta_p_mm):
        warn_parts.append(f'最大周长改变量 {max_delta_p:+.2f} mm 超过提示阈值 ±{float(warn_delta_p_mm):.1f} mm')
    if fix_ratio_pct > float(warn_span_pct):
        warn_parts.append(f'修正区间占比 {fix_ratio_pct:.1f}% 超过提示阈值 {float(warn_span_pct):.1f}%')
    warning = (
        f'大端等斜度平滑修正幅度偏大（{"，".join(warn_parts)}），请人工复核大径端口径变化是否满足工艺要求。'
        if warn_parts else ''
    )

    info = {
        'applied': True,
        'convexity': convexity,
        'convexity_label': convexity_label,
        'fix_start_mm': round(s0, 3),
        'fix_end_mm': round(s_end, 3),
        'fix_span_mm': round(fix_span, 3),
        'fix_ratio_pct': round(fix_ratio_pct, 2),
        'anchor_slope_dr_ds': round(v0, 5),
        'anchor_accel_d2r_ds2': round(a_used, 6),
        'max_delta_r_mm': round(max_delta_r, 3),
        'end_delta_r_mm': round(end_delta_r, 3),
        'max_delta_p_mm': round(max_delta_p, 3),
        'end_delta_p_mm': round(end_delta_p, 3),
        'direction_label': direction_label,
        'before_max_drop_deg': round(before_max_drop, 2),
        'after_max_drop_deg': round(after_drop, 2),
        'warning': warning,
    }
    return p_new, info


def _build_quad_bspline_matrices(s_grid: np.ndarray, n_basis: int = 15) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """在 s_grid ∈ [0, L] 上构造均匀节点二次 B 样条基矩阵 B 及一/二阶原函数矩阵 I1、I2。"""
    s_arr = np.asarray(s_grid, dtype=float)
    total_len = float(s_arr[-1])
    k = 2
    n_int = n_basis - k - 1
    internal = np.linspace(0.0, total_len, n_int + 2)[1:-1]
    knots = np.r_[np.zeros(k + 1), internal, np.full(k + 1, total_len)]
    m_pts = len(s_arr)
    mat_b = np.zeros((m_pts, n_basis), dtype=float)
    mat_i1 = np.zeros((m_pts, n_basis), dtype=float)
    mat_i2 = np.zeros((m_pts, n_basis), dtype=float)
    for j in range(n_basis):
        coeff = np.zeros(n_basis, dtype=float)
        coeff[j] = 1.0
        sp = BSpline(knots, coeff, k)
        sp_i1 = sp.antiderivative(1)
        sp_i2 = sp.antiderivative(2)
        mat_b[:, j] = sp(s_arr)
        mat_i1[:, j] = sp_i1(s_arr) - sp_i1(0.0)
        mat_i2[:, j] = sp_i2(s_arr) - sp_i2(0.0) - sp_i1(0.0) * s_arr
    return mat_b, mat_i1, mat_i2


def _four_curve_angles_xoy(
    s_grid: np.ndarray,
    theta_sp: np.ndarray,
    kappa_sp: np.ndarray,
    r: np.ndarray,
    dr: np.ndarray,
    *,
    mode: str = 'centerline',
    side: str = 'lower',
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """解析计算 xOy 平面内四条特征线（center, upper, lower, y_isocline）的解缠切向角（弧度）。"""
    tan_t = np.tan(np.clip(theta_sp, -1.42, 1.42))
    if mode == 'centerline':
        th_c = theta_sp
        th_up = theta_sp + np.arctan2(dr, np.maximum(1.0 - kappa_sp * r, 1e-4))
        th_lo = theta_sp - np.arctan2(dr, np.maximum(1.0 + kappa_sp * r, 1e-4))
        c = np.clip(dr * tan_t, -0.98, 0.98)
        for _ in range(5):
            f = (1.0 - kappa_sp * r * c) * c - dr * tan_t
            df = 1.0 - 2.0 * kappa_sp * r * c
            c = np.clip(c - f / np.where(np.abs(df) > 1e-6, df, 1.0), -0.98, 0.98)
        h = r * c
        dh = np.gradient(h, s_grid)
        th_iso = theta_sp + np.arctan2(dh, np.maximum(1.0 - kappa_sp * h, 1e-4))
    else:
        sigma = 1.0 if side == 'lower' else -1.0
        th_ref = theta_sp
        th_c = theta_sp + np.arctan2(sigma * dr, np.maximum(1.0 - sigma * kappa_sp * r, 1e-4))
        th_opp = theta_sp + np.arctan2(2.0 * sigma * dr, np.maximum(1.0 - 2.0 * sigma * kappa_sp * r, 1e-4))
        th_lo, th_up = (th_ref, th_opp) if side == 'lower' else (th_opp, th_ref)
        c = np.clip(dr * tan_t / np.maximum(1.0 - sigma * dr * tan_t, 0.2), -0.98, 0.98)
        for _ in range(5):
            f = (1.0 - kappa_sp * r * (sigma + c)) * c - dr * (1.0 + sigma * c) * tan_t
            df = (1.0 - kappa_sp * r * (sigma + 2.0 * c)) - sigma * dr * tan_t
            c = np.clip(c - f / np.where(np.abs(df) > 1e-6, df, 1.0), -0.98, 0.98)
        h = r * (sigma + c)
        dh = np.gradient(h, s_grid)
        th_iso = theta_sp + np.arctan2(dh, np.maximum(1.0 - kappa_sp * h, 1e-4))
    return th_c, th_up, th_lo, th_iso


def _dominant_curve_sign(theta_arr: np.ndarray) -> float:
    """判定单条特征曲线切向角的主导单调符号（+1 凸递增 / -1 凹递减 / 0 平直）。"""
    delta = float(theta_arr[-1] - theta_arr[0])
    mx = float(np.max(theta_arr) - theta_arr[0])
    mn = float(theta_arr[0] - np.min(theta_arr))
    if max(mx, mn) < np.radians(0.04):
        return 0.0
    if abs(delta) > np.radians(0.2):
        return 1.0 if delta > 0.0 else -1.0
    return 1.0 if mx >= mn else -1.0


def _curve_reversals_deg(signs: list[float], curves: tuple[np.ndarray, ...]) -> list[float]:
    revs: list[float] = []
    for sg, arr in zip(signs, curves):
        if sg == 0.0:
            revs.append(0.0)
        else:
            s_deg = np.degrees(sg * (arr - arr[0]))
            revs.append(float(np.max(np.maximum.accumulate(s_deg) - s_deg)))
    return revs


def _integrate_spine_xy(s_grid: np.ndarray, theta_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ds = np.diff(s_grid)
    cos_t = np.cos(theta_arr)
    sin_t = np.sin(theta_arr)
    cx = np.r_[0.0, np.cumsum(0.5 * (cos_t[:-1] + cos_t[1:]) * ds)]
    cy = np.r_[0.0, np.cumsum(0.5 * (sin_t[:-1] + sin_t[1:]) * ds)]
    return cx, cy


def regularize_bending_four_curves(
    grid: np.ndarray,
    raw_spine_pts: np.ndarray,
    perimeters: np.ndarray,
    *,
    mode: str = 'centerline',
    side: str = 'lower',
    bend_percent: float = 100.0,
    perimeter_offset_mm: float = 0.0,
    rev_tol_deg: float = 0.03,
    warn_xy_dev_mm: float = 2.5,
    warn_delta_p_mm: float = 10.0,
) -> tuple[np.ndarray, np.ndarray, dict]:
    """压弯四线（中心线、上型线、下型线、Y 向 0° 等斜度曲线）C² 保凸/保凹联合光滑求解器。

    - 若原始几何四线回折角已 <= ``rev_tol_deg`` 且曲率平滑，直接零侵入返回缩放脊线与原周长；
    - 否则用均匀节点二次 B 样条联合拟合非负/非正曲率脊线与保凸外径母线 R(s)，
      并通过四线单调铰链惩罚精修，使每条曲线各自全程二阶导数恒号（零拐点、无大端下钩）。
    """
    from core.rfm.processors import scale_centerline_curvature

    g = np.asarray(grid, dtype=float)
    p_in = np.asarray(perimeters, dtype=float)
    total_len = float(g[-1] - g[0]) if len(g) >= 2 else 0.0
    bp = float(bend_percent)
    bend_scale = bp / 100.0
    offset = float(perimeter_offset_mm or 0.0)
    r_out_raw = (p_in + offset) / (2.0 * np.pi)

    pts_clean = (
        _regularize_sparse_centerline(np.asarray(raw_spine_pts, dtype=float))
        if mode == 'centerline'
        else _dedupe_consecutive_points(np.asarray(raw_spine_pts, dtype=float))
    )
    if len(g) < 6 or total_len < 10.0 or len(pts_clean) < 2:
        arc_raw = _arc_length(pts_clean)
        s_map = (g / max(total_len, 1e-9)) * float(arc_raw[-1]) if total_len > 1e-9 else g
        sp_fb = np.column_stack([np.interp(s_map, arc_raw, pts_clean[:, k]) for k in range(3)])
        sp_fb = scale_centerline_curvature(sp_fb, bp, zero_axis='x')
        sp_fb[:, 2] = 0.0
        return sp_fb, p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': 0.0,
            'after_max_drop_deg': 0.0,
            'before_reversals_deg': {'center': 0.0, 'upper': 0.0, 'lower': 0.0, 'y_isocline': 0.0},
            'after_reversals_deg': {'center': 0.0, 'upper': 0.0, 'lower': 0.0, 'y_isocline': 0.0},
            'max_spine_xy_dev_mm': 0.0,
            'max_delta_r_mm': 0.0,
            'end_delta_r_mm': 0.0,
            'max_delta_p_mm': 0.0,
            'end_delta_p_mm': 0.0,
            'warning': '',
            'reason': '站位数或管长不足，跳过联合保凸光滑',
        }

    s_out = g - float(g[0])
    m_opt = max(141, min(301, int(round(total_len / 2.2)) + 1))
    s_grid = np.linspace(0.0, total_len, m_opt)
    ds = np.diff(s_grid)
    r_target = np.interp(s_grid, s_out, r_out_raw)

    arc_raw = _arc_length(pts_clean)
    s_map_grid = (s_grid / max(total_len, 1e-9)) * float(arc_raw[-1])
    if len(pts_clean) >= 4:
        pts_interp = np.asarray(PchipInterpolator(arc_raw, pts_clean[:, :2], axis=0)(s_map_grid), dtype=float)
    else:
        pts_interp = np.column_stack([np.interp(s_map_grid, arc_raw, pts_clean[:, k]) for k in range(2)])
    pts_interp -= pts_interp[0].copy()

    # Step 0: 在 1.0 mm 细网格上做零侵入直通检测
    n_chk = max(101, min(1001, int(round(total_len)) + 1))
    s_chk = np.linspace(0.0, total_len, n_chk)
    r_chk = np.interp(s_chk, s_out, r_out_raw)
    dx_r = np.gradient(pts_interp[:, 0], s_grid)
    dy_r = np.gradient(pts_interp[:, 1], s_grid)
    th_raw = np.unwrap(np.arctan2(dy_r, dx_r))
    th_raw -= float(th_raw[0])

    th_chk = bend_scale * np.interp(s_chk, s_grid, th_raw)
    kap_chk = np.gradient(th_chk, s_chk)
    dr_chk = np.gradient(r_chk, s_chk)
    c_chk = _four_curve_angles_xoy(s_chk, th_chk, kap_chk, r_chk, dr_chk, mode=mode, side=side)
    signs_chk = [_dominant_curve_sign(a) for a in c_chk]
    revs_before = _curve_reversals_deg(signs_chk, c_chk)
    before_max_drop = float(max(revs_before))
    curve_names = ('center', 'upper', 'lower', 'y_isocline')
    before_map = {k: round(float(v), 3) for k, v in zip(curve_names, revs_before)}

    if before_max_drop <= float(rev_tol_deg) and float(np.max(np.abs(np.diff(kap_chk)))) < 5e-4:
        s_map_out = (s_out / max(total_len, 1e-9)) * float(arc_raw[-1])
        sp_out = np.column_stack([np.interp(s_map_out, arc_raw, pts_clean[:, k]) for k in range(3)])
        sp_out = scale_centerline_curvature(sp_out, bp, zero_axis='x')
        sp_out[:, 2] = 0.0
        return sp_out, p_in.copy(), {
            'applied': False,
            'before_max_drop_deg': round(before_max_drop, 2),
            'after_max_drop_deg': round(before_max_drop, 2),
            'before_reversals_deg': before_map,
            'after_reversals_deg': dict(before_map),
            'max_spine_xy_dev_mm': 0.0,
            'max_delta_r_mm': 0.0,
            'end_delta_r_mm': 0.0,
            'max_delta_p_mm': 0.0,
            'end_delta_p_mm': 0.0,
            'warning': '',
            'reason': '四条特征曲线已光滑单调，无需修正',
        }

    # Step 1: 脊线非负/非正曲率二次 B 样条拟合（免疫尾部 6% 端盖探针突跳）
    nb = 15
    mat_b, mat_i1, mat_i2 = _build_quad_bspline_matrices(s_grid, n_basis=nb)
    d_nb = np.eye(nb - 1, nb, k=1) - np.eye(nb - 1, nb, k=0)

    end_94 = max(5, int(0.94 * m_opt))
    max_th_int = max(
        0.05,
        1.25 * float(np.max(np.abs(th_raw[:end_94]))),
        float(np.abs(th_raw[-1])) + np.radians(4.0),
    )
    ub_w = min(0.025, 5.0 * max_th_int / max(total_len, 10.0))

    y_span = float(np.max(np.abs(pts_interp[:, 1])))
    th_span = float(np.max(np.abs(th_raw)))
    if y_span < 0.12 and np.degrees(th_span) < 0.4:
        s_th = 0.0
        w_opt = np.zeros(nb, dtype=float)
    else:
        wt_th = np.where(s_grid <= 0.94 * total_len, 1.0, 0.1)
        sq_wt_th = np.sqrt(wt_th)
        best_s = None
        for cand_s in (1.0, -1.0):
            a_init = np.vstack([
                mat_i2 / max(total_len, 1.0),
                sq_wt_th[:, None] * mat_i1,
                8.0 * d_nb,
            ])
            b_init = np.r_[
                cand_s * pts_interp[:, 1] / max(total_len, 1.0),
                sq_wt_th * cand_s * th_raw,
                np.zeros(nb - 1, dtype=float),
            ]
            w_c = lsq_linear(a_init, b_init, bounds=(0.0, ub_w)).x
            for _ in range(4):
                th_c = cand_s * (mat_i1 @ w_c)
                cos_t, sin_t = np.cos(th_c), np.sin(th_c)
                cx = np.r_[0.0, np.cumsum(0.5 * (cos_t[:-1] + cos_t[1:]) * ds)]
                cy = np.r_[0.0, np.cumsum(0.5 * (sin_t[:-1] + sin_t[1:]) * ds)]
                j_x = np.zeros((m_opt, nb), dtype=float)
                j_y = np.zeros((m_opt, nb), dtype=float)
                fx = -cand_s * sin_t[:, None] * mat_i1
                fy = cand_s * cos_t[:, None] * mat_i1
                j_x[1:] = np.cumsum(0.5 * (fx[:-1] + fx[1:]) * ds[:, None], axis=0)
                j_y[1:] = np.cumsum(0.5 * (fy[:-1] + fy[1:]) * ds[:, None], axis=0)
                a_gn = np.vstack([
                    0.5 * j_x,
                    0.5 * j_y,
                    0.6 * sq_wt_th[:, None] * cand_s * mat_i1,
                    8.0 * d_nb,
                ])
                rhs_x = pts_interp[:, 0] - cx + j_x @ w_c
                rhs_y = pts_interp[:, 1] - cy + j_y @ w_c
                b_gn = np.r_[
                    0.5 * rhs_x,
                    0.5 * rhs_y,
                    0.6 * sq_wt_th * th_raw,
                    np.zeros(nb - 1, dtype=float),
                ]
                w_c = lsq_linear(a_gn, b_gn, bounds=(0.0, ub_w)).x
            th_c = cand_s * (mat_i1 @ w_c)
            cx, cy = _integrate_spine_xy(s_grid, th_c)
            mse = float(np.mean((cx - pts_interp[:, 0]) ** 2 + (cy - pts_interp[:, 1]) ** 2))
            if best_s is None or mse < best_s[0]:
                best_s = (mse, cand_s, w_c)
        _, s_th, w_opt = best_s

    # Step 2: 外径母线 C² 保凸/保凹拟合（允许扩口递增或收敛递减，保证 R'' 恒号）
    is_increasing = float(r_target[-1]) >= float(r_target[0]) - 1e-4
    r_sign = 1.0 if is_increasing else -1.0
    mat_r = np.column_stack([np.ones(m_opt, dtype=float), s_grid, mat_i2])
    reg_r = np.zeros((nb, 2 + nb), dtype=float)
    reg_r[0, 0] = 20.0
    reg_r[1:, 2:] = 60.0 * d_nb
    a_r = np.vstack([mat_r, reg_r])
    b_r = np.r_[r_sign * (r_target - r_target[0]), np.zeros(nb, dtype=float)]
    lb_r = np.r_[-0.25, 0.0, np.zeros(nb, dtype=float)]
    ub_r = np.r_[0.25, 0.5, np.full(nb, 0.04, dtype=float)]
    rp_opt = lsq_linear(a_r, b_r, bounds=(lb_r, ub_r)).x

    def _eval_r(rp: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        r_val = r_target[0] + r_sign * (rp[0] + rp[1] * s_grid + (mat_i2 @ rp[2:]))
        dr_val = r_sign * (rp[1] + (mat_i1 @ rp[2:]))
        return r_val, dr_val

    th_sp = bend_scale * s_th * (mat_i1 @ w_opt)
    kap_sp = bend_scale * s_th * (mat_b @ w_opt)
    r_init, dr_init = _eval_r(rp_opt)
    c_init = _four_curve_angles_xoy(s_grid, th_sp, kap_sp, r_init, dr_init, mode=mode, side=side)
    signs = [_dominant_curve_sign(a) for a in c_init]
    revs_init = _curve_reversals_deg(signs, c_init)

    # Step 3: 若初始保凸拟合仍有四线回折，则联合 L-BFGS-B 精修至四线零拐点
    w_fin, rp_fin = w_opt, rp_opt
    if max(revs_init) > 0.015 and s_th != 0.0:
        x0 = np.r_[w_opt, rp_opt]
        bnds = [(0.0, ub_w)] * nb + list(zip(lb_r, ub_r))
        wt_th = np.where(s_grid <= 0.94 * total_len, 1.0, 0.1)
        th_100_anchor = float(s_th * (mat_i1[-1] @ w_opt))

        def _loss_joint(x: np.ndarray) -> float:
            w = x[:nb]
            rp = x[nb:]
            th_b = s_th * (mat_i1 @ w)
            th_s = bend_scale * th_b
            kap_s = bend_scale * s_th * (mat_b @ w)
            r_val, dr_val = _eval_r(rp)
            cx, cy = _integrate_spine_xy(s_grid, th_b)
            fit_xy = (
                45.0 * float(np.mean((cx - pts_interp[:, 0]) ** 2 + (cy - pts_interp[:, 1]) ** 2))
                + 6.0 * float(np.mean(wt_th * (th_b - th_raw) ** 2))
                + 40.0 * (float(th_b[-1]) - th_100_anchor) ** 2
            )
            fit_r = 25.0 * float(np.mean((r_val - r_target) ** 2)) + 80.0 * float(rp[0] ** 2)
            reg = 800.0 * float(np.mean(np.diff(w) ** 2)) + 4000.0 * float(np.mean(np.diff(rp[2:]) ** 2))
            four_ang = _four_curve_angles_xoy(s_grid, th_s, kap_s, r_val, dr_val, mode=mode, side=side)
            pen = 0.0
            for sg, arr in zip(signs, four_ang):
                if sg != 0.0:
                    viol = np.minimum(0.0, sg * np.diff(arr))
                    pen += 1e8 * float(np.sum(viol ** 2))
            if mode == 'profile':
                sigma = 1.0 if side == 'lower' else -1.0
                wall_margin = 1.0 - 2.0 * sigma * kap_s * r_val
                pen += 1e6 * float(np.sum(np.minimum(0.0, wall_margin - 0.15) ** 2))
            return fit_xy + fit_r + reg + pen

        res_j = minimize(_loss_joint, x0, method='L-BFGS-B', bounds=bnds, options={'maxiter': 180, 'ftol': 1e-11})
        w_fin = res_j.x[:nb]
        rp_fin = res_j.x[nb:]

    # Step 4: 在调用方站位网格 s_out 上连续样条精确重构输出
    mat_b_out, mat_i1_out, mat_i2_out = _build_quad_bspline_matrices(s_out, n_basis=nb)
    th_out = bend_scale * s_th * (mat_i1_out @ w_fin)
    kap_out = bend_scale * s_th * (mat_b_out @ w_fin)
    r_new = r_out_raw[0] + r_sign * (rp_fin[0] + rp_fin[1] * s_out + (mat_i2_out @ rp_fin[2:]))
    dr_new = r_sign * (rp_fin[1] + (mat_i1_out @ rp_fin[2:]))
    cx_out, cy_out = _integrate_spine_xy(s_out, th_out)
    pts_out = np.column_stack([cx_out, cy_out, np.zeros_like(s_out)])
    pts_out[0] = 0.0

    r_floor = max(0.5, 0.3 * float(np.min(r_out_raw)))
    r_new = np.maximum(r_new, r_floor)
    p_new = np.maximum(2.0 * np.pi * r_new - offset, np.maximum(1.0, 0.3 * float(np.min(p_in))))

    c_fin = _four_curve_angles_xoy(s_out, th_out, kap_out, r_new, dr_new, mode=mode, side=side)
    revs_after = _curve_reversals_deg(signs, c_fin)
    after_max_drop = float(max(revs_after))
    after_map = {k: round(float(v), 3) for k, v in zip(curve_names, revs_after)}

    # Step 5: 偏差统计与预警
    th_100 = s_th * (mat_i1 @ w_fin)
    cx100, cy100 = _integrate_spine_xy(s_grid, th_100)
    max_xy_dev = float(np.max(np.hypot(cx100[:end_94] - pts_interp[:end_94, 0], cy100[:end_94] - pts_interp[:end_94, 1])))
    delta_r = r_new - r_out_raw
    max_dr_idx = int(np.argmax(np.abs(delta_r)))
    max_delta_r = float(delta_r[max_dr_idx])
    end_delta_r = float(delta_r[-1])
    max_delta_p = float(2.0 * np.pi * max_delta_r)
    end_delta_p = float(2.0 * np.pi * end_delta_r)
    direction_label = '扩大' if end_delta_p >= 0.0 else '缩小'

    if s_th > 0.0:
        convexity, convexity_label = 'convex', '全长保凸（四线二阶导数各自恒号）'
    elif s_th < 0.0:
        convexity, convexity_label = 'concave', '全长保凹（四线二阶导数各自恒号）'
    else:
        convexity, convexity_label = 'straight', '平直基准 + 保凸外径（四线零拐点）'

    warn_parts = []
    if max_xy_dev > float(warn_xy_dev_mm):
        warn_parts.append(f'主体脊线保凸拟合最大横向偏差 {max_xy_dev:.2f} mm 超过提示阈值 {float(warn_xy_dev_mm):.1f} mm（源管件可能存在宏观 S 弯或轻微反弯波动）')
    if abs(max_delta_p) > float(warn_delta_p_mm):
        warn_parts.append(f'最大周长微调量 {max_delta_p:+.2f} mm 超过提示阈值 ±{float(warn_delta_p_mm):.1f} mm')
    warning = f'四线保凸/保凹拟合预警：{"；".join(warn_parts)}。' if warn_parts else ''

    info = {
        'applied': True,
        'method': 'joint_four_curve_c2_bspline',
        'convexity': convexity,
        'convexity_label': convexity_label,
        'fix_start_mm': 0.0,
        'fix_end_mm': round(total_len, 3),
        'fix_span_mm': round(total_len, 3),
        'fix_ratio_pct': 100.0,
        'max_spine_xy_dev_mm': round(max_xy_dev, 3),
        'max_delta_r_mm': round(max_delta_r, 3),
        'end_delta_r_mm': round(end_delta_r, 3),
        'max_delta_p_mm': round(max_delta_p, 3),
        'end_delta_p_mm': round(end_delta_p, 3),
        'direction_label': direction_label,
        'before_max_drop_deg': round(before_max_drop, 2),
        'after_max_drop_deg': round(after_max_drop, 2),
        'before_reversals_deg': before_map,
        'after_reversals_deg': after_map,
        'curve_signs': {k: int(v) for k, v in zip(curve_names, signs)},
        'warning': warning,
    }
    return pts_out, p_new, info
