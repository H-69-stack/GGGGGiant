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
    revolve_profile, revolve_smooth_mandrel,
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
    pts = np.asarray(points, float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2 or not np.all(np.isfinite(pts)):
        raise ValueError('中心线点集无效，无法执行坐标系预处理')
    if small_end == 'end':
        pts = pts[::-1].copy()
    else:
        pts = pts.copy()

    # 1) 小径端口面中心平移到原点
    pts -= pts[0]
    chord = pts[-1] - pts[0]
    chord_len = float(np.linalg.norm(chord))
    tangent = np.zeros(3)
    for index in range(1, len(pts)):
        candidate = pts[index] - pts[0]
        if float(np.linalg.norm(candidate)) > 1e-9:
            tangent = candidate
            break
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
    return aligned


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
        self.wall_thickness_source = 'constant'
        self.length_allowance = 0.
        self.match_cavity_length = False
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
        """小端位于 s=0 时，将扩口段平移 [0, ext_len] 后并在前段等径直线段均匀补齐站位。"""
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
        rows, s, p = perimeter_series(self.perimeter_data)
        cavity_length = float(s[-1])
        length = float(self.belling_length) if mandrel else cavity_length
        if length <= 0 or length > cavity_length + 1e-6:
            raise ValueError('扩口长度必须在已确认的周长数据范围内')
        grid = np.unique(np.r_[0, s[(s > 0) & (s < length)], length])
        radii = np.interp(grid, s, p)/(2*np.pi)
        outer_diameters = 2*radii.copy()
        wall = None
        match_cavity = bool(getattr(self, 'match_cavity_length', False))
        profile_interval = [0., length]
        ext_before = None
        ext_after = None
        extended_end = None
        ext_len = 0.0
        ext_radius = float(min(radii[0], radii[-1]))
        if mandrel:
            if self.wall_thickness_source == 'data':
                try:
                    values = np.array([row['壁厚(mm)'] for row in rows], float)
                except (KeyError, TypeError, ValueError):
                    raise ValueError('前序型线缺少壁厚，请补齐数据或指定统一壁厚')
                if not np.all(np.isfinite(values)) or np.any(values <= 0):
                    raise ValueError('前序壁厚必须为有限正数')
                wall = np.interp(grid, s, values)
            elif self.wall_thickness_source == 'constant':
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
            flare_z = grid.copy()
            flare_r = radii.copy()
            base_end = cavity_length if match_cavity else length
            target_end = base_end + allowance
            ext_len = max(0.0, target_end - length)
            r_start = float(flare_r[0])
            r_end = float(flare_r[-1])
            ext_radius = float(min(r_start, r_end))
            if ext_len > 1e-9:
                if r_end <= r_start:
                    # 常规情况（含等径）：小端在扩口段末端 s = belling_length，沿 +Z 直线圆柱拉伸
                    extended_end = 'end'
                    ext_radius = r_end
                    ext_after = (float(target_end), ext_radius)
                    grid, radii, outer_diameters, wall = self._append_uniform_tail(
                        grid, radii, outer_diameters, wall, target_end, ext_radius, self.resample_step_mm
                    )
                else:
                    # 反向情况：小端在 s = 0，从 s = 0 向外直线圆柱拉伸，并整体平移至 Z ∈ [0, target_end]
                    extended_end = 'start'
                    ext_radius = r_start
                    flare_z = flare_z + ext_len
                    profile_interval = [float(ext_len), float(target_end)]
                    ext_before = (0.0, ext_radius)
                    grid, radii, outer_diameters, wall = self._prepend_uniform_head(
                        grid, radii, outer_diameters, wall, ext_len, ext_radius, self.resample_step_mm
                    )
            shape = revolve_smooth_mandrel(flare_z, flare_r, ext_before=ext_before, ext_after=ext_after)
        else:
            if np.any(radii <= 0):
                raise ValueError('壁厚过大，芯轴半径必须大于零')
            # A planar profile revolved by CAD keeps true circles and fractional ends.
            shape = revolve_profile(np.r_[grid, grid[-1], grid[0]], np.r_[radii, 0, 0])
        summary = {
            'profile_interval_mm': profile_interval, 'model_length_mm': float(grid[-1]),
            'stations_mm': grid.tolist(), 'diameters_mm': (2*radii).tolist(),
            'outer_diameters_mm': outer_diameters.tolist(),
            'wall_thickness_mm': wall.tolist() if wall is not None else None,
            'wall_thickness_source': self.wall_thickness_source if mandrel else None,
            'match_cavity_length': match_cavity if mandrel else None,
            'cavity_length_mm': cavity_length,
            'transition_length_mm': 0.0,
            'extension_length_mm': float(ext_len) if mandrel else 0.0,
            'extension_diameter_mm': float(2.0 * ext_radius) if mandrel else None,
            'extended_end': extended_end if mandrel else None,
            'end_slope_dr_dz': 0.0 if mandrel else None,
        }
        setattr(self, 'mandrel_profile' if mandrel else 'cavity_profile', summary)
        theta = np.arange(96)*2*np.pi/96
        rings = [np.column_stack((r*np.cos(theta), r*np.sin(theta), np.full(96, z))) for z, r in zip(grid, radii)]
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
        self.total_length = None
        # 扁度 K = 水平轴 / 竖直轴（全轴长比）：1.0 为圆，>1 水平更长，<1 竖直更长。
        # None 时沿用前序实测长短轴（供一体化流水线与历史调用兼容）。
        self.flattening_ratio = None
        # 压板方向：'y'（竖直，默认）、'z'（前后）、'x'（左右）
        self.press_axis = 'y'
        # 是否启用标准坐标系预处理（小径端放原点、初始切向对齐 +X、xOy 对称、双弧镜像 4 面放样）
        self.canonical_align = False
        self.native_four_face = False

    def _ordered_perimeter_from_small_end(self):
        """将周长序列统一排列为「小径端 s=0 → 大径端 s=total」，压扁仍从大径端起算。"""
        rows, s, p = perimeter_series(self.perimeter_data)
        total = float(self.total_length or s[-1])
        fl, tl = float(self.flattening_length), float(self.transition_length)
        if min(total, fl) <= 0 or tl < 0 or total > s[-1]+1e-6 or fl+tl > total+1e-6:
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
        """标准坐标系下的压扁截面谱：grid 从原点小径端(0)到大径端(total)，压扁段从大径端起算。"""
        grid, per, total, fl, tl, small_end = self._ordered_perimeter_from_small_end()
        allowance = float(self.flattening_allowance)
        if allowance < 0:
            raise ValueError('压扁余量不能为负')
        ratio = 1.0 if self.flattening_ratio is None else float(self.flattening_ratio)
        if not np.isfinite(ratio) or ratio <= 0:
            raise ValueError('扁度必须是有限正数')
        dims = []
        for x_pos, pi in zip(grid, per):
            dist_from_large = total - float(x_pos)
            t = 0. if dist_from_large <= fl else (1. if tl == 0 else min(1., (dist_from_large - fl) / tl))
            k = ratio + (1. - ratio) * smoothstep(t)
            dims.append(_flattened_axes(pi, k, allowance))
        self._resolved_small_end = small_end
        return grid, np.asarray(dims, float)

    def section_dimensions(self):
        if self.canonical_align:
            return self.canonical_section_dimensions()
        rows, s, p = perimeter_series(self.perimeter_data)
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
            self.native_four_face = True
            return self._finish(_build_xoy_mirrored_solid(points, normals, horizontal, dims))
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

    def generate_model(self):
        rows, s, p = perimeter_series(self.perimeter_data)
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

        if self.canonical_align:
            small_end = identify_small_end_side(s, p)
            # 中心线预处理：小径端放原点、初始切向对齐 +X、关于 xOy 面对称且拱起朝 +Y
            cl_aligned = canonicalize_centerline_xoy(cl, small_end=small_end)
            if small_end == 'end':
                arc_small = np.sort(arc[-1] - arc)
                s_small = np.sort(s[-1] - s)
                p_small = p[::-1]
            else:
                arc_small = arc.copy()
                s_small = s.copy()
                p_small = p.copy()

            if self.flattening_executed:
                grid, dims = self.canonical_section_dimensions()
                if abs(grid[-1] - arc_small[-1]) > max(.05, arc_small[-1] * .001):
                    raise ValueError('压弯前的压扁模型总长与中心线不一致')
            else:
                grid = _thin_stations(_stations(np.r_[arc_small, s_small[s_small < arc_small[-1]], arc_small[-1]]))
                dims = np.repeat((np.interp(grid, s_small, p_small) / (2 * np.pi))[:, None], 2, axis=1)

            points = np.column_stack([np.interp(grid, arc_small, cl_aligned[:, i]) for i in range(3)])
            points = scale_centerline_curvature(points, self.bend_percent, zero_axis='x')
            frames = transport_frames(points)
            normals = np.asarray([frame[0] for frame in frames], float)
            horizontal, _vertical = press_frame(
                normals, press_vector(self.press_axis), np.array([0., 0., 1.]),
            )
            self.generated_stations, self.generated_axes = grid, dims
            self.generated_centerline = points
            self.bend_warning = check_bend_curvature(points, dims)
            self.native_four_face = True
            return self._finish(_build_xoy_mirrored_solid(points, normals, horizontal, dims))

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
