"""RFM geometry from measured sections and explicitly supplied process dimensions.

Lengths are station arc lengths in mm. x_length/y_length and ellipse_x/y are
FULL axes, not radii. Every exported model is a checked CAD solid; the display
mesh is tessellated from that very solid.
"""
import logging

import numpy as np
from scipy.special import ellipe
from scipy.optimize import brentq
from core.common.solid_geometry import (
    ellipse_wire, parting_wire, contour_wire, loft, mesh_from_shape, step_bytes,
    revolve_profile, revolve_smooth_mandrel, revolve_smooth_cavity_three_face,
    revolve_smooth_cavity_four_face,
)

logger = logging.getLogger(__name__)


def perimeter_series(rows):
    if len(rows) < 2:
        raise ValueError('至少需要两条中心线周长数据')
    rows = sorted(rows, key=lambda r: float(r['中心线长度(mm)']))
    s = np.array([r['中心线长度(mm)'] for r in rows], float)
    p = np.array([r['外径周长(mm)'] for r in rows], float)
    if not np.all(np.isfinite(s)) or not np.all(np.isfinite(p)) or np.any(p <= 0):
        raise ValueError('中心线长度和外径周长必须为有限正数')
    if np.any(np.diff(s) <= 0):
        raise ValueError('截面站位重复或逆序，请重新确认工艺数据')
    return rows, s-s[0], p


def smooth_perimeter_series(s, p, max_radial_dev_mm=0.03):
    """RFM 建模前对周长曲线 P(s) 做轻量保形平滑（不改原始表，严格锁定首尾端点并限幅）。"""
    s_arr = np.asarray(s, dtype=float)
    p_arr = np.asarray(p, dtype=float)
    if s_arr.size < 9 or float(s_arr[-1] - s_arr[0]) < 5.0:
        return p_arr.copy()
    r = p_arr / (2.0 * np.pi)
    span = float(s_arr[-1] - s_arr[0])
    n_uniform = max(int(round(span)) + 1, min(1200, int(s_arr.size) * 2))
    n_uniform = min(n_uniform, 4000)
    s_u = np.linspace(float(s_arr[0]), float(s_arr[-1]), n_uniform)
    r_u = np.interp(s_u, s_arr, r)
    win = min(11, n_uniform if n_uniform % 2 == 1 else n_uniform - 1)
    if win < 5:
        return p_arr.copy()
    try:
        from scipy.signal import savgol_filter
        r_smooth_u = savgol_filter(r_u, window_length=win, polyorder=2)
    except Exception:  # noqa: BLE001
        return p_arr.copy()
    r_smooth = np.interp(s_arr, s_u, r_smooth_u)
    dev = float(max(0.0, max_radial_dev_mm))
    r_clamped = np.clip(r_smooth, r - dev, r + dev)
    r_clamped[0] = r[0]
    r_clamped[-1] = r[-1]
    return 2.0 * np.pi * r_clamped


def regularize_wall_thickness_rows(rows):
    """正式几何壁厚口径：逐站实测壁厚先按平台/过渡段规整，再用于芯轴半径。

    调用系统内置 ``analyze_uploaded_wall``：等壁厚平台 TL1~TL4 拉平到名义平台值，
    过渡段 TLM1~TLM3 线性化。规整只作用于建模副本，不修改调用方传入的实测行数据；
    实测原始数据仍可用于对照或非正式分析。

    截面不足（少于 10 站）、缺壁厚或规整曲线为空时保持逐站实测值，保证稀疏测试
    数据和历史会话仍可生成几何。返回 (新行列表, 规整元数据)。
    """
    ordered = [dict(r) for r in (rows or [])]
    info = {'applied': False, 'method': 'analyze_uploaded_wall'}
    if len(ordered) < 10:
        info['reason'] = '有效站位不足10站'
        return ordered, info
    try:
        s = np.asarray([float(r['中心线长度(mm)']) for r in ordered], dtype=float)
        wall_raw = np.asarray([float(r['壁厚(mm)']) for r in ordered], dtype=float)
        outer_r = np.asarray([float(r['外径周长(mm)']) / (2.0 * np.pi) for r in ordered], dtype=float)
    except (KeyError, TypeError, ValueError):
        info['reason'] = '缺少有效壁厚或周长'
        return ordered, info
    if (
        not np.all(np.isfinite(s))
        or not np.all(np.isfinite(wall_raw))
        or not np.all(np.isfinite(outer_r))
        or np.any(wall_raw <= 0)
        or np.any(outer_r <= 0)
    ):
        info['reason'] = '壁厚或周长必须为有限正数'
        return ordered, info

    from core.pp.wall_thickness_segments import analyze_uploaded_wall
    section_like = [
        {'cumulative_length': float(si), 'wall_thickness': float(wi)}
        for si, wi in zip(s, wall_raw)
    ]
    try:
        analysis = analyze_uploaded_wall(section_like)
    except Exception as exc:  # noqa: BLE001 - 规整失败保留实测壁厚，避免阻断出图
        info['reason'] = f'规整失败: {exc}'
        return ordered, info
    curve = analysis.get('curve') or []
    if len(curve) < 2:
        info['reason'] = '规整曲线为空'
        return ordered, info
    c_s = np.asarray([float(pt['cumulative_length']) for pt in curve], dtype=float)
    c_t = np.asarray([float(pt['wall_thickness']) for pt in curve], dtype=float)
    order = np.argsort(c_s)
    corrected = np.interp(s, c_s[order], c_t[order])
    # 安全防线：与查看器口径一致，保证规整壁厚严格为正且不会把芯轴半径压穿。
    corrected = np.clip(corrected, 0.05, np.maximum(0.1, outer_r * 0.85))
    for row, value in zip(ordered, corrected):
        row['壁厚(mm)'] = float(value)

    fields = analysis.get('fields') or {}
    info.update({
        'applied': True,
        'fields': {k: (float(v) if isinstance(v, (int, float)) else v) for k, v in fields.items()},
        'curve_points': int(len(curve)),
        'max_abs_correction_mm': round(float(np.max(np.abs(corrected - wall_raw))), 4),
        'mean_abs_correction_mm': round(float(np.mean(np.abs(corrected - wall_raw))), 4),
    })
    return ordered, info


def detect_large_end_straight(rows, sections=None, end_straight_segments=None, tol_mm=0.01):
    """识别大径端等截面直管段长度 Ls（mm），返回 (Ls, 来源)。

    优先级：metadata (end_straight_segments) > marker (站位标记) > geometric (短平台兜底)。
    若两端等径或大径端不在 s=0，不做几何误切。
    """
    if not rows or len(rows) < 2:
        return 0.0, 'none'
    s = np.asarray([float(r['中心线长度(mm)']) for r in rows], dtype=float)
    s_span = float(s[-1] - s[0])
    if s_span <= 1e-9:
        return 0.0, 'none'

    if isinstance(end_straight_segments, dict):
        le = end_straight_segments.get('large_end')
        if isinstance(le, dict) and le.get('detected'):
            try:
                ls_meta = float(le.get('length_mm') or 0.0)
            except (TypeError, ValueError):
                ls_meta = 0.0
            if 1e-6 < ls_meta < s_span - 1e-6:
                return ls_meta, 'metadata'

    # 优先检查 rows 或同长 sections 上的逐站标记
    if any(bool(r.get('end_straight_segment') or r.get('station_source') == 'end_straight_segment') for r in rows):
        n_marked = 0
        while n_marked < len(rows) and (
            bool(rows[n_marked].get('end_straight_segment'))
            or rows[n_marked].get('station_source') == 'end_straight_segment'
        ):
            n_marked += 1
        if n_marked >= 2:
            ls_row = float(s[n_marked - 1] - s[0])
            if 1e-6 < ls_row < s_span - 1e-6:
                return ls_row, 'marker'

    if sections and len(sections) == len(rows):
        flags = [bool(sec.get('end_straight_segment')) for sec in sections]
        if any(flags):
            n_marked = 0
            while n_marked < len(flags) and flags[n_marked]:
                n_marked += 1
            if n_marked >= 2:
                ls_sec = float(s[n_marked - 1] - s[0])
                if 1e-6 < ls_sec < s_span - 1e-6:
                    return ls_sec, 'marker'

    # 几何兜底：仅当大径端在 s=0（首站外径明显大于末站 > 0.5 mm）且存在 >= 2 站连续短平台
    p = np.asarray([float(r['外径周长(mm)']) for r in rows], dtype=float)
    d_outer = p / np.pi
    if float(d_outer[0] - d_outer[-1]) <= 0.5:
        return 0.0, 'none'

    has_all_wall = True
    wall = np.empty(len(rows), dtype=float)
    for i, r in enumerate(rows):
        try:
            w = float(r.get('壁厚(mm)'))
        except (TypeError, ValueError):
            has_all_wall = False
            break
        if not np.isfinite(w) or w <= 0:
            has_all_wall = False
            break
        wall[i] = w

    metric = (d_outer - 2.0 * wall) if has_all_wall else d_outer
    if not np.all(np.isfinite(metric)):
        return 0.0, 'none'
    m0 = float(metric[0])
    last = 0
    for i in range(1, len(s)):
        if abs(float(metric[i]) - m0) <= float(tol_mm):
            last = i
        else:
            break
    if last < 1:
        return 0.0, 'none'
    ls_geo = float(s[last] - s[0])
    if ls_geo <= 1e-6 or ls_geo >= s_span - 1e-6:
        return 0.0, 'none'
    return ls_geo, 'geometric'


def _trim_large_end_rows(rows, ls_mm):
    """在精确 s = s0 + ls_mm 处插值并截除大径端直管段，站位归零。"""
    ls = float(ls_mm or 0.0)
    if ls <= 1e-9:
        return [dict(r) for r in rows]
    ordered = sorted(rows, key=lambda r: float(r['中心线长度(mm)']))
    s = np.asarray([float(r['中心线长度(mm)']) for r in ordered], dtype=float)
    p = np.asarray([float(r['外径周长(mm)']) for r in ordered], dtype=float)
    cut = float(s[0]) + ls
    if cut >= float(s[-1]) - 1e-6:
        raise ValueError(f'大径端直管段长度 {ls:.3f} mm 超出可用型线长度')
    p_cut = float(np.interp(cut, s, p))

    has_wall = all(
        r.get('壁厚(mm)') is not None
        and np.isfinite(float(r['壁厚(mm)']))
        and float(r['壁厚(mm)']) > 0
        for r in ordered
    )
    first_row = {
        '中心线长度(mm)': 0.0,
        '外径周长(mm)': p_cut,
        'station_source': 'large_end_cut',
    }
    if has_wall:
        w = np.asarray([float(r['壁厚(mm)']) for r in ordered], dtype=float)
        first_row['壁厚(mm)'] = float(np.interp(cut, s, w))

    trimmed = [first_row]
    for r in ordered:
        sv = float(r['中心线长度(mm)'])
        if sv <= cut + 1e-9:
            continue
        item = dict(r)
        item['中心线长度(mm)'] = sv - cut
        trimmed.append(item)
    return trimmed


def _trim_large_end_sections(sections, ls_mm, raw_s0=0.0):
    """按大径端直管段长度 ls_mm 同步裁剪 sections_full，并将站位归零。"""
    if not sections:
        return []
    ls = float(ls_mm or 0.0)
    if ls <= 1e-9:
        return list(sections)
    cut = float(raw_s0) + ls
    trimmed = []
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        if bool(sec.get('end_straight_segment')) or sec.get('station_source') == 'end_straight_segment':
            continue
        try:
            sv = float(sec.get('cumulative_length', 0.0))
        except (TypeError, ValueError):
            continue
        if sv <= cut + 1e-6:
            continue
        item = dict(sec)
        item['cumulative_length'] = sv - cut
        trimmed.append(item)
    return trimmed if len(trimmed) >= 2 else list(sections)


def extract_belling_outer_profile(
    perimeter_data,
    *,
    sections_full=None,
    end_straight_segments=None,
    exclude_large_end_straight=True,
    smooth_perimeter=True,
):
    """与 BellingProcessor._build(mandrel=False) 同源的扩口外径低节点 C² 母线提取函数。

    统一输出小径端在 ``x = 0``、大径端在 ``x = cavity_length_mm`` 的光滑外径半径与周长序列，
    供压弯链路一直接继承扩口外径进行中心线拟合压弯。
    """
    from core.common.solid_geometry import _curve_for_segment, _dedup_axial_profile

    raw_rows, raw_s, _ = perimeter_series(perimeter_data)
    source_length = float(raw_s[-1])
    ls_mm = 0.0
    ls_source = 'none'
    if exclude_large_end_straight:
        ls_mm, ls_source = detect_large_end_straight(
            raw_rows,
            sections=sections_full,
            end_straight_segments=end_straight_segments,
        )
    rows = _trim_large_end_rows(raw_rows, ls_mm) if ls_mm > 1e-9 else raw_rows
    _rows, s, p = perimeter_series(rows)
    if smooth_perimeter:
        p = smooth_perimeter_series(s, p)
    cavity_length = float(s[-1])
    grid = np.unique(np.r_[0.0, s[(s > 0.0) & (s < cavity_length)], cavity_length])
    radii = np.interp(grid, s, p) / (2.0 * np.pi)
    if np.any(radii <= 0):
        raise ValueError('扩口外径半径必须为正数')

    if float(radii[-1]) <= float(radii[0]):
        small_end = 'end'
        grid_x = (cavity_length - grid)[::-1]
        radii_x = radii[::-1]
    else:
        small_end = 'start'
        grid_x = grid.copy()
        radii_x = radii.copy()

    r_smooth = radii_x.copy()
    if len(grid_x) > 12 and float(grid_x[-1] - grid_x[0]) > 1.0:
        try:
            z_dedup, r_dedup = _dedup_axial_profile(grid_x, radii_x)
            curve = _curve_for_segment(z_dedup, r_dedup, axis='x', approx_tol=0.005)
            u0 = float(curve.FirstParameter())
            u1 = float(curve.LastParameter())
            n_samp = max(201, min(601, int(round(cavity_length)) + 1))
            us = np.linspace(u0, u1, n_samp)
            xs_c = np.empty(n_samp, dtype=float)
            rs_c = np.empty(n_samp, dtype=float)
            for idx_u, u_val in enumerate(us):
                pt = curve.Value(float(u_val))
                xs_c[idx_u] = pt.X()
                rs_c[idx_u] = pt.Z()
            if np.all(np.isfinite(xs_c)) and np.all(np.isfinite(rs_c)) and float(xs_c[-1]) > float(xs_c[0]):
                order = np.argsort(xs_c)
                r_cand = np.interp(grid_x, xs_c[order], rs_c[order])
                if np.all(np.isfinite(r_cand)) and np.all(r_cand > 0):
                    r_smooth = r_cand
        except Exception as exc:  # noqa: BLE001 - 回退到平滑折线半径
            logger.warning('扩口外径母线低节点 C² 采样回退：%s', exc)

    return {
        'stations_mm': grid_x,
        'radii_mm': r_smooth,
        'perimeters_mm': 2.0 * np.pi * r_smooth,
        'cavity_length_mm': cavity_length,
        'source_length_mm': source_length,
        'large_end_straight_mm': float(ls_mm),
        'large_end_straight_source': ls_source,
        'exclude_large_end_straight': bool(exclude_large_end_straight),
        'small_end': small_end,
    }


def ellipse_perimeter(a, b):
    major, minor = max(a, b), min(a, b)
    return 4*major*ellipe(1-(minor/major)**2)


def ellipse_params_from_perimeter(perimeter, short_axis=None):
    if short_axis is None:
        return perimeter/(2*np.pi), perimeter/(2*np.pi)
    b = float(short_axis)/2
    # 短轴恰为周长等效圆半径（圆形截面）时，轴长与周长之间只差浮点误差
    # （实测量级 1e-9~1e-6 mm）。用绝对容差 1e-7 会把"本来就是圆"的截面
    # 误判为不相容，故按周长量级取相对容差。
    tol = max(1e-7, 1e-6*float(perimeter))
    if b <= 0 or 2*np.pi*b > perimeter+tol:
        raise ValueError('椭圆短轴与周长不相容')
    if abs(2*np.pi*b-perimeter) <= tol:
        return b, b
    a = brentq(lambda a: ellipse_perimeter(a, b)-perimeter, b, perimeter/4+tol)
    return a, b


def ellipse_axes_from_ratio(perimeter, ratio):
    """保周长前提下，按「长轴/短轴 = ratio」反解全轴长 (长轴, 短轴)。"""
    perimeter, ratio = float(perimeter), float(ratio)
    if not np.isfinite(perimeter) or perimeter <= 0:
        raise ValueError('周长必须是有限正数')
    if not np.isfinite(ratio) or ratio <= 0:
        raise ValueError('扁度必须是有限正数')
    if abs(ratio-1) <= 1e-12:
        diameter = perimeter/np.pi
        return diameter, diameter
    tol = max(1e-9, 1e-9*perimeter)
    short = brentq(lambda t: ellipse_perimeter(ratio*t, t)-perimeter, 1e-12, perimeter/2+tol)
    return 2*ratio*short, 2*short


def smoothstep(t):
    t = min(1., max(0., float(t)))
    return t*t*(3-2*t)


def _flattened_axes(perimeter, ratio, allowance=0.):
    """按扁度 K 求截面半轴，返回 (水平半轴, 竖直半轴)，周长严格保持。

    ratio = 水平全轴长 / 竖直全轴长（K）。K>1 水平更长，K<1 竖直更长。
    allowance 只压短轴，长轴由周长反解补齐。
    """
    perimeter, ratio = float(perimeter), float(ratio)
    if not np.isfinite(ratio) or ratio <= 0:
        raise ValueError('扁度必须是有限正数')
    if not np.isfinite(perimeter) or perimeter <= 0:
        raise ValueError('周长必须是有限正数')
    long_axis, short_axis = ellipse_axes_from_ratio(perimeter, max(ratio, 1./ratio))
    short = short_axis/2-float(allowance)/2
    if short <= 1e-9:
        raise ValueError('压扁余量过大，截面短轴必须大于零')
    long_half, short_half = ellipse_params_from_perimeter(perimeter, 2*short)
    return (long_half, short_half) if ratio >= 1 else (short_half, long_half)


def press_vector(press_axis):
    """压板方向：'y' 竖直（默认）、'z' 前后、'x' 左右。"""
    text = str(press_axis or 'y').strip().lower()
    if text in ('y', 'v', 'vertical', '竖直', '立'):
        return np.array([0., 1., 0.])
    if text in ('z', 'front', '前后', '前后向'):
        return np.array([0., 0., 1.])
    if text in ('x', 'h', 'horizontal', '水平', '横'):
        return np.array([1., 0., 0.])
    raise ValueError('未知的压板方向：%s（可选 x / y / z）' % press_axis)


def transported_directions(normals, start):
    """沿切线序列平行移动一个初始方向，保证与每个切线正交且长度为 1。"""
    normals = np.asarray(normals, float)
    direction = np.asarray(start, float)
    direction = direction-normals[0]*np.dot(direction, normals[0])
    if np.linalg.norm(direction) <= 1e-9:
        alt = np.array([0., 0., 1.]) if abs(float(normals[0][2])) <= .9 else np.array([0., 1., 0.])
        direction = alt-normals[0]*np.dot(alt, normals[0])
    direction = direction/np.linalg.norm(direction)
    result = [direction.copy()]
    for normal in normals[1:]:
        direction = direction-normal*np.dot(direction, normal)
        if np.linalg.norm(direction) <= 1e-9:
            alt = np.array([0., 0., 1.]) if abs(float(normal[2])) <= .9 else np.array([0., 1., 0.])
            direction = alt-normal*np.dot(alt, normal)
        direction = direction/np.linalg.norm(direction)
        result.append(direction.copy())
    return np.asarray(result)


def _project_direction(direction, normal):
    projected = np.asarray(direction, float)-normal*np.dot(direction, normal)
    norm = np.linalg.norm(projected)
    if norm <= 1e-6:
        return None
    return projected/norm


def _sign_aligned(horizontal, normals):
    """逐站和上一站比方向，反了就整体取反（保持配对连续）。"""
    horizontal = np.array(horizontal, float)
    vertical = np.asarray([np.cross(normal, item) for item, normal in zip(horizontal, normals)], float)
    for index in range(1, len(horizontal)):
        if np.dot(horizontal[index], horizontal[index-1]) < 0.:
            horizontal[index] = -horizontal[index]
            vertical[index] = -vertical[index]
    return horizontal, vertical


def press_frame(normals, press_axis, fallback_horizontal):
    """按「压板方向全局固定」建立每站截面坐标系 (horizontal, vertical)。"""
    press = np.asarray(press_axis, float)
    press = press/np.linalg.norm(press)
    normals = np.asarray(normals, float)
    count = len(normals)
    vertical = [None]*count
    for index, normal in enumerate(normals):
        projected = press-normal*np.dot(press, normal)
        norm = np.linalg.norm(projected)
        if norm <= .15:
            continue
        vertical[index] = projected/norm
    if all(item is None for item in vertical):
        return _sign_aligned(transported_directions(normals, fallback_horizontal), normals)
    for index in range(1, count):
        if vertical[index] is None and vertical[index-1] is not None:
            vertical[index] = _project_direction(vertical[index-1], normals[index])
    for index in range(count-2, -1, -1):
        if vertical[index] is None and vertical[index+1] is not None:
            vertical[index] = _project_direction(vertical[index+1], normals[index])
    transported = transported_directions(normals, fallback_horizontal)
    for index, item in enumerate(vertical):
        if item is None:
            vertical[index] = transported[index]
    vertical = np.asarray(vertical, float)
    horizontal = np.asarray([np.cross(item, normal) for item, normal in zip(vertical, normals)], float)
    return _sign_aligned(horizontal, normals)


def identify_small_end_side(s, perimeters, window_mm=5.0, size_delta_mm=0.5):
    """识别小径端位于站位起点('start')还是终点('end')。

    采用两端 window_mm 窗口内等效直径中位数比较；若两端直径差 <= size_delta_mm
    （等径管），按兜底规则返回 'start'。
    """
    s = np.asarray(s, float)
    p = np.asarray(perimeters, float)
    if s.size < 2 or p.size != s.size:
        return 'start'
    d = p / np.pi
    start_mask = s <= (float(s[0]) + float(window_mm) + 1e-12)
    end_mask = s >= (float(s[-1]) - float(window_mm) - 1e-12)
    d_start = float(np.median(d[start_mask])) if np.any(start_mask) else float(d[0])
    d_end = float(np.median(d[end_mask])) if np.any(end_mask) else float(d[-1])
    if abs(d_start - d_end) <= float(size_delta_mm):
        return 'start'
    return 'start' if d_start < d_end else 'end'


def _canonical_xoy_alignment(points, small_end='start'):
    """Return ``(aligned_points, origin, basis)`` for the canonical xOy rigid frame.

    ``basis`` has columns ``(ex, ey, ez)``; a world point ``w`` maps to
    ``(w - origin) @ basis``.  Keeping the same transform available to section
    outlines lets the flattening span check use the exact canonical frame.
    """
    pts = np.asarray(points, float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2 or not np.all(np.isfinite(pts)):
        raise ValueError('中心线点集无效，无法执行坐标系预处理')
    if small_end == 'end':
        pts = pts[::-1].copy()
    else:
        pts = pts.copy()

    # 1) 小径端口面中心平移到原点
    origin = pts[0].copy()
    pts -= origin
    chord = pts[-1] - pts[0]
    chord_len = float(np.linalg.norm(chord))
    arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    tangent = np.zeros(3)
    if len(arc) >= 3 and float(arc[1]) < 1.0 and float(arc[-1]) > 2.0:
        target_s = min(5.0, 0.25 * float(arc[-1]))
        tangent = np.array([
            np.interp(target_s, arc, pts[:, axis]) for axis in range(3)
        ], dtype=float)
    else:
        for index in range(1, len(pts)):
            candidate = pts[index] - pts[0]
            if float(np.linalg.norm(candidate)) > 1e-9:
                tangent = candidate
                break
    if chord_len > 1e-6 and float(np.dot(tangent, chord)) < 0.0:
        tangent = chord.copy()
    if float(np.linalg.norm(tangent)) < 1e-9:
        raise ValueError('小径端中心线退化，无法确定 +X 方向')
    ex = tangent / np.linalg.norm(tangent)

    # 2) 在垂直于小径端初始切向的方向中找主平面，对称面法向对齐 +Z，拱起统一朝 +Y
    proj = (pts @ ex)[:, None] * ex[None, :]
    lateral = pts - proj
    lat_norms = np.linalg.norm(lateral, axis=1)
    max_lat = float(np.max(lat_norms)) if len(lat_norms) else 0.0

    if max_lat > max(1e-5 * chord_len, 1e-6):
        _, _, vt = np.linalg.svd(lateral, full_matrices=False)
        ey = vt[0] - float(np.dot(vt[0], ex)) * ex
        ey_norm = float(np.linalg.norm(ey))
        if ey_norm > 1e-9:
            ey = ey / ey_norm
        else:
            ey = None
    else:
        ey = None

    if ey is None:
        # 实测为直管：优先保持原世界 +Y 朝向，退化时取 +Z
        ref = np.array([0., 1., 0.]) if abs(float(ex[1])) <= .9 else np.array([0., 0., 1.])
        ey = ref - float(np.dot(ref, ex)) * ex
        ey /= np.linalg.norm(ey)
    else:
        # 弯曲拱起统一朝 +Y 侧：优先看平均横向偏移，均值近零（如对称 S 弯）看最大偏离点
        signed = lateral @ ey
        mean_signed = float(np.mean(signed))
        if abs(mean_signed) > 1e-6 * max_lat:
            if mean_signed < 0.:
                ey = -ey
        else:
            peak = float(signed[int(np.argmax(np.abs(signed)))])
            if peak < 0.:
                ey = -ey

    ez = np.cross(ex, ey)
    ez /= np.linalg.norm(ez)
    # 严格右手正交旋转矩阵，det = +1
    basis = np.column_stack((ex, ey, ez))
    aligned = pts @ basis
    aligned[0] = 0.0
    return aligned, origin, basis


def canonicalize_centerline_xoy(points, small_end='start'):
    """管件中心线预处理：小径端放原点、首个非零端部微分切向对齐 +X、拱起朝 +Y。

    Parameters
    ----------
    points:
        原始中心线点列 ``(N, 3)``。
    small_end:
        ``'start'`` 表示 ``points[0]`` 为小径端；``'end'`` 表示 ``points[-1]`` 为小径端
        （此时会反序使返回点列恒为「小径端(原点、初始切向 +X) → 大径端」）。
    """
    return _canonical_xoy_alignment(points, small_end)[0]


_MISSING_OUTLINE_ERROR = '缺少原始截面外轮廓，无法自动判定 Y/Z 最大跨度，请重新读取管件'


def _section_outline_in_canonical(section, origin, basis):
    """Reconstruct one section outer outline from outer_2d and map it to canonical xOy."""
    if not isinstance(section, dict):
        return None
    try:
        position = np.asarray(section['position'], float)
        basis_u = np.asarray(section['basis_u'], float)
        basis_v = np.asarray(section['basis_v'], float)
        outer = np.asarray(section['outer_2d'], float)
    except (KeyError, TypeError, ValueError):
        return None
    if (
        position.shape != (3,)
        or basis_u.shape != (3,)
        or basis_v.shape != (3,)
        or outer.ndim != 2
        or outer.shape[1] != 2
        or len(outer) < 3
        or not np.all(np.isfinite(position))
        or not np.all(np.isfinite(basis_u))
        or not np.all(np.isfinite(basis_v))
        or not np.all(np.isfinite(outer))
    ):
        return None
    # w_j = p + u_j * b_u + v_j * b_v, then apply the same rigid frame as the
    # centerline (small end at origin, initial tangent +X, bend toward +Y).
    position_c = (position - origin) @ basis
    basis_u_c = basis_u @ basis
    basis_v_c = basis_v @ basis
    return position_c + outer[:, :1] * basis_u_c + outer[:, 1:] * basis_v_c


def flattening_defaults_from_sections(
    sections_full,
    s_qa,
    p_qa,
    perimeter_offset_mm=2.0,
):
    """锁定最大截面单截面长轴并反解默认扁度 K_default。

    The span is measured on the largest-perimeter section in the canonical
    preprocessing frame, never on the whole-tube 3D bounding box.  The returned
    dict contains both the public precompute fields and ``major_axis`` /
    ``press_axis``.  Invalid equivalent-circle checks return ``valid=False``
    with a Chinese alarm in ``warning`` instead of raising, so callers can show
    the blocking reason and refuse generation with HTTP 400.
    """
    try:
        offset = float(perimeter_offset_mm)
    except (TypeError, ValueError) as exc:
        raise ValueError('perimeter_offset_mm 必须是数值') from exc
    if not np.isfinite(offset) or offset < 0:
        raise ValueError('perimeter_offset_mm 必须是有限非负数')

    s_arr = np.asarray(s_qa, float).ravel()
    p_arr = np.asarray(p_qa, float).ravel()
    if s_arr.size < 2 or p_arr.size != s_arr.size:
        raise ValueError('至少需要两条有效的外径周长站位数据')
    if not np.all(np.isfinite(s_arr)) or not np.all(np.isfinite(p_arr)) or np.any(p_arr <= 0):
        raise ValueError('中心线长度和外径周长必须为有限正数')
    order = np.argsort(s_arr)
    s_arr, p_arr = s_arr[order], p_arr[order]
    if np.any(np.diff(s_arr) <= 0):
        raise ValueError('截面站位重复或逆序，请重新确认工艺数据')

    sections = [item for item in (sections_full or []) if isinstance(item, dict)]
    if not sections:
        raise ValueError(_MISSING_OUTLINE_ERROR)
    ordered_sections = []
    for index, section in enumerate(sections):
        try:
            key = float(section.get('cumulative_length', index))
        except (TypeError, ValueError):
            key = float(index)
        ordered_sections.append((key, index, section))
    ordered_sections.sort(key=lambda item: (item[0], item[1]))
    center_points = []
    for _s, _index, section in ordered_sections:
        try:
            point = np.asarray(section.get('position'), float)
        except (TypeError, ValueError):
            continue
        if point.shape == (3,) and np.all(np.isfinite(point)):
            center_points.append(point)
    if len(center_points) < 2:
        raise ValueError(_MISSING_OUTLINE_ERROR)

    small_end = identify_small_end_side(s_arr, p_arr)
    _aligned, origin, basis = _canonical_xoy_alignment(
        np.asarray(center_points, float), small_end=small_end)

    candidates = []
    for key, _index, section in ordered_sections:
        outline = _section_outline_in_canonical(section, origin, basis)
        if outline is None:
            continue
        perimeter_at = float(np.interp(key, s_arr, p_arr))
        dy = float(np.max(outline[:, 1]) - np.min(outline[:, 1]))
        dz = float(np.max(outline[:, 2]) - np.min(outline[:, 2]))
        candidates.append((perimeter_at, dy, dz))
    if not candidates:
        raise ValueError(_MISSING_OUTLINE_ERROR)
    _p_eff, max_dy, max_dz = max(candidates, key=lambda item: item[0])

    max_perimeter_qa = float(np.max(p_arr))
    max_perimeter_adjusted = max_perimeter_qa + offset
    equiv_circle_diameter = max_perimeter_adjusted / np.pi
    if max_dy >= max_dz:
        major_axis, press_axis = 'y', 'z'
        fixed_major_axis = max_dy + 4.0
    else:
        major_axis, press_axis = 'z', 'y'
        fixed_major_axis = max_dz + 4.0

    result = {
        'valid': True,
        'warning': '',
        'major_axis': major_axis,
        'press_axis': press_axis,
        'max_section_dy_mm': max_dy,
        'max_section_dz_mm': max_dz,
        'max_perimeter_qa_mm': max_perimeter_qa,
        'perimeter_offset_mm': offset,
        'max_perimeter_adjusted_mm': max_perimeter_adjusted,
        'equiv_circle_diameter_mm': equiv_circle_diameter,
        'fixed_major_axis_mm': fixed_major_axis,
        'default_minor_axis_mm': None,
        'default_k': None,
        'k_min': None,
        'k_max': None,
        'k_step': 0.05,
    }
    if fixed_major_axis < equiv_circle_diameter:
        result.update({
            'valid': False,
            'warning': (
                f'报警：最大截面固定长轴 A0 ({fixed_major_axis:.2f} mm) '
                f'小于增容后等效圆直径 ({equiv_circle_diameter:.2f} mm，'
                f"P'={max_perimeter_adjusted:.2f} mm)，无法构成有效椭圆，"
                '禁止进入下一步。请适当减小外径周长增量。'
            ),
        })
        return result
    if 2.0 * fixed_major_axis >= max_perimeter_adjusted - 1e-6:
        result.update({
            'valid': False,
            'warning': (
                f'报警：最大截面固定长轴 2A0={2.0 * fixed_major_axis:.2f} mm '
                f"已达到或超过增容后周长 (P'={max_perimeter_adjusted:.2f} mm)，"
                '短轴无正实数解，禁止进入下一步。请适当减小外径周长增量。'
            ),
        })
        return result

    a0 = fixed_major_axis / 2.0
    if abs(max_perimeter_adjusted - np.pi * fixed_major_axis) <= 1e-6:
        b0 = a0
    else:
        b0 = brentq(
            lambda b: ellipse_perimeter(a0, b) - max_perimeter_adjusted,
            1e-9, a0, xtol=1e-14, rtol=1e-13,
        )
    default_minor_axis = 2.0 * b0
    default_k = max(1.0, fixed_major_axis / default_minor_axis)
    result.update({
        'default_minor_axis_mm': default_minor_axis,
        'default_k': default_k,
        'k_min': max(1.0, default_k - 0.3),
        'k_max': default_k + 0.3,
    })
    return result


def flattening_defaults_for_rows(
    sections_full,
    perimeter_data,
    perimeter_offset_mm=2.0,
    *,
    smooth_perimeter=True,
    exclude_large_end_straight=True,
    end_straight_segments=None,
):
    """Extract (s, P) from process rows, optionally trim straight end & smooth, then compute defaults."""
    raw_rows, raw_s, _raw_p = perimeter_series(perimeter_data)
    raw_total = float(raw_s[-1])
    ls_mm = 0.0
    ls_source = 'none'
    if exclude_large_end_straight:
        ls_mm, ls_source = detect_large_end_straight(
            raw_rows,
            sections=sections_full,
            end_straight_segments=end_straight_segments,
        )
    if ls_mm > 1e-9:
        rows = _trim_large_end_rows(raw_rows, ls_mm)
        sections_eff = _trim_large_end_sections(sections_full, ls_mm, float(raw_s[0]))
    else:
        rows = raw_rows
        sections_eff = sections_full
    _rows, s, p = perimeter_series(rows)
    if smooth_perimeter:
        p = smooth_perimeter_series(s, p)
    result = flattening_defaults_from_sections(
        sections_eff, s, p, perimeter_offset_mm=perimeter_offset_mm)
    result.update({
        'large_end_straight_mm': float(ls_mm),
        'large_end_straight_source': ls_source,
        'exclude_large_end_straight': bool(exclude_large_end_straight),
        'effective_length_mm': float(s[-1]),
        'source_length_mm': float(raw_total),
    })
    return result


def flattening_section_axes(
    perimeter_adjusted,
    *,
    default_ratio,
    ratio,
    dist_from_large,
    flattening_length,
    transition_length,
):
    """三段截面半轴（全轴/2）：压扁段、平滑过渡段、增容后的圆管段。

    ``perimeter_adjusted`` already includes ``perimeter_offset_mm``.
    Returns ``(a_half, b_half)`` with ``a`` along the locked major axis.
    """
    perimeter_adj = float(perimeter_adjusted)
    default_k = float(default_ratio)
    chosen_k = float(ratio)
    if not np.isfinite(perimeter_adj) or perimeter_adj <= 0:
        raise ValueError('增容后的外径周长必须是有限正数')
    if not np.isfinite(default_k) or default_k < 1.0 - 1e-9:
        raise ValueError('默认扁度必须是 >= 1 的有限正数')
    if not np.isfinite(chosen_k) or chosen_k < 1.0 - 1e-9:
        raise ValueError('扁度 K 必须是 >= 1 的有限正数')
    fl = float(flattening_length)
    tl = float(transition_length)
    dist = float(dist_from_large)
    # 基准长半轴由 (P'_i, K_default) 决定；最大截面处 2*a_i,0 == A0。
    base_major_full, _base_minor_full = ellipse_axes_from_ratio(perimeter_adj, default_k)
    a0 = base_major_full / 2.0
    if dist <= fl:
        return a0, a0 / chosen_k
    if tl > 0 and dist < fl + tl:
        u = smoothstep((dist - fl) / tl)
        b_flat = a0 / chosen_k
        perimeter_flat = ellipse_perimeter(a0, b_flat)
        k_local = chosen_k + (1.0 - chosen_k) * u
        perimeter_trans = perimeter_flat + (perimeter_adj - perimeter_flat) * u
        a_full, b_full = ellipse_axes_from_ratio(perimeter_trans, k_local)
        return a_full / 2.0, b_full / 2.0
    radius = perimeter_adj / (2.0 * np.pi)
    return radius, radius


def check_bend_curvature(points, axes):
    """弯度放大后若最小弯曲半径小于截面尺寸，返回提示文本（不影响几何）。"""
    pts = np.asarray(points, float)
    if len(pts) < 6:
        return None
    window = max(2, min(6, len(pts)//6))
    cumulative = np.r_[0., np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    curvature = 0.
    for index in range(window, len(pts)-window):
        left = pts[index]-pts[index-window]
        right = pts[index+window]-pts[index]
        norms = np.linalg.norm(left)*np.linalg.norm(right)
        if norms <= 1e-12:
            continue
        angle = np.arccos(np.clip(np.dot(left, right)/norms, -1., 1.))
        span = cumulative[index+window]-cumulative[index-window]
        if span > 1e-9:
            curvature = max(curvature, angle/span)
    if curvature <= 1e-9:
        return None
    radius = 1./curvature
    size = float(np.max(np.asarray(axes, float)))
    if radius < size:
        return ('弯度过大：最小弯曲半径 %.1f mm 小于截面最大半轴 %.1f mm，'
                '弯管内侧可能自交，请减小弯度' % (radius, size))
    return None


def _occ_knots_from_array(knots):
    unique, mults = np.unique(np.asarray(knots, dtype=float), return_counts=True)
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    k = TColStd_Array1OfReal(1, len(unique))
    m = TColStd_Array1OfInteger(1, len(unique))
    for idx, (kv, mv) in enumerate(zip(unique, mults), 1):
        k.SetValue(idx, float(kv))
        m.SetValue(idx, int(mv))
    return k, m


def _build_three_face_solid(points, normals, horizontal, dims, *, ring_samples=96, max_sections=220, keep_indices=None):
    """生成严格 3 面闭合连续实体（1 张周期双三次 B 样条侧壁 + 2 个平面端盖，无分型线）。

    在每站局部正交标架 ``(c_i, u_i=horizontal_i, v_i=n_i×u_i)`` 采样闭合椭圆/圆环，
    周向做周期三次 B 样条插值、轴向按归一化弧长做 C2 样条插值，构造单个周期侧壁 Face，
    再用首尾截面精确平面封闭两个端盖并校验面数严格等于 3。
    """
    from scipy.interpolate import make_interp_spline
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import (
        BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire,
        BRepBuilderAPI_Sewing,
    )
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from core.common.solid_geometry import valid_solid

    pts = np.asarray(points, float)
    nrms = np.asarray(normals, float)
    horz = np.asarray(horizontal, float)
    ax = np.asarray(dims, float)
    n_total = len(pts)
    if n_total < 2:
        raise ValueError('至少需要两个截面才能构造 3 面连续实体')

    # 若站点数过多则均匀抽稀，并强制保留首尾与关键过渡站位
    if max_sections and n_total > int(max_sections):
        selected = set(int(round(v)) for v in np.linspace(0, n_total - 1, int(max_sections)))
        selected.add(0)
        selected.add(n_total - 1)
        if keep_indices is not None:
            for idx in keep_indices:
                if 0 <= int(idx) < n_total:
                    selected.add(int(idx))
        idxs = sorted(selected)
        pts, nrms, horz, ax = pts[idxs], nrms[idxs], horz[idxs], ax[idxs]

    # 归一化弧长作为轴向参数 v
    chord = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    arc = np.r_[0.0, np.cumsum(chord)]
    if float(arc[-1]) <= 1e-9:
        raise ValueError('中心线总长退化，无法构造 3 面连续实体')
    v_params = arc / float(arc[-1])

    # 在每站采样闭合截面环（shape: N x M x 3）
    m_ring = max(48, int(ring_samples))
    theta = np.linspace(0.0, 2.0 * np.pi, m_ring, endpoint=False)
    cos_t = np.cos(theta)[:, None]
    sin_t = np.sin(theta)[:, None]
    rings = np.empty((len(pts), m_ring, 3), dtype=float)
    nrms_unit = np.empty_like(nrms)
    for i, (c, n, u, (a, b)) in enumerate(zip(pts, nrms, horz, ax)):
        n_vec = n / np.linalg.norm(n)
        u_vec = u - n_vec * float(np.dot(u, n_vec))
        u_norm = float(np.linalg.norm(u_vec))
        if u_norm <= 1e-9:
            alt = np.array([0., 0., 1.]) if abs(float(n_vec[2])) <= 0.9 else np.array([0., 1., 0.])
            u_vec = alt - n_vec * float(np.dot(alt, n_vec))
            u_norm = float(np.linalg.norm(u_vec))
        u_vec /= u_norm
        v_vec = np.cross(n_vec, u_vec)
        nrms_unit[i] = n_vec
        rings[i] = c[None, :] + (float(a) * cos_t) * u_vec[None, :] + (float(b) * sin_t) * v_vec[None, :]

    # 周向周期三次 B 样条插值（u ∈ [0, 1]，OCCT 周期曲面保留 M 个独立控制点）
    u_per = np.linspace(0.0, 1.0, m_ring + 1)
    rings_closed = np.concatenate([rings, rings[:, :1, :]], axis=1)
    # 沿 axis=1 拟合周期三次 B 样条，确保采样点精确落于输入椭圆/圆环上
    sp_u = make_interp_spline(u_per, rings_closed, k=3, bc_type='periodic', axis=1)
    # scipy 周期三次样条的 knots 在 [0,1] 上含首尾各 3 个周期延拓节点，
    # unique 内部节点 [0, ..., 1] 共 M+1 个，对应 OCCT 的 M 个独立周期控制点。
    # 针对 scipy 内部包装，直接取 sp_u.c[:, :m_ring, :] 之前先校验首尾闭合。
    u_poles = sp_u.c[:m_ring, :, :]

    # 轴向按归一化弧长做三次（点数不足 4 时降阶）B 样条插值
    # 注意 scipy make_interp_spline(..., axis=k) 会将样条轴置于返回值 .c 的第 0 维，
    # 故 sp_u.c 形状为 (m_ring + 3, len(pts), 3)，这里沿 axis=1 对站位插值。
    deg_v = min(3, len(pts) - 1)
    sp_v = make_interp_spline(v_params, u_poles, k=deg_v, axis=1)
    # sp_v.c shape: (nb_v_poles, m_ring, 3) -> swap to (m_ring, nb_v_poles, 3)
    controls = sp_v.c.swapaxes(0, 1)

    poles = TColgp_Array2OfPnt(1, controls.shape[0], 1, controls.shape[1])
    for iu in range(controls.shape[0]):
        for iv in range(controls.shape[1]):
            px, py, pz = controls[iu, iv]
            poles.SetValue(iu + 1, iv + 1, gp_Pnt(float(px), float(py), float(pz)))

    u_knots, u_mults = _occ_knots_from_array(u_per)
    v_knots, v_mults = _occ_knots_from_array(sp_v.t)
    surface = Geom_BSplineSurface(
        poles, u_knots, v_knots, u_mults, v_mults, 3, deg_v, True, False
    )
    side_face = BRepBuilderAPI_MakeFace(surface, 1e-7).Face()

    # 提取首尾两条闭合端边，按与两端中心点的距离配对并生成精确平面端盖
    rims = []
    exp_e = TopExp_Explorer(side_face, TopAbs_EDGE)
    while exp_e.More():
        edge = TopoDS.Edge_s(exp_e.Current())
        if BRep_Tool.IsClosed_s(edge):
            rims.append(edge)
        exp_e.Next()
    if len(rims) != 2:
        raise ValueError(f'连续侧壁应有 2 条闭合端边，实际检测到 {len(rims)} 条')

    def _edge_center_dist(edge, target):
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        curve = BRepAdaptor_Curve(edge)
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        samples = np.array([curve.Value(u0 + (u1 - u0) * k / 16.0).Coord() for k in range(16)])
        return float(np.linalg.norm(samples.mean(axis=0) - target))

    if _edge_center_dist(rims[0], pts[0]) <= _edge_center_dist(rims[1], pts[0]):
        rim_start, rim_end = rims[0], rims[1]
    else:
        rim_start, rim_end = rims[1], rims[0]

    cap0_maker = BRepBuilderAPI_MakeFace(
        gp_Pln(gp_Pnt(*pts[0]), gp_Dir(*(-nrms_unit[0]))),
        BRepBuilderAPI_MakeWire(rim_start).Wire(),
        True,
    )
    cap1_maker = BRepBuilderAPI_MakeFace(
        gp_Pln(gp_Pnt(*pts[-1]), gp_Dir(*nrms_unit[-1])),
        BRepBuilderAPI_MakeWire(rim_end).Wire(),
        True,
    )
    if not cap0_maker.IsDone() or not cap1_maker.IsDone():
        raise ValueError('连续侧壁未能沿首尾截面平面封闭端盖')

    sewing = BRepBuilderAPI_Sewing(1e-5)
    sewing.Add(side_face)
    sewing.Add(cap0_maker.Face())
    sewing.Add(cap1_maker.Face())
    sewing.Perform()
    shell = sewing.SewedShape()
    if shell.IsNull() or shell.ShapeType() != TopAbs_SHELL or sewing.NbFreeEdges() or sewing.NbMultipleEdges():
        raise ValueError('连续侧壁与两个端盖未能缝合为闭合壳体')
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shell)).Solid()
    BRepLib.OrientClosedSolid_s(solid)
    if not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError('三面连续实体未通过 CAD 拓扑有效性检查')

    face_count = 0
    exp_f = TopExp_Explorer(solid, TopAbs_FACE)
    while exp_f.More():
        face_count += 1
        exp_f.Next()
    if face_count != 3:
        raise ValueError(f'期望生成 3 面连续实体，实际生成 {face_count} 面')
    return valid_solid(solid)


def _build_xoy_mirrored_solid(points, normals, horizontal, dims):
    """生成「两条分型线分别在 xOy 平面两侧（±Z）且互为镜像」的原生 4 面光滑实体。

    每站取垂直于 Z 轴且垂直于管轴切线 ``n`` 的法向 ``plane_n = normalize(Z × n)``，
    过截面中心 ``c`` 切开椭圆/圆：交点精确落在 ``c ± r_z * Z``，因此两条分型线
    分别位于 xOy 平面（z=0）的正负两侧并严格互为镜像；再以二次光滑 B 样条放样
    输出 4 面闭合实体（2 张光滑侧面 + 2 个平面端盖）。
    """
    wires = []
    z_axis = np.array([0., 0., 1.])
    for point, normal, u, (a, b) in zip(points, normals, horizontal, dims):
        n = np.asarray(normal, float)
        n = n / np.linalg.norm(n)
        plane_n = np.cross(z_axis, n)
        pnorm = float(np.linalg.norm(plane_n))
        if pnorm <= 1e-9:
            # 管轴意外平行 Z 轴时的退化兜底
            plane_n = np.cross(np.asarray(u, float), n)
            plane_n = plane_n / np.linalg.norm(plane_n)
        else:
            plane_n = plane_n / pnorm
        wires.append(parting_wire(point, n, u, float(a), float(b), plane_n, point))
    return loft(wires, smooth=True, max_sections=300)


def transport_frames(points):
    tangent = np.gradient(np.asarray(points, float), axis=0)
    tangent /= np.linalg.norm(tangent, axis=1)[:, None]
    u = np.array([1., 0., 0.])
    if abs(np.dot(u, tangent[0])) > .9:
        u = np.array([0., 1., 0.])
    frames = []
    for n in tangent:
        u = u-n*np.dot(u, n)
        u /= np.linalg.norm(u)
        frames.append((n.copy(), u.copy(), np.cross(n, u)))
    return frames


def _rodrigues(axis, angle):
    """绕单位轴 axis 旋转 angle 弧度的 3x3 旋转矩阵。"""
    k = np.asarray(axis, float)
    norm = float(np.linalg.norm(k))
    if norm < 1e-12 or abs(angle) < 1e-15:
        return np.eye(3)
    kx, ky, kz = k / norm
    K = np.array([[0., -kz, ky], [kz, 0., -kx], [-ky, kx, 0.]], float)
    return np.eye(3) + np.sin(angle) * K + (1. - np.cos(angle)) * (K @ K)


def scale_centerline_curvature(points, bend_percent=100, zero_axis='z'):
    """按弯度百分比（0–120%）缩放中心线曲率/转角并严格保持弧长不变。

    - 100%：精确保持输入中心线（坐标与姿态不变）；
    - 0%：拉平到世界基准轴（``zero_axis='x'`` 为 ``[s, 0, 0]``，``'z'`` 为 ``[0, 0, s]``），
      展开长度与原折线弧长严格一致；
    - 其它（1–120%）：在平行移动（Bishop）标架下将相邻段局部转角按 ``bend_percent / 100``
      等比缩放，保持每段弧长严格不变。当 ``zero_axis='x'`` 时，初始切向相对 +X 轴的偏角
      同样按 ``bend_percent / 100`` 缩放，从而 0%→100%→120% 在 xOy 平面内完全连续平滑
      （小径端固定原点、小径端初始切向对齐 +X，后续中心线允许沿 Y 偏移）。
    """
    pts = np.asarray(points, float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2 or not np.all(np.isfinite(pts)):
        raise ValueError('中心线点集无效，无法调整弯度')
    if isinstance(bend_percent, bool) or not np.isfinite(float(bend_percent)):
        raise ValueError('弯度百分比必须是有效数值')
    bp = float(bend_percent)
    if bp < 0. or bp > 120.:
        raise ValueError('弯度百分比必须在 0–120 范围内')
    if abs(bp - 100.) < 1e-12:
        return pts.copy()

    diffs = np.diff(pts, axis=0)
    seg_lengths = np.linalg.norm(diffs, axis=1)
    if np.any(seg_lengths < 1e-12):
        raise ValueError('中心线存在重复点，无法调整弯度')
    axis_key = str(zero_axis or 'z').strip().lower()
    if abs(bp) < 1e-12:
        s = np.r_[0., np.cumsum(seg_lengths)]
        if axis_key == 'x':
            return np.column_stack((s, np.zeros_like(s), np.zeros_like(s)))
        return np.column_stack((np.zeros_like(s), np.zeros_like(s), s))

    from core.pp.tube.geometry import rotation_between_vectors

    scale = bp / 100.
    tangents = diffs / seg_lengths[:, None]

    # 初始原标架 (t0, u0, v0)
    t_old = tangents[0].copy()
    if axis_key == 'x':
        # 标准 xOy 对称系：0% 基准为 +X 轴，初始切向相对 +X 轴的偏转角也按 scale 缩放
        base_dir = np.array([1., 0., 0.])
        ref = np.array([0., 0., 1.]) if abs(float(t_old[2])) <= .9 else np.array([0., 1., 0.])
        u_old = ref - float(np.dot(ref, t_old)) * t_old
        u_old /= np.linalg.norm(u_old)
        v_old = np.cross(t_old, u_old)

        cross0 = np.cross(base_dir, t_old)
        sin0 = float(np.linalg.norm(cross0))
        cos0 = float(np.clip(np.dot(base_dir, t_old), -1., 1.))
        theta0 = float(np.arctan2(sin0, cos0))
        if sin0 > 1e-12 and theta0 > 1e-12:
            axis0 = cross0 / sin0
            # 把原标架旋回 base_dir 再按 scale*theta0 旋出，保证 k=1 精确对齐原曲线、k=0 落回 +X
            r_back = _rodrigues(axis0, -theta0)
            r_scaled = _rodrigues(axis0, scale * theta0)
            t_new = r_scaled @ base_dir
            t_new /= np.linalg.norm(t_new)
            u_new = r_scaled @ (r_back @ u_old)
        else:
            t_new = base_dir.copy()
            u_new = u_old.copy()
        u_new -= float(np.dot(u_new, t_new)) * t_new
        u_new /= np.linalg.norm(u_new)
        v_new = np.cross(t_new, u_new)
    else:
        ref = np.array([1., 0., 0.]) if abs(float(t_old[0])) <= .9 else np.array([0., 1., 0.])
        u_old = ref - float(np.dot(ref, t_old)) * t_old
        u_old /= np.linalg.norm(u_old)
        v_old = np.cross(t_old, u_old)

        # 将初始切向对齐至世界 +Z 轴
        t_new = np.array([0., 0., 1.])
        r_align = rotation_between_vectors(t_old, t_new)
        u_new = r_align @ u_old
        u_new -= float(np.dot(u_new, t_new)) * t_new
        u_new /= np.linalg.norm(u_new)
        v_new = np.cross(t_new, u_new)

    new_tangents = np.empty_like(tangents)
    new_tangents[0] = t_new

    for i in range(1, len(tangents)):
        t_cur = tangents[i]
        cross = np.cross(t_old, t_cur)
        sin_th = float(np.linalg.norm(cross))
        cos_th = float(np.clip(np.dot(t_old, t_cur), -1., 1.))
        theta = float(np.arctan2(sin_th, cos_th))
        if sin_th > 1e-12 and theta > 1e-12:
            axis_old = cross / sin_th
            alpha = float(np.dot(axis_old, u_old))
            beta = float(np.dot(axis_old, v_old))

            # 原标架平行移动
            r_old = _rodrigues(axis_old, theta)
            u_old = r_old @ u_old
            u_old -= float(np.dot(u_old, t_cur)) * t_cur
            u_old /= np.linalg.norm(u_old)
            t_old = t_cur
            v_old = np.cross(t_old, u_old)

            # 新标架按缩放角 k * theta 旋转
            axis_new = alpha * u_new + beta * v_new
            r_new = _rodrigues(axis_new, scale * theta)
            t_new = r_new @ t_new
            t_new /= np.linalg.norm(t_new)
            u_new = r_new @ u_new
            u_new -= float(np.dot(u_new, t_new)) * t_new
            u_new /= np.linalg.norm(u_new)
            v_new = np.cross(t_new, u_new)
        else:
            t_old = t_cur
        new_tangents[i] = t_new

    out = np.zeros_like(pts)
    out[1:] = np.cumsum(new_tangents * seg_lengths[:, None], axis=0)
    return out


def _grid(length, step):
    samples = np.arange(0, length, step)
    return np.r_[samples[samples < length-1e-7], length]


def _stations(values):
    ordered = np.sort(values)
    # Floating-point arange/linspace can place two nominally equal stations
    # 1e-13 mm apart, creating a valid but unmeshable zero-width CAD face.
    return ordered[np.r_[np.diff(ordered) > 1e-7, True]]


def _thin_stations(grid, min_gap=0.2):
    """Keep stations at least ``min_gap`` apart.

    The perimeter table and the centre-line stations both contribute sections;
    when the two grids land 0.003 mm apart the loft still "works" but the band
    between them is a zero-width sliver whose surface normal flips, which shows
    up later as a bogus 180 deg crease at that station. Dropping the duplicates
    keeps the geometry identical to the eye and the surface continuous.
    """
    grid = np.asarray(grid, float)
    if grid.size < 3 or min_gap <= 0:
        return grid
    keep = [grid[0]]
    for value in grid[1:-1]:
        if value - keep[-1] >= min_gap:
            keep.append(value)
    if grid[-1] - keep[-1] < min_gap and len(keep) > 1:
        keep[-1] = grid[-1]
    else:
        keep.append(grid[-1])
    return np.asarray(keep, float)


def _resample_contour(points, n=192):
    """CCW, stable +X seam, then uniform closed arc sampling (concavities kept)."""
    p = np.asarray(points, float)
    if np.linalg.norm(p[0]-p[-1]) < 1e-8:
        p = p[:-1]
    if len(p) < 4 or not np.all(np.isfinite(p)):
        raise ValueError('截面轮廓点无效')
    p = p[np.r_[True, np.linalg.norm(np.diff(p, axis=0), axis=1) > 1e-8]]
    if np.sum(p[:, 0]*np.roll(p[:, 1], -1)-p[:, 1]*np.roll(p[:, 0], -1)) < 0:
        p = p[::-1]
    hits = []
    for i, (a, b) in enumerate(zip(p, np.roll(p, -1, axis=0))):
        if (a[1] <= 0 < b[1]) or (b[1] <= 0 < a[1]):
            hit = a+(b-a)*(-a[1]/(b[1]-a[1]))
            hits.append((hit[0], i, hit))
    if not hits:
        raise ValueError('截面局部坐标未包含中心，无法对齐截面')
    _, i, hit = max(hits, key=lambda item: item[0])
    p = np.vstack((hit, p[i+1:], p[:i+1], hit))
    keep = np.r_[True, np.linalg.norm(np.diff(p, axis=0), axis=1) > 1e-8]
    p = p[keep]
    lengths = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
    samples = np.arange(n)*lengths[-1]/n
    return np.column_stack([np.interp(samples, lengths, p[:, k]) for k in range(2)])


def _ring_frames(rings):
    """One continuously transported frame per section ring.

    A section carries its own ``basis_u``/``basis_v``; those bases are computed
    per station and may rotate or flip between neighbouring stations.  The old
    seam rule ("largest x where the local y=0 line crosses the contour") is
    absolute in that local basis, so on an oval contour it can land on the
    opposite end of the long axis from one ring to the next.  The loft then
    pairs two rings roughly half a turn apart and the band folds.

    These frames depend only on the ring centroids, which form the ridge line,
    so they follow the tube instead of the local section basis.
    """
    from core.pp.tube.geometry import rotation_between_vectors

    centroids = np.array([np.asarray(r, float).mean(axis=0) for r in rings])
    if len(centroids) < 2:
        raise ValueError('成型至少需要两个截面')
    tangents = np.empty_like(centroids)
    tangents[0] = centroids[1]-centroids[0]
    tangents[-1] = centroids[-1]-centroids[-2]
    if len(centroids) > 2:
        tangents[1:-1] = centroids[2:]-centroids[:-2]
    lengths = np.linalg.norm(tangents, axis=1)
    if not np.all(np.isfinite(lengths)) or np.any(lengths < 1e-9):
        raise ValueError('截面中心重合或无效，无法确定成型方向')
    tangents /= lengths[:, None]

    seed = np.array([0., 0., 1.])
    if abs(float(np.dot(seed, tangents[0]))) > .9:
        seed = np.array([1., 0., 0.])
    axis = seed-float(np.dot(seed, tangents[0]))*tangents[0]
    axes = [axis/np.linalg.norm(axis)]
    for i in range(1, len(centroids)):
        axis = rotation_between_vectors(tangents[i-1], tangents[i]) @ axes[-1]
        axis = axis-float(np.dot(axis, tangents[i]))*tangents[i]
        norm = np.linalg.norm(axis)
        if norm < 1e-9:
            alt = np.array([1., 0., 0.]) if abs(tangents[i][0]) < .9 else np.array([0., 1., 0.])
            axis = alt-float(np.dot(alt, tangents[i]))*tangents[i]
            norm = np.linalg.norm(axis)
        axes.append(axis/norm)
    return centroids, tangents, np.array(axes)


def _align_ring_sequence(rings):
    """Re-seam every ring in its transported frame; the point set is kept.

    All rings come out with the same winding about the local tangent and with
    their parameter origin on the same side of the contour, so ``ThruSections``
    cannot pair two rings half a turn apart.

    The sample distribution is deliberately left as ``_resample_contour``
    produced it: re-resampling here perturbs the periodic interpolant enough
    that OpenCASCADE returns an inside-out shell (valid topology, volume ~0).
    """
    centroids, tangents, axes = _ring_frames(rings)
    aligned = []
    for ring, origin, tangent, axis in zip(rings, centroids, tangents, axes):
        up = np.cross(tangent, axis)
        q = np.asarray(ring, float)-origin
        x, y = q@axis, q@up
        if np.sum(x*np.roll(y, -1)-y*np.roll(x, -1)) < 0:
            q, x, y = q[::-1], x[::-1], y[::-1]
        hits = []
        for i in range(len(q)):
            j = (i+1) % len(q)
            if (y[i] <= 0 < y[j]) or (y[j] <= 0 < y[i]):
                t = -y[i]/(y[j]-y[i])
                if x[i]+t*(x[j]-x[i]) > 0:
                    hits.append((x[i]+t*(x[j]-x[i]), i))
        if hits:
            _, i = max(hits, key=lambda item: item[0])
            shift = (i+1) % len(q)
        else:
            # Centroid fell outside the contour: fall back to the nearest sample.
            shift = int(np.argmin(np.abs(np.arctan2(y, x))))
        aligned.append(np.roll(q, -shift, axis=0)+origin)
    return aligned


def _select_rings(rings, stations, tolerance=.01, max_span=10.):
    """Retain ends and shape changes; bound every sampled correspondence error."""
    rings, stations = np.asarray(rings), np.asarray(stations)
    if np.any(np.diff(stations) <= 0):
        raise ValueError('成型截面站位必须严格递增')
    selected = {0, len(rings)-1}
    stack = [(0, len(rings)-1)]
    while stack:
        a, b = stack.pop()
        if b-a <= 1:
            continue
        t = (stations[a+1:b]-stations[a])/(stations[b]-stations[a])
        interp = rings[a]+t[:, None, None]*(rings[b]-rings[a])
        errors = np.linalg.norm(rings[a+1:b]-interp, axis=2).max(axis=1)
        k = int(np.argmax(errors))+a+1
        if errors.max() <= tolerance:
            if stations[b]-stations[a] <= max_span:
                continue
            k = (a+b)//2
        selected.add(k)
        stack.extend(((a,k),(k,b)))
    return sorted(selected)


def _drop_sliver_bands(selected, stations, min_gap=.5):
    """Remove rings that sit closer than `min_gap` to their neighbour.

    The end-treatment pass inserts extrapolated stations on the full-length
    axis. Two of them can land ~0.2 mm apart while carrying the same contour,
    and a ruled loft turns that pair into a sliver face — the kind of face that
    makes the mould boolean and the tessellation fragile.

    Both physical ends are kept: the first ring always stays, and a too-close
    last ring replaces its neighbour instead of being dropped, so the model
    still spans the drawing length.
    """
    if len(selected) < 3:
        return list(selected)
    kept = [selected[0]]
    for pos in range(1, len(selected)):
        index = selected[pos]
        if stations[index]-stations[kept[-1]] >= min_gap:
            kept.append(index)
        elif pos == len(selected)-1:
            kept[-1] = index
    return kept


class BaseProcessor:
    def __init__(self):
        self.centerline = None
        self.perimeter_data = []
        self.sections_full = []
        self.mesh = self.shape = None
        self.ellipse_x = self.ellipse_y = None
        self.section_points = 384
        self.num_sections = 152
        self.loft_axial_subdiv = 1
        self.smooth_perimeter = True

    def set_session_data(self, centerline, perimeter_data):
        self.centerline = None if centerline is None else np.asarray(centerline, float)
        self.perimeter_data = list(perimeter_data)

    def set_sections(self, sections):
        self.sections_full = list(sections or [])
        if self.sections_full:
            self.centerline = np.array([s['position'] for s in self.sections_full], float)

    def _finish(self, shape):
        self.shape = shape
        self.mesh = mesh_from_shape(shape)
        return self.mesh

    def get_step_bytes(self):
        if self.shape is None:
            raise ValueError('请先生成模型')
        return step_bytes(self.shape)

    def export_stl(self, output_path):
        self.mesh.export(output_path)
        return output_path

    def _axes(self, positions, rows, s, perimeters):
        if (self.ellipse_x is None) != (self.ellipse_y is None):
            raise ValueError('请同时填写 X/Y 两个全轴长，或同时留空使用前序轴长')
        if self.ellipse_x and self.ellipse_y:
            x = np.full(len(positions), float(self.ellipse_x))
            y = np.full(len(positions), float(self.ellipse_y))
        elif all(r.get('x_length') and r.get('y_length') for r in rows):
            x = np.interp(positions, s, [r['x_length'] for r in rows])
            y = np.interp(positions, s, [r['y_length'] for r in rows])
        else:
            raise ValueError('缺少已确认的椭圆长短轴，请填写 X/Y 全轴长或重新保存含轴长的工艺数据')
        if np.any(x <= 0) or np.any(y <= 0) or not np.all(np.isfinite([x, y])):
            raise ValueError('椭圆轴长必须是有限正数')
        # The axes coming from the process sheet are rounded to 0.01 mm, so a
        # legitimate section can miss its perimeter by a fraction of a percent.
        # Rather than refusing the whole part we scale both axes by the exact
        # factor that restores the measured perimeter (ellipse perimeter is
        # homogeneous in the axes), keeping the measured aspect ratio.
        corrections = []
        for index, (pi, xi, yi) in enumerate(zip(perimeters, x, y)):
            deviation = ellipse_perimeter(xi/2, yi/2) - pi
            if abs(deviation) <= max(.05, pi*.005):
                continue
            scale = pi/ellipse_perimeter(xi/2, yi/2)
            if not np.isfinite(scale) or not 0.8 <= scale <= 1.25:
                raise ValueError('椭圆轴长与前序周长不一致（容差 0.5% 或 0.05 mm），请确认参数')
            corrections.append({
                'station_mm': float(positions[index]),
                'before_mm': [round(float(xi), 4), round(float(yi), 4)],
                'after_mm': [round(float(xi*scale), 4), round(float(yi*scale), 4)],
                'perimeter_mm': round(float(pi), 4),
                'scale': round(float(scale), 6),
            })
            x[index] = xi*scale
            y[index] = yi*scale
        self.axis_corrections = corrections
        if corrections:
            logger.info(
                '椭圆轴长按周长自动匹配：%d/%d 个站位被缩放（最大 %.3f%%），首个 %s',
                len(corrections), len(perimeters),
                max(abs(c['scale']-1) for c in corrections)*100, corrections[0])
        return x/2, y/2


class BellingProcessor(BaseProcessor):
    def __init__(self):
        super().__init__()
        self.belling_length = 200.
        self.wall_thickness = 2.
        self.wall_thickness_source = 'data'
        # 正式几何口径：data 来源先用系统壁厚平台规整结果，再计算芯轴半径。
        # 仅 wall_thickness_source='data' 且为芯轴时生效；腔体不使用壁厚。
        self.regularize_wall_thickness = True
        self.length_allowance = 0.
        self.match_cavity_length = False
        self.exclude_large_end_straight = True
        self.end_straight_segments = None
        # 硬性口径：长芯轴存在小端直圆柱延伸段时，交界 4 mm 光滑圆角过渡必生效。
        self.junction_fillet_mm = 4.0
        self.resample_step_mm = 1.
        self.revolve_segments = 96
        self.cavity_mesh = self.cavity_shape = None

    @staticmethod
    def _uniform_span(z_start, z_end, step=1.0, *, include_start=False, include_end=True):
        """在等径直线圆柱段均匀采样站位，供断面直径汇总与预览使用。"""
        span = float(z_end) - float(z_start)
        if span <= 1e-9:
            return np.empty(0, dtype=float)
        base_step = max(0.5, float(step or 1.0))
        n = max(1, min(800, int(np.ceil(span / base_step))))
        pts = np.linspace(float(z_start), float(z_end), n + 1)
        start_idx = 0 if include_start else 1
        end_idx = None if include_end else -1
        return pts[start_idx:end_idx]

    @staticmethod
    def _append_uniform_tail(grid, radii, outer_diameters, wall, target_end, ext_radius, step=1.0):
        """在末尾等径直线延伸段均匀补齐采样站位。"""
        z_start = float(grid[-1])
        z_tail = BellingProcessor._uniform_span(z_start, target_end, step, include_start=False, include_end=True)
        if len(z_tail) == 0:
            return grid, radii, outer_diameters, wall
        return (
            np.r_[grid, z_tail],
            np.r_[radii, np.full(len(z_tail), float(ext_radius))],
            np.r_[outer_diameters, np.full(len(z_tail), float(outer_diameters[-1]))],
            np.r_[wall, np.full(len(z_tail), float(wall[-1]))],
        )

    @staticmethod
    def _prepend_uniform_head(grid, radii, outer_diameters, wall, ext_len, ext_radius, step=1.0):
        """前段等径直线圆柱延伸（[0, ext_len] 严格保持 ext_radius）并补齐预览采样站位。"""
        ext_len = float(ext_len)
        if ext_len <= 1e-9:
            return grid, radii, outer_diameters, wall
        shifted_grid = grid + ext_len
        z_head = BellingProcessor._uniform_span(0.0, ext_len, step, include_start=True, include_end=False)
        return (
            np.r_[z_head, shifted_grid],
            np.r_[np.full(len(z_head), float(ext_radius)), radii],
            np.r_[np.full(len(z_head), float(outer_diameters[0])), outer_diameters],
            np.r_[np.full(len(z_head), float(wall[0])), wall],
        )

    def _build(self, mandrel=False):
        raw_rows, raw_s, _ = perimeter_series(self.perimeter_data)
        source_length = float(raw_s[-1])
        raw_belling = float(self.belling_length)
        if mandrel and (raw_belling <= 0 or raw_belling > source_length + 1e-6):
            raise ValueError('扩口长度必须在已确认的周长数据范围内')

        wall_regularization = None
        if (
            mandrel
            and self.wall_thickness_source == 'data'
            and getattr(self, 'regularize_wall_thickness', True)
        ):
            raw_rows, wall_regularization = regularize_wall_thickness_rows(raw_rows)
            if not wall_regularization.get('applied'):
                logger.info('扩口芯轴壁厚平台规整未生效，沿用逐站实测壁厚：%s', wall_regularization.get('reason'))

        ls_mm = 0.0
        ls_source = 'none'
        if getattr(self, 'exclude_large_end_straight', True):
            ls_mm, ls_source = detect_large_end_straight(
                raw_rows,
                sections=self.sections_full,
                end_straight_segments=getattr(self, 'end_straight_segments', None),
            )

        rows = _trim_large_end_rows(raw_rows, ls_mm) if ls_mm > 1e-9 else raw_rows
        rows, s, p = perimeter_series(rows)
        if getattr(self, 'smooth_perimeter', True):
            p = smooth_perimeter_series(s, p)

        cavity_length = float(s[-1])
        if mandrel:
            length = raw_belling - ls_mm
            if length <= 1e-6:
                raise ValueError(
                    f'剔除大径端直管段 {ls_mm:.3f} mm 后有效扩口长度不足（当前设置 {raw_belling:.3f} mm）'
                )
        else:
            length = cavity_length

        if length <= 0 or length > cavity_length + 1e-6:
            raise ValueError('扩口长度必须在已确认的周长数据范围内')

        grid = np.unique(np.r_[0, s[(s > 0) & (s < length)], length])
        radii = np.interp(grid, s, p) / (2.0 * np.pi)
        outer_diameters = 2.0 * radii.copy()
        wall = None
        match_cavity = bool(getattr(self, 'match_cavity_length', False))
        profile_interval = [0.0, float(length)]
        extended_end = None
        ext_len = 0.0
        ext_radius = float(min(radii[0], radii[-1]))
        transition_len = 0.0

        if mandrel:
            source_mode = self.wall_thickness_source
            if source_mode == 'data':
                if all(row.get('壁厚(mm)') is not None for row in rows):
                    try:
                        values = np.array([row['壁厚(mm)'] for row in rows], float)
                    except (KeyError, TypeError, ValueError):
                        raise ValueError('前序型线缺少壁厚，请补齐数据或指定统一壁厚')
                    if not np.all(np.isfinite(values)) or np.any(values <= 0):
                        raise ValueError('前序壁厚必须为有限正数')
                    wall = np.interp(grid, s, values)
                elif all('壁厚(mm)' not in row for row in rows) and np.isfinite(float(self.wall_thickness)) and float(self.wall_thickness) > 0:
                    # 当传入数据完全未含「壁厚(mm)」列（例如仅含长度与周长的简易记录）时自动沿用默认统一壁厚
                    wall = np.full(len(grid), float(self.wall_thickness))
                    source_mode = 'constant'
                else:
                    raise ValueError('前序型线缺少壁厚，请补齐数据或指定统一壁厚')
            elif source_mode == 'constant':
                wall = np.full(len(grid), float(self.wall_thickness))
                if not np.all(np.isfinite(wall)) or np.any(wall <= 0):
                    raise ValueError('指定壁厚必须为有限正数')
            else:
                raise ValueError('未知芯轴壁厚来源')
            radii -= wall
            if np.any(radii <= 0):
                raise ValueError('壁厚过大，芯轴半径必须大于零')

            allowance = float(self.length_allowance)
            if allowance < 0:
                raise ValueError('长度余量不能为负')

            base_end = cavity_length if match_cavity else length
            target_end = base_end + allowance
            ext_len = max(0.0, target_end - length)
            r_start = float(radii[0])
            r_end = float(radii[-1])

            # 统一转入标准 X 轴坐标系：小径端在 x = 0，大径端在 x = target_end
            if r_end <= r_start:
                # 常规方向（s=0 大端 → s=length 小端，含等径）：反转使小端落于 x=0
                ext_radius = r_end
                x_flare = (length - grid)[::-1]
                r_flare = radii[::-1]
                outer_x = outer_diameters[::-1]
                wall_x = wall[::-1]
                small_side = 'end'
            else:
                # 反向（s=0 本身为小端）：x=0 本身即为小端
                ext_radius = r_start
                x_flare = grid.copy()
                r_flare = radii.copy()
                outer_x = outer_diameters.copy()
                wall_x = wall.copy()
                small_side = 'start'

            if ext_len > 1e-9:
                extended_end = small_side
                flare_shifted = x_flare + ext_len
                profile_interval = [float(ext_len), float(target_end)]
                shape, build_info = revolve_smooth_mandrel(
                    flare_shifted,
                    r_flare,
                    ext_before=(0.0, ext_radius),
                    fillet_mm=float(getattr(self, 'junction_fillet_mm', 4.0)),
                    axis='x',
                    return_info=True,
                )
                transition_len = float(build_info.get('transition_length_mm', 0.0))
                grid, radii, outer_diameters, wall = self._prepend_uniform_head(
                    x_flare, r_flare, outer_x, wall_x, ext_len, ext_radius, self.resample_step_mm
                )
            else:
                shape, build_info = revolve_smooth_mandrel(
                    x_flare,
                    r_flare,
                    axis='x',
                    return_info=True,
                )
                grid, radii, outer_diameters, wall = x_flare, r_flare, outer_x, wall_x
        else:
            if np.any(radii <= 0):
                raise ValueError('壁厚过大，芯轴半径必须大于零')
            # 扩口腔体同样转入标准 X 轴坐标系：小径端在 x = 0，大径端在 x = cavity_length
            if float(radii[-1]) <= float(radii[0]):
                grid_x = (cavity_length - grid)[::-1]
                radii_x = radii[::-1]
                outer_x = outer_diameters[::-1]
            else:
                grid_x = grid.copy()
                radii_x = radii.copy()
                outer_x = outer_diameters.copy()
            shape = revolve_smooth_cavity_three_face(grid_x, radii_x)
            grid, radii, outer_diameters = grid_x, radii_x, outer_x

        summary = {
            'profile_interval_mm': profile_interval,
            'model_length_mm': float(grid[-1]),
            'source_length_mm': source_length,
            'large_end_straight_mm': float(ls_mm),
            'large_end_straight_source': ls_source,
            'exclude_large_end_straight': bool(getattr(self, 'exclude_large_end_straight', True)),
            'coordinates': 'canonical_x',
            'stations_mm': grid.tolist(),
            'diameters_mm': (2.0 * radii).tolist(),
            'outer_diameters_mm': outer_diameters.tolist(),
            'wall_thickness_mm': wall.tolist() if wall is not None else None,
            'wall_thickness_source': self.wall_thickness_source if mandrel else None,
            'wall_thickness_regularization': wall_regularization if mandrel else None,
            'match_cavity_length': match_cavity if mandrel else None,
            'cavity_length_mm': cavity_length,
            'transition_length_mm': float(transition_len) if mandrel else 0.0,
            'extension_length_mm': float(ext_len) if mandrel else 0.0,
            'extension_diameter_mm': float(2.0 * ext_radius) if mandrel else None,
            'extended_end': extended_end if mandrel else None,
            'end_slope_dr_dz': 0.0 if mandrel else None,
        }
        setattr(self, 'mandrel_profile' if mandrel else 'cavity_profile', summary)
        theta = np.arange(96) * 2.0 * np.pi / 96.0
        rings = [np.column_stack((np.full(96, x_pos), r * np.cos(theta), r * np.sin(theta))) for x_pos, r in zip(grid, radii)]
        return shape, rings

    def generate_model(self):
        return self.generate_mandrel()

    def generate_mandrel(self):
        shape, self._mandrel_rings_3d = self._build(True)
        return self._finish(shape)

    def generate_cavity_model(self):
        self.cavity_shape, self._cavity_rings_3d = self._build(False)
        self.cavity_mesh = mesh_from_shape(self.cavity_shape)
        return self.cavity_mesh

    def get_cavity_step_bytes(self):
        return step_bytes(self.cavity_shape)


class FlatteningProcessor(BaseProcessor):
    def __init__(self):
        super().__init__()
        self.flattening_length = 200.
        self.transition_length = 150.
        self.flattening_allowance = 0.
        # 新增：全管外径周长统一增量（仅新算法压扁/先压扁的压弯生效）。
        self.perimeter_offset_mm = 2.0
        self.total_length = None
        # 新语义：K = 固定长轴 A0 / 短轴 B0（>=1）；None 时取自动反解的 K_default。
        self.flattening_ratio = None
        # 压板方向由最大截面单截面投影自动锁定（与 major_axis 正交）。
        self.press_axis = 'y'
        self.major_axis = None
        self.flattening_info = None
        self.fixed_major_axis_mm = None
        self.default_k = None
        self.k_min = None
        self.k_max = None
        self.applied_perimeter_offset_mm = 0.0
        # 是否启用标准坐标系预处理（小径端放原点、初始切向对齐 +X、xOy 对称、3 面连续闭合实体）
        self.canonical_align = False
        self.native_three_face = False
        self.native_four_face = False
        # 大径端直管段剔除开关（与扩口统一，默认开启）
        self.exclude_large_end_straight = True
        self.end_straight_segments = None
        self.large_end_straight_mm = 0.0
        self.large_end_straight_source = 'none'
        self.effective_length_mm = None

    def _effective_data(self):
        raw_rows, raw_s, _raw_p = perimeter_series(self.perimeter_data)
        raw_total = float(raw_s[-1])
        ls_mm = 0.0
        ls_source = 'none'
        if getattr(self, 'exclude_large_end_straight', True):
            ls_mm, ls_source = detect_large_end_straight(
                raw_rows,
                sections=self.sections_full,
                end_straight_segments=getattr(self, 'end_straight_segments', None),
            )
        if ls_mm > 1e-9:
            rows = _trim_large_end_rows(raw_rows, ls_mm)
            sections_eff = _trim_large_end_sections(self.sections_full, ls_mm, float(raw_s[0]))
        else:
            rows = raw_rows
            sections_eff = list(self.sections_full or [])
        rows, s, p = perimeter_series(rows)
        if getattr(self, 'smooth_perimeter', True):
            p = smooth_perimeter_series(s, p)
        self.large_end_straight_mm = float(ls_mm)
        self.large_end_straight_source = ls_source
        self.effective_length_mm = float(s[-1])
        return rows, s, p, sections_eff, float(ls_mm), ls_source, raw_total

    def _perimeter_series_for_model(self):
        rows, s, p, _sections_eff, _ls_mm, _ls_source, _raw_total = self._effective_data()
        return rows, s, p

    def flattening_defaults(self, perimeter_offset_mm=None):
        offset = float(self.perimeter_offset_mm if perimeter_offset_mm is None else perimeter_offset_mm)
        _rows, s, p, sections_eff, ls_mm, ls_source, raw_total = self._effective_data()
        result = flattening_defaults_from_sections(sections_eff, s, p, offset)
        result.update({
            'large_end_straight_mm': float(ls_mm),
            'large_end_straight_source': ls_source,
            'exclude_large_end_straight': bool(getattr(self, 'exclude_large_end_straight', True)),
            'effective_length_mm': float(s[-1]),
            'source_length_mm': float(raw_total),
        })
        return result

    def resolve_flattening_ratio(self, info=None):
        info = info or self.flattening_defaults()
        if not info.get('valid'):
            raise ValueError(info.get('warning') or '最大截面几何校验未通过，禁止生成')
        if self.flattening_ratio is None:
            return float(info['default_k']), info
        try:
            ratio = float(self.flattening_ratio)
        except (TypeError, ValueError) as exc:
            raise ValueError('扁度 K 必须是数值') from exc
        k_min, k_max = float(info['k_min']), float(info['k_max'])
        if not np.isfinite(ratio) or ratio < k_min - 1e-4 or ratio > k_max + 1e-4:
            raise ValueError(
                f'扁度 K 必须在 {k_min:.3f}–{k_max:.3f} 允许范围内'
                f'（K_default={float(info["default_k"]):.3f} ± 0.3）'
            )
        return ratio, info

    def _ordered_perimeter_from_small_end(self):
        """将周长序列统一排列为「小径端 s=0 → 大径端 s=total」，压扁仍从大径端起算。"""
        _rows, s, p, _sections_eff, ls_mm, _ls_source, raw_total = self._effective_data()
        eff_total = float(s[-1])
        if self.total_length is None:
            total = eff_total
        else:
            total = float(self.total_length)
            # 前端可能仍持有未剔除大端直管段前的总长；开启剔除时自动钳位至有效总长
            if ls_mm > 1e-9 and eff_total < total <= raw_total + 1e-3:
                total = eff_total
        fl, tl = float(self.flattening_length), float(self.transition_length)
        if min(total, fl) <= 0 or tl < 0 or total > eff_total + 1e-6:
            raise ValueError('压扁段和过渡段必须落在模型总长内；总长不能超出周长数据范围')
        if fl > total + 1e-6:
            raise ValueError(f'压扁段长度 ({fl:.1f} mm) 超出剔除直管段后的有效总长 ({total:.1f} mm)')
        if fl + tl > total + 1e-6:
            if ls_mm > 1e-9 and fl + tl <= raw_total + 1e-3:
                tl = max(0.0, total - fl)
            else:
                raise ValueError('压扁段和过渡段必须落在模型总长内；总长不能超出周长数据范围')
        small_end = identify_small_end_side(s, p)
        if small_end == 'end':
            # 常规数据：s=0 为大径端、s[-1] 为小径端；保留大径端起的 [0, total] 再反转成小径端起
            s_large_grid = _stations(np.r_[
                s[s < total],
                _grid(total, min(5., total/max(2, self.num_sections-1))),
                fl, fl+tl, total,
            ])
            s_large_grid = _thin_stations(s_large_grid)
            grid_small = np.sort(total - s_large_grid)
            per = np.interp(total - grid_small, s, p)
        else:
            # s=0 已为小径端、s[-1] 为大径端；保留大径端起的 [s[-1]-total, s[-1]]
            s_start = float(s[-1]) - total
            s_sub = s[(s > s_start) & (s < s[-1])] - s_start
            grid_small = _stations(np.r_[
                0., s_sub,
                _grid(total, min(5., total/max(2, self.num_sections-1))),
                max(0., total - fl - tl), max(0., total - fl), total,
            ])
            grid_small = _thin_stations(grid_small)
            per = np.interp(s_start + grid_small, s, p)
        return grid_small, per, total, fl, tl, small_end

    def canonical_section_dimensions(self):
        """标准坐标系下的三段压扁截面谱：固定最大截面长轴，仅调短轴（不保周长）。

        - 压扁段（距大径端 <= fl）：长半轴取 (P'_i, K_default) 的基准 a_i,0，
          短半轴 b_i=a_i,0/K；
        - 过渡段（fl < d < fl+tl）：局部 K(u) 与局部目标周长 smoothstep 过渡，
          调用 ellipse_axes_from_ratio(P_trans(u), K(u)) 得到半轴；
        - 圆管段（d >= fl+tl）：r_i = P'_i / (2π)。
        全管统一使用 P'_i = P_qa,i + perimeter_offset_mm。
        """
        grid, per, total, fl, tl, small_end = self._ordered_perimeter_from_small_end()
        info = self.flattening_defaults()
        ratio, info = self.resolve_flattening_ratio(info)
        self.resolved_flattening_ratio = ratio
        offset = float(self.perimeter_offset_mm)
        default_ratio = float(info['default_k'])
        self.flattening_info = info
        self.major_axis = info['major_axis']
        self.press_axis = info['press_axis']
        self.fixed_major_axis_mm = float(info['fixed_major_axis_mm'])
        self.default_k = default_ratio
        self.k_min = float(info['k_min'])
        self.k_max = float(info['k_max'])
        self.applied_perimeter_offset_mm = offset
        dims = []
        for x_pos, perimeter_qa in zip(grid, per):
            perimeter_adj = float(perimeter_qa) + offset
            dist_from_large = total - float(x_pos)
            dims.append(flattening_section_axes(
                perimeter_adj,
                default_ratio=default_ratio,
                ratio=ratio,
                dist_from_large=dist_from_large,
                flattening_length=fl,
                transition_length=tl,
            ))
        self._resolved_small_end = small_end
        return grid, np.asarray(dims, float)

    def section_dimensions(self):
        if self.canonical_align:
            return self.canonical_section_dimensions()
        rows, s, p = perimeter_series(self.perimeter_data)
        if getattr(self, 'smooth_perimeter', True):
            p = smooth_perimeter_series(s, p)
        total = float(self.total_length or s[-1])
        fl, tl = float(self.flattening_length), float(self.transition_length)
        if min(total, fl) <= 0 or tl < 0 or total > s[-1]+1e-6 or fl+tl > total+1e-6:
            raise ValueError('压扁段和过渡段必须落在模型总长内；总长不能超出周长数据范围')
        grid = _stations(np.r_[s[s < total], _grid(total, min(5., total/max(2, self.num_sections-1))), fl, fl+tl, total])
        # 实测站位（约 1 mm）与强制网格（`min(5, total/(num-1))`）交错时会留下
        # 0.001–0.2 mm 的窄带：放样照样成功，但那条带的法向会翻转，肉眼看到的就是
        # 「某一段突然折一下」（大径端口附近尤其明显）。合并窄带后体积变化 < 1e-6
        # （实测 1093100.607 → 1093100.608 mm³），而几何连续。
        grid = _thin_stations(grid)
        per = np.interp(grid, s, p)
        allowance = float(self.flattening_allowance)
        if allowance < 0:
            raise ValueError('压扁余量不能为负')
        dims = []
        if self.flattening_ratio is not None:
            ratio = float(self.flattening_ratio)
            if not np.isfinite(ratio) or ratio <= 0:
                raise ValueError('扁度必须是有限正数')
            for z, pi in zip(grid, per):
                t = 0. if z <= fl else (1. if tl == 0 else min(1., (z-fl)/tl))
                k = ratio + (1. - ratio) * smoothstep(t)
                dims.append(_flattened_axes(pi, k, allowance))
            return grid, np.array(dims)
        a, b = self._axes(grid, rows, s, per)
        # Preserve P while moving toward a circle; linear interpolation of both
        # axes would change circumference. Preserve the orientation of long axis.
        for z, pi, ai, bi in zip(grid, per, a, b):
            t = 0 if z <= fl else (1 if tl == 0 else min(1., (z-fl)/tl))
            t = t*t*(3-2*t)
            short = min(ai, bi)-allowance/2
            short += (pi/(2*np.pi)-short)*t
            major, minor = ellipse_params_from_perimeter(pi, 2*short)
            dims.append((major, minor) if ai >= bi else (minor, major))
        return grid, np.array(dims)

    def generate_model(self):
        if self.canonical_align:
            grid, dims = self.canonical_section_dimensions()
            points = np.column_stack((grid, np.zeros_like(grid), np.zeros_like(grid)))
            normals = np.repeat(np.array([[1., 0., 0.]]), len(grid), axis=0)
            horizontal, _vertical = press_frame(
                normals, press_vector(self.press_axis), np.array([0., 0., 1.]),
            )
            self.generated_stations, self.generated_axes = grid, dims
            self.generated_centerline = points
            self.native_three_face = True
            self.native_four_face = False
            keep_idx = [
                int(np.argmin(np.abs((grid[-1] - grid) - float(self.flattening_length)))),
                int(np.argmin(np.abs((grid[-1] - grid) - float(self.flattening_length + self.transition_length)))),
            ]
            return self._finish(_build_three_face_solid(points, normals, horizontal, dims, keep_indices=keep_idx))
        grid, dims = self.section_dimensions()
        wires = [ellipse_wire([0, 0, z], [0, 0, 1], [1, 0, 0], a, b) for z, (a, b) in zip(grid, dims)]
        self.generated_stations, self.generated_axes = grid, dims
        self.native_four_face = False
        return self._finish(loft(wires))


class BendingProcessor(FlatteningProcessor):
    def __init__(self):
        super().__init__()
        self.flattening_executed = False
        self.bend_percent = 100
        self.bend_warning = None
        self.trim_non_monotonic_bend = False
        self.true_centerline = None
        self.centerline_source = 'sections'
        self.centerline_warning = None
        self.bend_monotonic_report = None
        self.effective_model_length_mm = None
        self.centerline_clean_info = None
        self.bending_reference_mode = 'centerline'
        self.bending_profile_side = 'auto'
        self.profile_lines = None
        self.profile_source = None
        self.profile_bend_info = None
        self.generated_profile_curve = None
        self.smooth_large_end_isocline = True
        self.isocline_fix_report = None
        self.inherited_belling_profile = None
        self.belling_inherit_source = None
        self.belling_inheritance_info = None

    def _resolve_canonical_centerline(self, sections_eff, small_end, ls_mm):
        """解析规范 xOy 系中心线（小径端原点、初始切向 +X、拱起朝 +Y），已按 ls_mm 剔除大端直管段。"""
        from core.rfm.bending_centerline import (
            clean_section_centerline,
            trim_centerline_large_end,
        )

        true_cl = self.true_centerline
        if true_cl is not None:
            arr = np.asarray(true_cl, dtype=float)
            if arr.ndim == 2 and arr.shape[1] == 3 and len(arr) >= 4 and np.all(np.isfinite(arr)):
                cl_aligned = canonicalize_centerline_xoy(arr, small_end='start')
                if ls_mm > 1e-9:
                    cl_aligned = trim_centerline_large_end(cl_aligned, ls_mm)
                self.centerline_clean_info = None
                return cl_aligned

        if sections_eff and len(sections_eff) >= 2:
            cl_aligned, _arc_small, clean_info = clean_section_centerline(
                sections_eff, small_end=small_end,
            )
            self.centerline_clean_info = clean_info
            return cl_aligned

        cl = self.centerline
        if cl is None or len(cl) < 2 or not np.all(np.isfinite(cl)):
            raise ValueError('压弯缺少有效中心线，请重新读取管件')
        cl_aligned = canonicalize_centerline_xoy(cl, small_end=small_end)
        if ls_mm > 1e-9:
            cl_aligned = trim_centerline_large_end(cl_aligned, ls_mm)
        self.centerline_clean_info = None
        return cl_aligned

    def _generate_profile_based_model(self):
        from core.rfm.bending_centerline import (
            check_and_trim_monotonic_bend,
            offset_sections_from_profile_curve,
            prepare_profile_reference_curve,
        )

        _rows, s, p, _sections_eff, ls_mm, _ls_source, _raw_total = self._effective_data()
        small_end = identify_small_end_side(s, p)
        if small_end == 'end':
            s_small = np.sort(s[-1] - s)
            p_small = p[::-1]
        else:
            s_small = s.copy()
            p_small = p.copy()
        perim_eff_len = float(s_small[-1])

        p_ref_aligned, prep_meta = prepare_profile_reference_curve(
            self.profile_lines,
            side=getattr(self, 'bending_profile_side', 'auto'),
            exclude_large_end_straight=bool(getattr(self, 'exclude_large_end_straight', True)),
            ls_mm=ls_mm,
            end_straight_segments=getattr(self, 'end_straight_segments', None),
            sections_full=self.sections_full,
        )

        p_ref_final, mono_report = check_and_trim_monotonic_bend(
            p_ref_aligned,
            trim_enabled=bool(getattr(self, 'trim_non_monotonic_bend', False)),
            curve_label=f"基准型线（{prep_meta['side_label']}）",
        )
        self.bend_monotonic_report = mono_report
        arc_p = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(p_ref_final, axis=0), axis=1))]
        total_p_len = float(arc_p[-1])
        if total_p_len <= 1e-6:
            raise ValueError('基准型线有效长度不足，无法生成压弯模型')
        self.effective_model_length_mm = total_p_len

        step = min(5.0, total_p_len / max(2, int(self.num_sections) - 1))
        use_four_curve = bool(getattr(self, 'smooth_large_end_isocline', True))
        if use_four_curve:
            n_st = max(120, min(220, int(self.num_sections)))
            grid = np.linspace(0.0, total_p_len, n_st)
        else:
            grid = _thin_stations(_stations(np.r_[arc_p, _grid(total_p_len, step), total_p_len]))

        orig_p_len = float(mono_report.get('original_length_mm') or total_p_len)
        keep_ratio = (total_p_len / orig_p_len) if (mono_report.get('truncated') and orig_p_len > 1e-6) else 1.0
        # 若关闭剔除直管段且对算法 A 主体型线做了外延，有效周长仍来自未裁除前全长或主体，按比例严格映射
        s_perim_target = (grid / total_p_len) * (perim_eff_len * keep_ratio)
        p_mapped = np.interp(s_perim_target, s_small, p_small)

        keep_idx = None
        if self.flattening_executed:
            info = self.flattening_defaults()
            ratio, info = self.resolve_flattening_ratio(info)
            self.resolved_flattening_ratio = ratio
            offset = float(self.perimeter_offset_mm)
            default_ratio = float(info['default_k'])
            self.flattening_info = info
            self.major_axis = info['major_axis']
            self.press_axis = info['press_axis']
            self.fixed_major_axis_mm = float(info['fixed_major_axis_mm'])
            self.default_k = default_ratio
            self.k_min = float(info['k_min'])
            self.k_max = float(info['k_max'])
            self.applied_perimeter_offset_mm = offset
            fl = float(self.flattening_length)
            tl = float(self.transition_length)
            if fl > total_p_len + 1e-6:
                raise ValueError(
                    f'压扁段长度 ({fl:.1f} mm) 超出当前压弯有效长度 ({total_p_len:.1f} mm)，请减小压扁段长度'
                )
            if fl + tl > total_p_len + 1e-6:
                tl = max(0.0, total_p_len - fl)
            grid = _thin_stations(
                _stations(np.r_[grid, max(0.0, total_p_len - fl - tl), max(0.0, total_p_len - fl), total_p_len]),
                min_gap=(0.5 if use_four_curve else 0.2),
            )
            s_perim_target = (grid / total_p_len) * (perim_eff_len * keep_ratio)
            p_mapped = np.interp(s_perim_target, s_small, p_small)
            keep_idx = [
                int(np.argmin(np.abs((total_p_len - grid) - fl))),
                int(np.argmin(np.abs((total_p_len - grid) - (fl + tl)))),
            ]

        if use_four_curve:
            from core.rfm.bending_centerline import regularize_bending_four_curves
            p_scaled, p_mapped, iso_report = regularize_bending_four_curves(
                grid,
                p_ref_final,
                p_mapped,
                mode='profile',
                side=prep_meta['resolved_side'],
                bend_percent=float(self.bend_percent),
                perimeter_offset_mm=(float(self.perimeter_offset_mm) if self.flattening_executed else 0.0),
            )
            p_scaled[:, 2] = 0.0
            self.isocline_fix_report = iso_report
        else:
            p_grid = np.column_stack([np.interp(grid, arc_p, p_ref_final[:, i]) for i in range(3)])
            p_grid[:, 2] = 0.0
            p_scaled = scale_centerline_curvature(p_grid, self.bend_percent, zero_axis='x')
            p_scaled[:, 2] = 0.0
            self.isocline_fix_report = None

        if self.flattening_executed:
            dims = np.asarray([
                flattening_section_axes(
                    float(p_qa) + offset,
                    default_ratio=default_ratio,
                    ratio=ratio,
                    dist_from_large=total_p_len - float(x_pos),
                    flattening_length=fl,
                    transition_length=tl,
                )
                for x_pos, p_qa in zip(grid, p_mapped)
            ], float)
        else:
            dims = np.repeat((p_mapped / (2.0 * np.pi))[:, None], 2, axis=1)

        tx = np.gradient(p_scaled[:, 0], grid)
        ty = np.gradient(p_scaled[:, 1], grid)
        tn = np.maximum(np.hypot(tx, ty), 1e-12)
        t_tmp = np.column_stack([tx / tn, ty / tn, np.zeros(len(grid), dtype=float)])
        horizontal, _vertical = press_frame(
            t_tmp, press_vector(self.press_axis), np.array([0., 0., 1.]),
        )

        centers, normals, offset_info = offset_sections_from_profile_curve(
            p_scaled,
            grid,
            dims,
            horizontal,
            side=prep_meta['resolved_side'],
            bend_percent=self.bend_percent,
        )
        self.generated_stations, self.generated_axes = grid, dims
        self.generated_centerline = centers
        self.generated_profile_curve = p_scaled
        self.bend_warning = check_bend_curvature(centers, dims)
        self.profile_bend_info = {
            **prep_meta,
            **offset_info,
            'profile_source': self.profile_source,
        }
        self.native_three_face = True
        self.native_four_face = False
        return self._finish(_build_three_face_solid(centers, normals, horizontal, dims, keep_indices=keep_idx))

    def generate_model(self):
        from core.rfm.bending_centerline import check_and_trim_monotonic_bend

        if self.canonical_align:
            if str(getattr(self, 'bending_reference_mode', 'centerline') or 'centerline').strip().lower() == 'profile':
                return self._generate_profile_based_model()
            _rows, s, p, sections_eff, ls_mm, _ls_source, _raw_total = self._effective_data()
            small_end = identify_small_end_side(s, p)
            cl_aligned = self._resolve_canonical_centerline(sections_eff, small_end, ls_mm)

            use_four_curve = bool(getattr(self, 'smooth_large_end_isocline', True))
            cl_final, mono_report = check_and_trim_monotonic_bend(
                cl_aligned,
                trim_enabled=bool(getattr(self, 'trim_non_monotonic_bend', False)),
            )
            self.bend_monotonic_report = mono_report
            arc_final = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(cl_final, axis=0), axis=1))]
            total_cl_len = float(arc_final[-1])
            if total_cl_len <= 1e-6:
                raise ValueError('压弯有效中心线长度不足，无法生成模型')

            # 链路一自动同源继承扩口外径母线（优先复用已保存扩口型腔会话，否则按同源算法提取）
            exclude_ls = bool(getattr(self, 'exclude_large_end_straight', True))
            inherited = getattr(self, 'inherited_belling_profile', None)
            inherit_used = None
            if (
                isinstance(inherited, dict)
                and inherited.get('stations_mm')
                and inherited.get('diameters_mm')
                and bool(inherited.get('exclude_large_end_straight', True)) == exclude_ls
            ):
                s_cand = np.asarray(inherited['stations_mm'], dtype=float)
                d_cand = np.asarray(inherited['diameters_mm'], dtype=float)
                if len(s_cand) >= 2 and len(s_cand) == len(d_cand) and np.all(np.isfinite(s_cand)) and np.all(np.isfinite(d_cand)) and np.all(d_cand > 0):
                    s_small = s_cand - float(s_cand[0])
                    p_small = np.pi * d_cand
                    inherit_used = {
                        'applied': True,
                        'source': str(getattr(self, 'belling_inherit_source', None) or 'saved_belling_cavity'),
                        'cavity_length_mm': round(float(s_small[-1]), 3),
                        'large_end_straight_mm': round(float(inherited.get('large_end_straight_mm') or ls_mm), 3),
                        'small_diameter_mm': round(float(d_cand[0]), 3),
                        'large_diameter_mm': round(float(d_cand[-1]), 3),
                    }
            if inherit_used is None:
                try:
                    bell_prof = extract_belling_outer_profile(
                        self.perimeter_data,
                        sections_full=self.sections_full,
                        end_straight_segments=getattr(self, 'end_straight_segments', None),
                        exclude_large_end_straight=exclude_ls,
                        smooth_perimeter=bool(getattr(self, 'smooth_perimeter', True)),
                    )
                    s_small = bell_prof['stations_mm']
                    p_small = bell_prof['perimeters_mm']
                    radii_b = bell_prof['radii_mm']
                    inherit_used = {
                        'applied': True,
                        'source': 'auto_belling_outer',
                        'cavity_length_mm': round(float(bell_prof['cavity_length_mm']), 3),
                        'large_end_straight_mm': round(float(bell_prof['large_end_straight_mm']), 3),
                        'small_diameter_mm': round(float(2.0 * radii_b[0]), 3),
                        'large_diameter_mm': round(float(2.0 * radii_b[-1]), 3),
                    }
                except Exception as exc:  # noqa: BLE001
                    logger.warning('扩口外径母线自动提取失败，回退当前有效周长：%s', exc)
                    if small_end == 'end':
                        s_small = np.sort(s[-1] - s)
                        p_small = p[::-1]
                    else:
                        s_small = s.copy()
                        p_small = p.copy()
                    inherit_used = {
                        'applied': False,
                        'source': 'perimeter_fallback',
                        'reason': str(exc),
                    }
            self.belling_inheritance_info = inherit_used
            perim_eff_len = float(s_small[-1])

            # 未截断且扩口外径与中心线长度相近时，1:1 沿用扩口外径全长进行中心线拟合压弯
            if (
                not mono_report.get('truncated')
                and use_four_curve
                and abs(total_cl_len - perim_eff_len) <= max(15.0, 0.05 * perim_eff_len)
            ):
                model_len = perim_eff_len
            else:
                model_len = total_cl_len
            self.effective_model_length_mm = model_len

            step = min(5.0, model_len / max(2, int(self.num_sections) - 1))
            if use_four_curve:
                n_st = max(120, min(220, int(self.num_sections)))
                grid = np.linspace(0.0, model_len, n_st)
            else:
                grid = _thin_stations(_stations(np.r_[arc_final, _grid(model_len, step), model_len]))

            # 按归一化站位映射扩口外径周长；若发生非单向弯曲物理截断，则按保留比例只截取前段
            orig_cl_len = float(mono_report.get('original_length_mm') or total_cl_len)
            keep_ratio = (total_cl_len / orig_cl_len) if (mono_report.get('truncated') and orig_cl_len > 1e-6) else 1.0
            s_perim_target = (grid / model_len) * (perim_eff_len * keep_ratio)
            p_mapped = np.interp(s_perim_target, s_small, p_small)

            keep_idx = None
            if self.flattening_executed:
                info = self.flattening_defaults()
                ratio, info = self.resolve_flattening_ratio(info)
                self.resolved_flattening_ratio = ratio
                offset = float(self.perimeter_offset_mm)
                default_ratio = float(info['default_k'])
                self.flattening_info = info
                self.major_axis = info['major_axis']
                self.press_axis = info['press_axis']
                self.fixed_major_axis_mm = float(info['fixed_major_axis_mm'])
                self.default_k = default_ratio
                self.k_min = float(info['k_min'])
                self.k_max = float(info['k_max'])
                self.applied_perimeter_offset_mm = offset
                fl = float(self.flattening_length)
                tl = float(self.transition_length)
                if fl > model_len + 1e-6:
                    raise ValueError(
                        f'压扁段长度 ({fl:.1f} mm) 超出当前压弯有效长度 ({model_len:.1f} mm)，请减小压扁段长度'
                    )
                if fl + tl > model_len + 1e-6:
                    tl = max(0.0, model_len - fl)
                # 重新插入关键过渡站位，确保压扁/过渡边界清晰
                grid = _thin_stations(
                    _stations(np.r_[grid, max(0.0, model_len - fl - tl), max(0.0, model_len - fl), model_len]),
                    min_gap=(0.5 if use_four_curve else 0.2),
                )
                s_perim_target = (grid / model_len) * (perim_eff_len * keep_ratio)
                p_mapped = np.interp(s_perim_target, s_small, p_small)
                keep_idx = [
                    int(np.argmin(np.abs((model_len - grid) - fl))),
                    int(np.argmin(np.abs((model_len - grid) - (fl + tl)))),
                ]

            if use_four_curve:
                from core.rfm.bending_centerline import regularize_bending_four_curves
                points, p_mapped, iso_report = regularize_bending_four_curves(
                    grid,
                    cl_final,
                    p_mapped,
                    mode='centerline',
                    side='lower',
                    bend_percent=float(self.bend_percent),
                    perimeter_offset_mm=(float(self.perimeter_offset_mm) if self.flattening_executed else 0.0),
                )
                self.isocline_fix_report = iso_report
            else:
                s_cl_map = (grid / model_len) * total_cl_len
                points = np.column_stack([np.interp(s_cl_map, arc_final, cl_final[:, i]) for i in range(3)])
                points = scale_centerline_curvature(points, self.bend_percent, zero_axis='x')
                self.isocline_fix_report = None

            if self.flattening_executed:
                dims = np.asarray([
                    flattening_section_axes(
                        float(p_qa) + offset,
                        default_ratio=default_ratio,
                        ratio=ratio,
                        dist_from_large=model_len - float(x_pos),
                        flattening_length=fl,
                        transition_length=tl,
                    )
                    for x_pos, p_qa in zip(grid, p_mapped)
                ], float)
            else:
                dims = np.repeat((p_mapped / (2.0 * np.pi))[:, None], 2, axis=1)

            frames = transport_frames(points)
            normals = np.asarray([frame[0] for frame in frames], float)
            horizontal, _vertical = press_frame(
                normals, press_vector(self.press_axis), np.array([0., 0., 1.]),
            )
            self.generated_stations, self.generated_axes = grid, dims
            self.generated_centerline = points
            self.bend_warning = check_bend_curvature(points, dims)
            self.native_three_face = True
            self.native_four_face = False
            return self._finish(_build_three_face_solid(points, normals, horizontal, dims, keep_indices=keep_idx))

        rows, s, p = perimeter_series(self.perimeter_data)
        if getattr(self, 'smooth_perimeter', True):
            p = smooth_perimeter_series(s, p)
        cl = self.centerline
        if cl is None or len(cl) < 2 or not np.all(np.isfinite(cl)):
            raise ValueError('压弯缺少有效中心线，请重新读取管件')
        if self.sections_full and len(self.sections_full) == len(cl):
            arc = np.array([row['cumulative_length'] for row in self.sections_full], float)
            arc -= arc[0]
        else:
            arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(cl, axis=0), axis=1))]
        if not np.all(np.isfinite(arc)) or np.any(np.diff(arc) < 1e-8):
            raise ValueError('中心线站位必须有限且严格递增')
        if np.any(np.linalg.norm(np.diff(cl,axis=0),axis=1) < 1e-8):
            raise ValueError('中心线存在重复点')
        if arc[-1] > s[-1]+max(.05, s[-1]*.001):
            raise ValueError('中心线长度超出工艺截面数据范围')
        if self.flattening_executed:
            grid, dims = self.section_dimensions()
            if abs(grid[-1]-arc[-1]) > max(.05, arc[-1]*.001):
                raise ValueError('压弯前的压扁模型总长与中心线不一致')
        else:
            grid = _thin_stations(_stations(np.r_[arc, s[s < arc[-1]], arc[-1]]))
            dims = np.repeat((np.interp(grid, s, p)/(2*np.pi))[:, None], 2, axis=1)
        points = np.column_stack([np.interp(grid, arc, cl[:, i]) for i in range(3)])
        points = scale_centerline_curvature(points, self.bend_percent)
        frames = transport_frames(points)
        self.generated_stations, self.generated_axes = grid, dims
        self.generated_centerline = points
        self.bend_warning = check_bend_curvature(points, dims)
        self.native_four_face = False
        wires = [ellipse_wire(c, n, u, a, b) for c, (n, u, v), (a, b) in zip(points, frames, dims)]
        return self._finish(loft(wires))


class ShapingProcessor(BaseProcessor):
    def __init__(self):
        super().__init__()
        self.inner_mesh = self.inner_shape = None
        self.inner_rings_3d = None

    def _measured_shape(self, inner=False):
        if len(self.sections_full) < 2:
            raise ValueError('成型需要完整的原始截面轮廓，请重新读取并保存 STP 管件')
        key = 'inner_2d' if inner else 'outer_2d'
        n = max(384, int(self.section_points))
        rings = []
        for sec in self.sections_full:
            if not sec.get(key) or not sec.get('basis_u') or not sec.get('basis_v'):
                raise ValueError('截面缺少局部轮廓或坐标基，请重新分析 STP')
            points = _resample_contour(sec[key], n)
            world = np.asarray(sec['position'])+points[:, :1]*sec['basis_u']+points[:, 1:]*sec['basis_v']
            rings.append(world)
        # The per-section basis can flip between stations; re-seam in a
        # transported frame so the loft cannot pair rings half a turn apart.
        rings = _align_ring_sequence(rings)
        stations = [float(s['cumulative_length']) for s in self.sections_full]
        selected = _drop_sliver_bands(_select_rings(rings, stations), stations)
        chosen = [rings[i] for i in selected]
        self.selected_station_indices = selected
        if inner:
            self.inner_rings_3d = chosen
        self.generated_rings = chosen
        return loft([contour_wire(r) for r in chosen])

    def generate_model(self):
        return self._finish(self._measured_shape())

    def generate_inner_mold(self):
        self.inner_shape = self._measured_shape(True)
        self.inner_mesh = mesh_from_shape(self.inner_shape)
        return self.inner_mesh

    def get_inner_step_bytes(self):
        return step_bytes(self.inner_shape)


PROCESSOR_MAP = {'belling': BellingProcessor, 'flattening': FlatteningProcessor,
                 'bending': BendingProcessor, 'shaping': ShapingProcessor}


def get_processor(operation):
    if operation not in PROCESSOR_MAP:
        raise ValueError(f'未知操作: {operation}')
    return PROCESSOR_MAP[operation]()
