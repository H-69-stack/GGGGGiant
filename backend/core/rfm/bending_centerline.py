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
            f'中心线非单向弯曲报警：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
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
        f'中心线非单向弯曲提示：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
        f'（最大反弯角 {max_rev:.1f}°），已按手动设置保留全长未截断（{total_len:.1f} mm）。'
    ) if not trim_enabled else (
        f'中心线非单向弯曲提示：距小径端 {s_cut:.1f} mm 处检测到后段反弯'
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
