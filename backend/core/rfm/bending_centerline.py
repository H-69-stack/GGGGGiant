"""压弯中心线提取、异常点清洗、大径直管段截除与单向弯曲检测截断模块。"""
from __future__ import annotations

import logging
import numpy as np
from scipy.interpolate import CubicSpline, PchipInterpolator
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
    return _dedupe_consecutive_points(out)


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
    exclude_large_end_straight: bool = True,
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
