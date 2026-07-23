"""
RFM (Rigid Film Forming) processors.
All four algorithms are ported from the old Streamlit program:
  13_rfm_belling.py  – 扩口芯轴旋转体
  14_rfm_bending.py  – 压弯圆形/椭圆截面管件
  15_rfm_flattening.py – 压扁椭圆截面管件（压扁段+过渡段+圆形段）
  16_rfm_shaping.py   – 成型模具（外壁形腔+实心内壁）
"""
import os
import io
import numpy as np
import trimesh
from config import DATA_DIR
from core.common.cad_io import trimesh_to_step_bytes, rings_to_step_bspline_bytes


def _mesh_or_nurbs_step(
    mesh: "trimesh.Trimesh",
    rings_3d,
    *,
    axial_subsample: int = 8,
    angular_subsample: int = 2,
    is_solid: bool = True,
) -> bytes:
    """Return CAD-loadable STEP bytes for ``mesh``.

    Prefers a true NURBS build from aligned 3D rings — a few KB for a whole
    revolved mold, continuous-curvature surfaces, opens in every CAD app.
    Falls back to an OCP triangular B-rep (one ``TopoDS_Face`` per triangle),
    which is also CAD-loadable but large for big meshes (~500 bytes/face).

    Never returns a malformed POLYLOOP STEP: on total failure it raises
    ``RuntimeError`` so the API surfaces a 500 instead of silently serving a
    file no CAD application can parse.
    """
    if rings_3d:
        try:
            step_bytes = rings_to_step_bspline_bytes(
                rings_3d,
                axial_subsample=int(axial_subsample),
                angular_subsample=int(angular_subsample),
                is_solid=bool(is_solid),
            )
            if step_bytes:
                return step_bytes
        except Exception:
            pass
    step_bytes = trimesh_to_step_bytes(mesh)
    if step_bytes is None:
        raise RuntimeError("STEP 导出失败：OCP 不可用或构建失败")
    return step_bytes


# ─── Shared helpers ───────────────────────────────────────────────────────────

def ellipse_params_from_perimeter(perimeter: float, short_axis: float = None) -> tuple:
    """Return (a, b) ellipse semi-axes from perimeter and short axis length."""
    from scipy.optimize import fsolve

    if short_axis is not None:
        b = short_axis / 2.0
        def eq(a):
            h = ((a - b) / (a + b)) ** 2
            p = np.pi * (a + b) * (1 + 3 * h / (10 + np.sqrt(4 - 3 * h)))
            return p - perimeter
        a0 = b * 1.5
        try:
            a = fsolve(eq, a0, full_output=False)[0]
            a = max(a, b)
        except Exception:
            a = perimeter / (2 * np.pi)
    else:
        a = perimeter / (2 * np.pi)
        b = a
    return a, b


def create_circle_section(radius: float, n: int = 96) -> np.ndarray:
    theta = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([radius * np.cos(theta), radius * np.sin(theta)])


def create_ellipse_section(a: float, b: float, n: int = 96) -> np.ndarray:
    theta = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([a * np.cos(theta), b * np.sin(theta)])


def make_local_frame(direction: np.ndarray):
    """Return orthonormal (u, v) basis for a tube section at `direction`."""
    direction = np.asarray(direction, dtype=float)
    norm = np.linalg.norm(direction)
    if norm < 1e-8:
        direction = np.array([0.0, 0.0, 1.0])
    else:
        direction = direction / norm

    if abs(direction[2]) > 0.9:
        u = np.array([1.0, 0.0, 0.0])
    else:
        u = np.array([0.0, 0.0, 1.0])
    v = np.cross(direction, u)
    vn = np.linalg.norm(v)
    if vn < 1e-8:
        v = np.array([1.0, 0.0, 0.0])
    else:
        v = v / vn
    u = np.cross(v, direction)
    un = np.linalg.norm(u)
    if un > 1e-8:
        u = u / un
    return u, v


def _signed_area(pts: np.ndarray) -> float:
    if pts is None or len(pts) < 3:
        return 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


def _polygon_centroid_xy(pts: np.ndarray) -> tuple:
    """Shoelace centroid; falls back to mean for degenerate area."""
    if pts is None or len(pts) < 3:
        return 0.0, 0.0
    A = _signed_area(pts)
    if abs(A) < 1e-12:
        return float(np.mean(pts[:, 0])), float(np.mean(pts[:, 1]))
    x = pts[:, 0]
    y = pts[:, 1]
    x1 = np.roll(x, -1)
    y1 = np.roll(y, -1)
    cross = x * y1 - x1 * y
    cx = float(np.sum((x + x1) * cross) / (6.0 * A))
    cy = float(np.sum((y + y1) * cross) / (6.0 * A))
    return cx, cy


def _to_ccw(pts: np.ndarray) -> np.ndarray:
    """Reverse the polygon if it is clockwise so signed area is positive."""
    if _signed_area(pts) < 0:
        return pts[::-1]
    return pts


def _polygon_buffer_inward(outer_xy: np.ndarray, t: float) -> np.ndarray:
    """Geometrically correct inward parallel offset of a closed 2D polygon.

    Implements "peel off a layer of skin of thickness ``t``" — every edge
    moves inward by exactly ``t`` along its inward normal, with rounded
    fillets at concave corners. Falls back to a per-vertex normal-average
    offset if Shapely is missing.
    """
    if outer_xy is None or len(outer_xy) < 3:
        return np.zeros((0, 2))
    if t <= 0:
        return np.asarray(outer_xy, dtype=float)

    try:
        from shapely.geometry import Polygon
    except ImportError:
        return _vertex_normal_offset(outer_xy, t)

    poly = Polygon(np.asarray(outer_xy, dtype=float))
    if not poly.is_valid:
        try:
            poly = poly.buffer(0)
        except Exception:
            return _vertex_normal_offset(outer_xy, t)

    if hasattr(poly, 'geoms'):
        candidates = [g for g in poly.geoms if g.geom_type == 'Polygon']
        if not candidates:
            return np.zeros((0, 2))
        poly = max(candidates, key=lambda p: p.area)

    inner = poly.buffer(-float(t), join_style=1, resolution=16, mitre_limit=2.0)
    if inner.is_empty:
        return np.zeros((0, 2))
    if hasattr(inner, 'geoms'):
        polys = [g for g in inner.geoms if g.geom_type == 'Polygon']
        if not polys:
            return np.zeros((0, 2))
        inner = max(polys, key=lambda p: p.area)

    coords = np.asarray(inner.exterior.coords, dtype=float)
    if len(coords) > 1 and np.linalg.norm(coords[0] - coords[-1]) < 1e-9:
        coords = coords[:-1]
    return coords


def _vertex_normal_offset(pts: np.ndarray, t: float) -> np.ndarray:
    """Fallback offset: average the inward normals of adjacent edges per vertex."""
    pts = _to_ccw(np.asarray(pts, dtype=float))
    if len(pts) < 3:
        return np.zeros((0, 2))
    p_prev = np.roll(pts, 1, axis=0)
    p_next = np.roll(pts, -1, axis=0)
    e1 = pts - p_prev
    e2 = p_next - pts
    n1 = np.column_stack([-e1[:, 1], e1[:, 0]])
    n2 = np.column_stack([-e2[:, 1], e2[:, 0]])
    n1 /= np.linalg.norm(n1, axis=1, keepdims=True) + 1e-12
    n2 /= np.linalg.norm(n2, axis=1, keepdims=True) + 1e-12
    nrm = n1 + n2
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
    # CCW polygon → outward normal is to the right of the edge direction;
    # the (-y, x) rotation we used is the outward one, so subtract for inward.
    # Choose sign that moves toward centroid.
    cx, cy = _polygon_centroid_xy(pts)
    to_center = np.array([cx, cy]) - pts
    sign = np.sign(np.einsum('ij,ij->i', nrm, to_center))
    sign[sign == 0] = 1.0
    return pts + nrm * sign[:, None] * t


def _resample_by_polar_angle(
    pts: np.ndarray,
    n_target: int,
    ref_angle: float = 0.0,
) -> np.ndarray:
    """Resample a star-shaped closed polygon at uniform angles from its centroid.

    All sections sampled with the same ``ref_angle`` and ``n_target`` will
    have a stable point correspondence — index ``k`` always points in the
    same angular direction across stacked rings, eliminating loft twist.
    """
    if pts is None or len(pts) < 3:
        return np.zeros((n_target, 2))

    pts = _to_ccw(np.asarray(pts, dtype=float))
    cx, cy = _polygon_centroid_xy(pts)
    rel = pts - np.array([cx, cy])
    radii = np.linalg.norm(rel, axis=1)
    if np.any(radii < 1e-9):
        # Centroid lies on the polygon boundary; nudge inward to avoid div0.
        radii = np.maximum(radii, 1e-6)
    angles = np.arctan2(rel[:, 1], rel[:, 0])

    # Sort by angle in [-π, π], then unwrap to [0, 2π) and re-sort.
    order = np.argsort(angles)
    angles = angles[order]
    radii = radii[order]
    angles = np.where(angles < 0.0, angles + 2.0 * np.pi, angles)
    order2 = np.argsort(angles)
    angles = angles[order2]
    radii = radii[order2]

    # Drop near-duplicate angles to keep np.interp monotonic.
    keep = np.concatenate([[True], np.diff(angles) > 1e-9])
    angles = angles[keep]
    radii = radii[keep]
    if len(angles) < 3:
        return np.zeros((n_target, 2))

    angles_p = np.concatenate([angles, [angles[0] + 2.0 * np.pi]])
    radii_p = np.concatenate([radii, [radii[0]]])

    target = (ref_angle + np.linspace(0.0, 2.0 * np.pi, n_target, endpoint=False)) % (2.0 * np.pi)
    target_sorted_idx = np.argsort(target)
    target_sorted = target[target_sorted_idx]
    new_radii_sorted = np.interp(target_sorted, angles_p, radii_p)
    new_radii = np.empty_like(new_radii_sorted)
    new_radii[target_sorted_idx] = new_radii_sorted

    return np.column_stack([
        cx + new_radii * np.cos(target),
        cy + new_radii * np.sin(target),
    ])


def _smooth_rings_along_axis(
    rings: np.ndarray,
    window: int = 11,
    poly_order: int = 3,
) -> np.ndarray:
    """Savitzky-Golay smooth a (Nz, Nθ, 2) ring stack along the Z direction.

    Smoothing is applied per angular slot independently so the (i, θ) grid
    stays aligned. Falls back to a moving average if SciPy is unavailable.
    """
    if rings.ndim != 3 or rings.shape[0] < 3:
        return rings
    nz = rings.shape[0]
    w = min(int(window), nz)
    if w % 2 == 0:
        w -= 1
    if w < poly_order + 2:
        return rings

    try:
        from scipy.signal import savgol_filter
        out = rings.copy()
        out[:, :, 0] = savgol_filter(out[:, :, 0], w, poly_order, axis=0, mode='nearest')
        out[:, :, 1] = savgol_filter(out[:, :, 1], w, poly_order, axis=0, mode='nearest')
        return out
    except Exception:
        pad = w // 2
        kernel = np.ones(w, dtype=float) / float(w)
        out = rings.copy()
        for axis in range(2):
            padded = np.pad(rings[:, :, axis], ((pad, pad), (0, 0)), mode='edge')
            for k in range(rings.shape[1]):
                out[:, k, axis] = np.convolve(padded[:, k], kernel, mode='valid')
        return out


def _fourier_smooth_ring(
    ring_2d: np.ndarray,
    keep_harmonics: int,
    ref_angle: float = 0.0,
) -> np.ndarray:
    """Low-pass r(θ) of a ring already sampled at uniform polar angles.

    The input is assumed to be a CCW closed polygon whose k-th vertex is at
    angle ``ref_angle + 2πk/n`` from its centroid (i.e. the output of
    ``_resample_by_polar_angle``). We FFT the radii sequence, zero out
    frequencies above ``keep_harmonics`` cycles per revolution, and IFFT.

    This kills the high-frequency "orange-peel" noise that STL triangulation
    injects into per-slice contours, while preserving any plausible tube
    cross-section (round → DC, oval → harmonic 2, racetrack → 2/4/6, etc.).
    """
    if ring_2d is None or ring_2d.ndim != 2:
        return ring_2d
    n = ring_2d.shape[0]
    if n < 4 or keep_harmonics is None:
        return ring_2d
    keep = int(keep_harmonics)
    if keep <= 0 or 2 * keep + 1 >= n:
        return ring_2d

    cx, cy = _polygon_centroid_xy(ring_2d)
    rel = ring_2d - np.array([cx, cy])
    radii = np.linalg.norm(rel, axis=1)
    # rfft returns frequencies 0..n//2, where index 0 is DC and we keep
    # index 1..keep as the surviving harmonics.
    F = np.fft.rfft(radii)
    cutoff = keep + 1
    if cutoff < len(F):
        F[cutoff:] = 0.0
    radii_smooth = np.fft.irfft(F, n=n)
    radii_smooth = np.maximum(radii_smooth, 1e-3)

    target = (ref_angle + np.linspace(0.0, 2.0 * np.pi, n, endpoint=False)) % (2.0 * np.pi)
    return np.column_stack([
        cx + radii_smooth * np.cos(target),
        cy + radii_smooth * np.sin(target),
    ])


def _gaussian_smooth_ring_periodic(
    ring_2d: np.ndarray,
    sigma_pts: float,
) -> np.ndarray:
    """周期性 1D 高斯平滑：沿环的角向（θ 方向）做空间域低通。

    与 ``_fourier_smooth_ring`` 的硬截断相比有两个关键区别：
      1. 空间域核（不是 Fourier 截断），高频按距离衰减而非"咔嚓"切掉，
         所以截面上任何尖角都只会被微圆化为 σ × Δθ × R 量级，而不是
         严重圆角（Fourier 截断到 N 阶时，90° 直角被强行圆成约 R/N）。
      2. σ 用"采样点数"度量，而非物理半径，所以无论环大小，相对平滑
         强度恒定，对椭圆/异形 cross-section 一视同仁。

    数学上：x_smooth[i] = Σ_k G(k; σ) · x[(i+k) mod n]，y 同理。kernel
    在 ±3σ 处截断，权重归一化保证体积守恒（整圈面积变化 < σ²/n²）。
    """
    if ring_2d is None or ring_2d.ndim != 2:
        return ring_2d
    n = ring_2d.shape[0]
    if n < 5 or sigma_pts is None:
        return ring_2d
    sigma = float(sigma_pts)
    if sigma <= 0:
        return ring_2d
    radius = max(1, int(np.ceil(3.0 * sigma)))
    if radius >= n // 2:
        radius = max(1, n // 2 - 1)
    k_axis = np.arange(-radius, radius + 1, dtype=float)
    kernel = np.exp(-0.5 * (k_axis / sigma) ** 2)
    kernel /= kernel.sum()
    pts = np.asarray(ring_2d, dtype=float)
    padded = np.concatenate([pts[-radius:], pts, pts[:radius]], axis=0)
    out = np.empty_like(pts)
    for d in (0, 1):
        out[:, d] = np.convolve(padded[:, d], kernel, mode='valid')
    return out


def _smooth_centerline_arc(points: np.ndarray, sigma_pts: float = 3.0) -> np.ndarray:
    """周期性高斯平滑的非周期变种，用于平滑中心线 polyline。

    弯管 PP 分析得到的中心线本身可能有亚毫米级抖动，这些抖动会被切片
    位置原样继承到内模上，最终表现为沿管轴方向的"小弯曲"。在切片之
    前先把它压平，可以让 v 方向（轴向）控制环位置更平滑，同时整体走
    势（半径几十到几百毫米的弯）几乎不动。

    端点保留（不做周期 wrap），σ 度量为"点数"。
    """
    if points is None or len(points) < 5 or sigma_pts is None:
        return points
    sigma = float(sigma_pts)
    if sigma <= 0:
        return points
    pts = np.asarray(points, dtype=float)
    n = pts.shape[0]
    radius = max(1, int(np.ceil(3.0 * sigma)))
    if radius >= n // 2:
        radius = max(1, n // 2 - 1)
    k_axis = np.arange(-radius, radius + 1, dtype=float)
    kernel = np.exp(-0.5 * (k_axis / sigma) ** 2)
    kernel /= kernel.sum()
    # 端点用反射 padding，避免端点向中心收缩
    left = pts[1:radius + 1][::-1]
    right = pts[-radius - 1:-1][::-1]
    padded = np.concatenate([left, pts, right], axis=0)
    out = np.empty_like(pts)
    for d in range(pts.shape[1]):
        out[:, d] = np.convolve(padded[:, d], kernel, mode='valid')
    return out


def _apply_taubin_smoothing(
    mesh: "trimesh.Trimesh",
    iterations: int,
    lamb: float = 0.5,
    nu: float = -0.53,
) -> "trimesh.Trimesh":
    """Apply Taubin λ/μ smoothing in place. No-op when iterations <= 0.

    Taubin smoothing alternates a positive-step Laplacian with a slightly
    larger negative-step Laplacian, so the mesh does NOT shrink the way
    plain Laplacian smoothing does. Default parameters are the values
    recommended in the original 1995 paper.
    """
    if iterations is None or int(iterations) <= 0:
        return mesh
    try:
        import trimesh.smoothing as _smoothing
        _smoothing.filter_taubin(
            mesh,
            lamb=float(lamb),
            nu=float(nu),
            iterations=int(iterations),
        )
    except Exception:
        # Smoothing is best-effort — never break the mold generation flow.
        pass
    return mesh


def _resample_centerline_arc(points: np.ndarray, step_mm: float = 1.0) -> np.ndarray:
    """Resample a 3D polyline at uniform arc-length intervals.

    Returns at least the two endpoints. The output starts at the first point
    of ``points`` and ends within one ``step_mm`` of the last point.
    """
    if points is None or len(points) < 2:
        return np.asarray(points if points is not None else [], dtype=float).reshape(-1, 3)
    arr = np.asarray(points, dtype=float)
    diffs = np.diff(arr, axis=0)
    seg = np.linalg.norm(diffs, axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total <= 0:
        return arr[:1].copy()
    step = max(0.1, float(step_mm))
    targets = np.arange(0.0, total + 1e-9, step)
    if targets[-1] < total - 1e-6:
        targets = np.concatenate([targets, [total]])
    out = np.column_stack([
        np.interp(targets, cum, arr[:, 0]),
        np.interp(targets, cum, arr[:, 1]),
        np.interp(targets, cum, arr[:, 2]),
    ])
    return out


def _centerline_tangents(points: np.ndarray) -> np.ndarray:
    """Per-point unit tangents using central differences."""
    n = len(points)
    if n < 2:
        return np.zeros_like(points)
    tans = np.zeros_like(points, dtype=float)
    for i in range(n):
        if i == 0:
            d = points[1] - points[0]
        elif i == n - 1:
            d = points[-1] - points[-2]
        else:
            d = points[i + 1] - points[i - 1]
        norm = float(np.linalg.norm(d))
        tans[i] = d / norm if norm > 1e-12 else np.array([0.0, 0.0, 1.0])
    return tans


def _parallel_transport_frames(tangents: np.ndarray) -> tuple:
    """Build a rotation-minimizing (u, v) frame field along ``tangents``.

    Each frame is orthonormal with v = tangent × u. The first u is chosen
    perpendicular to the first tangent and as close as possible to world X
    (or Y if X is too parallel). Subsequent frames are obtained by Rodrigues
    rotation that maps t[i-1] to t[i], applied to u[i-1]. This avoids the
    abrupt frame flips that ``make_local_frame`` produces when the tangent
    crosses certain directions, and removes loft twist on curved tubes.
    """
    n = len(tangents)
    us = np.zeros((n, 3))
    vs = np.zeros((n, 3))
    if n == 0:
        return us, vs

    t0 = tangents[0] / max(np.linalg.norm(tangents[0]), 1e-12)
    ref = np.array([1.0, 0.0, 0.0])
    if abs(np.dot(ref, t0)) > 0.9:
        ref = np.array([0.0, 1.0, 0.0])
    u0 = ref - np.dot(ref, t0) * t0
    u0 /= max(np.linalg.norm(u0), 1e-12)
    v0 = np.cross(t0, u0)
    v0 /= max(np.linalg.norm(v0), 1e-12)
    us[0] = u0
    vs[0] = v0

    for i in range(1, n):
        t_prev = tangents[i - 1] / max(np.linalg.norm(tangents[i - 1]), 1e-12)
        t_curr = tangents[i] / max(np.linalg.norm(tangents[i]), 1e-12)
        cross_t = np.cross(t_prev, t_curr)
        sin_t = float(np.linalg.norm(cross_t))
        cos_t = float(np.dot(t_prev, t_curr))
        if sin_t < 1e-9:
            # No rotation needed (or 180° flip — extremely rare in practice).
            u_new = us[i - 1]
        else:
            axis = cross_t / sin_t
            K = np.array([
                [0.0, -axis[2], axis[1]],
                [axis[2], 0.0, -axis[0]],
                [-axis[1], axis[0], 0.0],
            ])
            R = np.eye(3) + sin_t * K + (1.0 - cos_t) * (K @ K)
            u_new = R @ us[i - 1]
        # Re-orthogonalize against numerical drift along tangent.
        u_new = u_new - np.dot(u_new, t_curr) * t_curr
        u_new /= max(np.linalg.norm(u_new), 1e-12)
        us[i] = u_new
        v_new = np.cross(t_curr, u_new)
        v_new /= max(np.linalg.norm(v_new), 1e-12)
        vs[i] = v_new

    return us, vs


def _largest_loop_in_local_frame(
    section,
    point: np.ndarray,
    u: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Return the largest closed 2D polyline of a perpendicular slice in local (u, v).

    ``section`` is a ``trimesh.Path3D`` produced by ``mesh.section`` with the
    local tangent as plane normal. The output is centered at the local
    origin (i.e. at the centerline point), in the (u, v) basis, with each
    row being a 2D coordinate ``(x_local, y_local)``.
    """
    if section is None:
        return np.zeros((0, 2))
    polylines = []
    try:
        for poly3d in section.discrete:
            arr3 = np.asarray(poly3d, dtype=float)
            if arr3.ndim != 2 or arr3.shape[0] < 3:
                continue
            rel = arr3 - point
            poly2d = np.column_stack([rel @ u, rel @ v])
            if np.linalg.norm(poly2d[0] - poly2d[-1]) < 1e-6:
                poly2d = poly2d[:-1]
            if len(poly2d) >= 3:
                polylines.append(poly2d)
    except Exception:
        polylines = []
    if not polylines:
        return np.zeros((0, 2))
    return max(polylines, key=lambda p: abs(_signed_area(p)))


def loft_sections(
    centerline: np.ndarray,
    sections: list,
    closed: bool = True,
    axial_subdiv: int = 1,
) -> trimesh.Trimesh:
    """
    Create a mesh by lofting `sections` (list of (n,3) point arrays) along `centerline`.
    Assumes each section is already positioned in 3D.

    ``axial_subdiv`` inserts evenly-spaced intermediate rings between each
    consecutive pair of sections (2 = one midpoint ring per gap). This
    reduces visible axial faceting without changing the cross-section shape.
    """
    subdiv = max(1, int(axial_subdiv))
    if subdiv > 1 and len(sections) >= 2:
        expanded = [sections[0]]
        for i in range(len(sections) - 1):
            a_sec = np.asarray(sections[i], dtype=float)
            b_sec = np.asarray(sections[i + 1], dtype=float)
            for j in range(1, subdiv):
                t = j / float(subdiv)
                expanded.append(a_sec * (1.0 - t) + b_sec * t)
            expanded.append(b_sec)
        sections = expanded

    n_sections = len(sections)
    n_pts = len(sections[0])
    vertices, faces = [], []

    # Build vertex rings
    for i, sec in enumerate(sections):
        for p in sec:
            vertices.append(p)

    # Side faces
    for i in range(n_sections - 1):
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            a = i * n_pts + j
            b = i * n_pts + j1
            c = (i + 1) * n_pts + j
            d = (i + 1) * n_pts + j1
            faces.append([a, c, b])
            faces.append([b, c, d])

    # Bottom cap
    if closed:
        center = sections[0].mean(axis=0)
        ci = len(vertices)
        vertices.append(center)
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            faces.append([ci, j, j1])

    # Top cap
    if closed:
        center = sections[-1].mean(axis=0)
        ci = len(vertices)
        vertices.append(center)
        base = (n_sections - 1) * n_pts
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            faces.append([ci, base + j1, base + j])

    mesh = trimesh.Trimesh(vertices=np.array(vertices), faces=np.array(faces))
    mesh.remove_duplicate_faces()
    mesh.remove_degenerate_faces()
    mesh.fix_normals()
    return mesh


# ─── Belling ─────────────────────────────────────────────────────────────────

class BellingProcessor:
    """扩口 – generates a mandrel (芯轴) model as a surface of revolution.

    Algorithm (from 13_rfm_belling.py):
      1. Take perimeter data from PP session, slice to [0, belling_length].
      2. r(z) = perimeter(z) / (2π), resample at resample_step.
      3. Rotate r(z) around Z axis (96 segments).
      4. Cap both ends → closed STL.
    """

    def __init__(self):
        self.centerline = None          # (N,3)
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.belling_length = 200.0     # mm
        self.wall_thickness = 2.0      # mm
        self.length_allowance = 0.0    # mm
        self.resample_step_mm = 1.0    # axial sample spacing along revolve axis
        # Circumferential resolution — aligned with TPMoldProcessor (96) so the
        # same class of revolved solid has consistent face counts, file sizes
        # and build times across modules. 128 made RFM ~33% heavier than TP
        # for no visible quality gain.
        self.revolve_segments = 96
        self.mesh = None
        self.cavity_mesh = None
        # 3D rings stashed by _build_revolved_mesh so the NURBS STEP exporter
        # can build a true parametric B-rep (a few KB) instead of triangulating
        # up to ~160k faces into an 80MB+ STEP. Each entry is an
        # (n_angular, 3) array ordered along Z, aligned by polar angle.
        self._last_rings_3d = None
        self._mandrel_rings_3d = None
        self._cavity_rings_3d = None
        # NURBS STEP subsample factors (see ShapingProcessor).
        self.step_axial_subsample = 8
        self.step_angular_subsample = 2

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def _build_revolved_mesh(self, radius_offset: float = 0.0, full_length: bool = False) -> trimesh.Trimesh:
        """Build a circular-section revolved mesh from centerline length/perimeter data."""
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        # Sort by length
        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]

        # De-duplicate: keep last entry per z
        _, uidx = np.unique(z_arr, return_index=True)
        z_arr = z_arr[np.sort(uidx)]
        p_arr = p_arr[np.sort(uidx)]

        if full_length:
            # 扩口腔体使用完整“中心线长度-外径周长”数据，不按扩口段长度裁剪。
            z0 = float(z_arr[0]) if len(z_arr) else 0.0
            z_s = z_arr - z0
            p_s = p_arr
            target = float(z_s[-1]) if len(z_s) else 0.0
            if len(z_s) < 2 or target <= 1e-9:
                r0 = p_s[0] / (2 * np.pi) if len(p_s) > 0 else 10.0
                target = max(float(self.belling_length), 1.0)
                z_s = np.array([0.0, target])
                p_s = np.array([r0 * 2 * np.pi, r0 * 2 * np.pi])
        else:
            # 扩口芯轴仍只生成扩口段。
            target = self.belling_length
            mask = (z_arr >= 0) & (z_arr <= target)
            z_s = z_arr[mask]
            p_s = p_arr[mask]
            if len(z_s) < 2:
                # Fallback: constant radius tube
                r0 = p_s[0] / (2 * np.pi) if len(p_s) > 0 else 10.0
                z_s = np.array([0.0, target])
                p_s = np.array([r0 * 2 * np.pi, r0 * 2 * np.pi])

            # Ensure endpoints
            if z_s[0] > 0:
                z_s = np.concatenate([[0.0], z_s])
                p_s = np.concatenate([[p_s[0]], p_s])
            if z_s[-1] < target:
                z_s = np.concatenate([z_s, [target]])
                p_s = np.concatenate([p_s, [p_s[-1]]])

        # Resample
        resample_step = max(0.2, float(self.resample_step_mm))
        z_grid = np.arange(0.0, target + 1e-9, resample_step)
        if len(z_grid) < 2:
            z_grid = np.array([0.0, target])
        p_grid = np.interp(z_grid, z_s, p_s, left=p_s[0], right=p_s[-1])
        r_grid = np.maximum(p_grid / (2 * np.pi) + radius_offset, 0.05)

        # Build surface of revolution
        segments = max(32, int(self.revolve_segments))
        theta = np.linspace(0, 2 * np.pi, segments, endpoint=False)
        cos_t, sin_t = np.cos(theta), np.sin(theta)

        vertices, faces = [], []
        ring_starts = []
        rings_3d = []
        for zi, ri in zip(z_grid, r_grid):
            ring_starts.append(len(vertices))
            ring_pts = []
            for ct, st in zip(cos_t, sin_t):
                p = [ct * ri, st * ri, zi]
                vertices.append(p)
                ring_pts.append(p)
            rings_3d.append(np.array(ring_pts, dtype=float))
        self._last_rings_3d = rings_3d

        for k in range(len(ring_starts) - 1):
            a0 = ring_starts[k]
            b0 = ring_starts[k + 1]
            for i in range(segments):
                j = (i + 1) % segments
                faces.append([a0 + i, b0 + i, a0 + j])
                faces.append([a0 + j, b0 + i, b0 + j])

        # Bottom cap (z=0)
        bc = len(vertices)
        vertices.append([0.0, 0.0, 0.0])
        for i in range(segments):
            j = (i + 1) % segments
            faces.append([bc, ring_starts[0] + j, ring_starts[0] + i])

        # Top cap (z=target)
        tc = len(vertices)
        vertices.append([0.0, 0.0, float(target)])
        for i in range(segments):
            j = (i + 1) % segments
            faces.append([tc, ring_starts[-1] + i, ring_starts[-1] + j])

        mesh = trimesh.Trimesh(vertices=np.array(vertices), faces=np.array(faces), process=False)
        mesh.merge_vertices()
        mesh.remove_duplicate_faces()
        mesh.remove_degenerate_faces()
        mesh.remove_unreferenced_vertices()
        mesh.fix_normals()
        return mesh

    def generate_model(self) -> trimesh.Trimesh:
        # 扩口芯轴按外径形状向内缩壁厚生成；扩口腔体保留原始外径轮廓。
        self.mesh = self._build_revolved_mesh(radius_offset=-float(self.wall_thickness or 0.0))
        self._mandrel_rings_3d = self._last_rings_3d
        return self.mesh

    def generate_cavity_model(self) -> trimesh.Trimesh:
        """Generate 扩口腔体 from centerline length + outer perimeter data."""
        self.cavity_mesh = self._build_revolved_mesh(radius_offset=0.0, full_length=True)
        self._cavity_rings_3d = self._last_rings_3d
        return self.cavity_mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_belling', 'belling_mandrel.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        """Return the mandrel as CAD-loadable STEP bytes.

        Builds a true NURBS solid from the revolve rings (a few KB) when OCP
        is available; falls back to an OCP triangular B-rep otherwise. The
        old POLYLOOP exporter produced files no CAD app could open.
        """
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return _mesh_or_nurbs_step(
            self.mesh, self._mandrel_rings_3d,
            axial_subsample=self.step_axial_subsample,
            angular_subsample=self.step_angular_subsample,
            is_solid=True,
        )

    def get_cavity_step_bytes(self) -> bytes:
        """Return the cavity model as CAD-loadable STEP bytes."""
        if self.cavity_mesh is None:
            raise ValueError("No cavity mesh generated")
        return _mesh_or_nurbs_step(
            self.cavity_mesh, self._cavity_rings_3d,
            axial_subsample=self.step_axial_subsample,
            angular_subsample=self.step_angular_subsample,
            is_solid=True,
        )


# ─── Bending ─────────────────────────────────────────────────────────────────

class BendingProcessor:
    """压弯 – generates a tube model with circular or elliptical sections.

    Algorithm (from 14_rfm_bending.py):
      1. Use centerline + perimeter data from PP session.
      2. If flattening_already_executed → ellipse sections (aspect=0.6).
         Else → circle sections.
      3. Build mesh by lofting sections along centerline (num_sections=152).
    """

    def __init__(self):
        self.centerline = None          # (N,3)
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.flattening_executed = False
        self.num_sections = 152
        self.section_points = 96       # circumferential samples per cross-section
        self.loft_axial_subdiv = 2     # midpoint rings between sections
        self.mesh = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def generate_model(self) -> trimesh.Trimesh:
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]
        _, uidx = np.unique(z_arr, return_index=True)
        z_arr = z_arr[np.sort(uidx)]
        p_arr = p_arr[np.sort(uidx)]

        cl = self.centerline
        if cl is None or len(cl) < 2:
            # Fallback straight tube
            length = z_arr[-1] if len(z_arr) > 0 else 100.0
            cl = np.column_stack([np.zeros(int(self.num_sections)),
                                   np.zeros(int(self.num_sections)),
                                   np.linspace(0, length, int(self.num_sections))])

        # Interpolate centerline to num_sections
        from scipy.interpolate import interp1d
        cumlen = [0.0]
        for i in range(1, len(cl)):
            cumlen.append(cumlen[-1] + np.linalg.norm(cl[i] - cl[i - 1]))
        cumlen = np.array(cumlen)
        if cumlen[-1] < 1.0:
            cumlen[-1] = z_arr[-1] if len(z_arr) > 0 else 100.0

        z_interp = np.linspace(cumlen[0], cumlen[-1], int(self.num_sections))
        cx = interp1d(cumlen, cl[:, 0], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        cy = interp1d(cumlen, cl[:, 1], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        cz = interp1d(cumlen, cl[:, 2], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        centerline_sampled = np.column_stack([cx, cy, cz])

        # Interpolate perimeters
        p_interp = interp1d(z_arr, p_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
        p_sampled = p_interp(z_interp)

        # Build 3D sections
        sections = []
        n_pts = max(16, int(self.section_points))
        for i in range(int(self.num_sections)):
            center = centerline_sampled[i]
            perimeter = p_sampled[i]
            if perimeter <= 0 or np.isnan(perimeter):
                perimeter = 10.0

            if self.flattening_executed:
                a, b = ellipse_params_from_perimeter(perimeter, short_axis=None)
                a, b = a * 1.0, b * 0.6   # apply flattening aspect ratio
                section_2d = create_ellipse_section(a, b, n_pts)
            else:
                r = perimeter / (2 * np.pi)
                section_2d = create_circle_section(r, n_pts)

            # Local frame
            if i < int(self.num_sections) - 1:
                direction = centerline_sampled[i + 1] - center
            else:
                direction = center - centerline_sampled[i - 1]
            u, v = make_local_frame(direction)

            section_3d = np.array([center + section_2d[k, 0] * u + section_2d[k, 1] * v
                                    for k in range(n_pts)])
            sections.append(section_3d)

        self.mesh = loft_sections(
            centerline_sampled,
            sections,
            axial_subdiv=int(self.loft_axial_subdiv),
        )
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_bending', 'bending_tube.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return _mesh_or_nurbs_step(self.mesh, None, is_solid=True)


# ─── Flattening ───────────────────────────────────────────────────────────────

class FlatteningProcessor:
    """压扁 – generates an ellipse-section tube (压扁段 + 过渡段 + 圆形段).

    Algorithm (from 15_rfm_flattening.py `generate_complete_flattening_tube_model`):
      1. Flattened segment (z ≤ flattening_length): ellipse with short_axis = min(x_len, y_len) - allowance
      2. Transition segment (flattening_length < z ≤ flattening_length + transition_length):
         smoothly interpolate ellipse → circle
      3. Circular segment (z > flattening_length + transition_length): circle
      4. Each ellipse is sized from perimeter + short_axis using the exact old formula.
    """

    def __init__(self):
        self.centerline = None
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm), x_length, y_length }, ...]
        self.flattening_length = 200.0   # mm
        self.flattening_allowance = 0.0  # mm
        self.transition_length = 150.0    # mm
        self.num_sections = 200
        self.section_points = 96
        self.loft_axial_subdiv = 2
        self.total_length = None        # mm; None ⇒ fall back to z_arr[-1]
        self.mesh = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def _get_xy_lengths(self, z: float, z_arr, x_arr, y_arr):
        """Interpolate x/y lengths at position z."""
        if len(z_arr) < 2:
            return 20.0, 20.0
        x = float(np.interp(z, z_arr, x_arr, left=x_arr[0], right=x_arr[-1]))
        y = float(np.interp(z, z_arr, y_arr, left=y_arr[0], right=y_arr[-1]))
        return x, y

    def generate_model(self) -> trimesh.Trimesh:
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        # Try to get x_length / y_length
        has_xy = all('x_length' in row for row in self.perimeter_data) and \
                  all('y_length' in row for row in self.perimeter_data)
        if has_xy:
            df_x = [row['x_length'] for row in self.perimeter_data]
            df_y = [row['y_length'] for row in self.perimeter_data]
            x_arr = np.array(df_x, dtype=float)
            y_arr = np.array(df_y, dtype=float)
        else:
            x_arr = y_arr = np.zeros_like(z_arr) + 20.0

        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]
        if has_xy:
            x_arr = x_arr[sort_idx]
            y_arr = y_arr[sort_idx]

        # Straight Z-axis centerline
        fl = max(float(self.flattening_length), 0.0)
        tl = max(float(self.transition_length), 0.0)
        fa = self.flattening_allowance

        # Extend centerline to accommodate flattening + transition length.
        # Lengths are clamped & safe against negative / NaN / extreme values.
        base_len = fl + tl if tl > 0 else fl
        data_len = float(z_arr[-1]) if len(z_arr) > 0 else base_len
        if not np.isfinite(data_len) or data_len < 0:
            data_len = base_len

        user_len = 0.0
        if self.total_length is not None:
            try:
                user_len = float(self.total_length)
            except (TypeError, ValueError):
                user_len = 0.0
            if not np.isfinite(user_len) or user_len < 0 or user_len > 1e6:
                # Out-of-range or non-numeric → ignore the user's value,
                # behave as if it were not supplied.
                user_len = 0.0
            elif user_len < base_len:
                # Clamp up to (fl + tl) so the flattened/transition segments
                # always fit; without this, geometry collapses silently.
                user_len = base_len

        total_len = max(base_len, data_len, user_len)
        n_total = max(int(self.num_sections), int(np.ceil(total_len / 5.0)) + 1)
        z_positions = np.linspace(0, total_len, n_total)
        centerline_sampled = np.column_stack([np.zeros(n_total),
                                               np.zeros(n_total),
                                               z_positions])

        # Interpolate perimeter & xy
        from scipy.interpolate import interp1d
        p_interp = interp1d(z_arr, p_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
        p_sampled = p_interp(z_positions)
        if has_xy:
            x_interp = interp1d(z_arr, x_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
            y_interp = interp1d(z_arr, y_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
            x_sampled = x_interp(z_positions)
            y_sampled = y_interp(z_positions)
        else:
            x_sampled = y_sampled = np.zeros(n_total) + 20.0

        def flattened_axes(perimeter: float, x_len: float, y_len: float) -> tuple[float, float]:
            """Axes of the flattened ellipse at one station."""
            if has_xy:
                # x_length/y_length are full section extents; ellipse_params_from_perimeter
                # expects the full short-axis length and halves it internally.
                short_axis = max(min(float(x_len), float(y_len)) - fa, 0.1)
                return ellipse_params_from_perimeter(perimeter, short_axis)
            a, b = ellipse_params_from_perimeter(perimeter, None)
            return a, b * 0.6

        def smoothstep(t: float) -> float:
            t = min(max(float(t), 0.0), 1.0)
            return t * t * (3.0 - 2.0 * t)

        sections = []
        n_pts = max(16, int(self.section_points))

        for i in range(n_total):
            z_pos = z_positions[i]
            perimeter = p_sampled[i]
            if perimeter <= 0 or np.isnan(perimeter):
                perimeter = 10.0

            if z_pos <= fl or tl <= 1e-9:
                # Flattened segment
                if tl <= 1e-9 and z_pos > fl:
                    a = b = perimeter / (2 * np.pi)
                else:
                    a, b = flattened_axes(perimeter, x_sampled[i], y_sampled[i])
            elif z_pos < fl + tl:
                # Transition segment
                t = smoothstep((z_pos - fl) / tl)
                a_flat, b_flat = flattened_axes(perimeter, x_sampled[i], y_sampled[i])
                circ_r = perimeter / (2 * np.pi)
                a = a_flat + (circ_r - a_flat) * t
                b = b_flat + (circ_r - b_flat) * t
            else:
                # Circular segment
                a = b = perimeter / (2 * np.pi)

            section_2d = create_ellipse_section(a, b, n_pts)
            center = centerline_sampled[i]
            direction = np.array([0.0, 0.0, 1.0])
            u, v = make_local_frame(direction)
            section_3d = np.array([center + section_2d[k, 0] * u + section_2d[k, 1] * v
                                    for k in range(n_pts)])
            sections.append(section_3d)

        self.mesh = loft_sections(
            centerline_sampled,
            sections,
            axial_subdiv=int(self.loft_axial_subdiv),
        )
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_flattening', 'flattening_tube.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return _mesh_or_nurbs_step(self.mesh, None, is_solid=True)


# ─── Shaping ─────────────────────────────────────────────────────────────────

class ShapingProcessor:
    """成型 – generates two mold models:
      1. Outer cavity mold  – the original tube shape
      2. Solid inner-diameter mold – outer cavity contours offset inward by wall thickness
    """

    def __init__(self):
        self.mesh = None          # original mesh (outer cavity)
        self.inner_mesh = None    # solid inner mold
        self.sections = []        # ordered outer section contours, (N, 2)
        self.section_positions = []
        self.centerline = None
        self.perimeter_data = []
        # Inner mold configuration — tuned for smooth + accurate "peel a layer
        # of skin" semantics. Override before calling generate_inner_mold to
        # change the section density, point count, or smoothing window.
        self.inner_section_delta_mm = 1.0   # slice spacing along Z for inner mold
        self.inner_section_points = 256     # angular samples per ring
        self.inner_smooth_window_mm = 21    # SG window along Z (must be odd)
        self.inner_smooth_polyorder = 3
        self.inner_min_radius = 0.05        # safety floor for offset radii
        # Pre-slice Taubin on the SOURCE mesh — removes high-frequency STL
        # triangulation noise (the orange-peel cause) at the source, BEFORE
        # any cross-section is extracted. Taubin is non-shrinking and only
        # affects high-curvature variations, so designed cross-section
        # features (lobes, custom profiles) are preserved. 0 disables.
        self.inner_source_taubin_iterations = 8
        # Per-ring angular Fourier low-pass. DEFAULT OFF (0) for designed
        # cross-sections so intentional non-circular features are NOT
        # attenuated. Set to 12–60 only when the cross-section is known to
        # be smooth (round/oval/racetrack) and aggressive smoothing is
        # acceptable. The pre-slice Taubin handles noise removal without
        # touching designed features.
        self.inner_angular_keep_harmonics = 0
        # 角向（绕一圈方向）周期性高斯平滑，单位"采样点数"。
        # 这是替代 Fourier 截断的"软低通"：保留低频形状（椭圆/异形/
        # lobe）和尖角，只压制 STL 噪声、polar 重采样毛刺、buffer
        # 副产物等高频小波浪。
        # σ=3.0 默认：k=30 高频噪声衰减 98.6%，k=4 lobe 仅衰减 7%，
        # k=2 椭圆度衰减 < 2%；尖角圆化 ≈ 0.1mm（一根 R=30mm 的截
        # 面），肉眼无感。需要保更尖的设计特征请下调到 2.0；觉得还
        # 不够滑可上调到 4.0（约 99.9% 噪声压制 / 13% k=4 衰减）。
        self.inner_ring_angular_sigma_pts = 3.0
        # 中心线周期性高斯平滑，单位"采样点数"（重采样后是 1mm/pt）。
        # PP 分析的中心线本身有亚毫米抖动，会被切片位置直接继承到
        # 内模上，表现为沿管轴的小弯曲。σ=3 → 半高全宽 ~7mm，远小
        # 于任何弯管的弯曲半径，所以整体走势完全保留。
        self.inner_centerline_smooth_sigma_pts = 3.0
        # Final-pass Taubin mesh smoother iterations (0 disables). Standard
        # non-shrinking smoother; removes residual loft facets without
        # changing the volume or principal cross-section dimensions.
        self.inner_taubin_iterations = 12
        self.inner_taubin_lamb = 0.5
        self.inner_taubin_nu = -0.53
        # 3D rings stashed during generate_inner_mold so the NURBS STEP
        # exporter can build true parametric B-spline surfaces (no facets,
        # no orange peel) instead of a triangulated POLYLOOP STEP. Each
        # entry is an (n_angular, 3) numpy array; rings are ordered along
        # the centerline arc-length and aligned at index k by polar angle.
        self.inner_rings_3d = None
        # Subsample factor for NURBS STEP output. 1.0 keeps every ring,
        # higher values keep every Nth ring (faster STEP build, smaller
        # file). The B-spline loft remains continuous regardless of this
        # ratio because ThruSections interpolates between control rings.
        # 默认按 8 倍降密：上一版用 4×2 一根 ~500 mm 管子产生了 260 万
        # STEP 实体，OCP 单纯 ThruSections 就跑了 4 分钟。8×3 仍有 ~25
        # 个控制环 × 64 角点，足够 NURBS 曲面看着光滑。
        self.inner_step_axial_subsample = 8
        # Likewise for angular points along each ring.
        self.inner_step_angular_subsample = 3
        # When True (default), slice perpendicular to the local centerline
        # tangent instead of along the world Z axis — required for accurate
        # geometry on curved tubes. Falls back to Z-slicing automatically
        # when no centerline is available.
        self.inner_use_centerline = True
        # Re-sample the input centerline to this arc-length step before
        # slicing. PP analysis already produces a 1 mm grid, so usually a
        # no-op, but kept here so it can be tuned for very long tubes.
        self.inner_centerline_step_mm = 1.0
        # Legacy knob — still honoured but defaults to "no down-sampling".
        # Set to a positive int to cap the number of rings used in lofting.
        self.inner_max_sections = 0
        # 4×4 transform that takes WORLD points into the frame `self.mesh`
        # currently lives in. Set by ``set_stl_path``; kept None when the
        # mesh is loaded raw via ``set_mesh``.
        self._mesh_world_to_local = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def set_mesh(self, mesh: trimesh.Trimesh):
        self.mesh = mesh.copy()
        # Mesh is consumed verbatim — same frame as the world centerline.
        self._mesh_world_to_local = None

    def set_stl_path(self, stl_path: str, algorithm: str = "A"):
        """Load mesh from an STL file on disk.
        
        Args:
            stl_path: Path to the STL file.
            algorithm: 'A' (PCA-rotate to Z) or 'B' (no rotation).
        """
        import trimesh
        if not os.path.exists(stl_path):
            raise FileNotFoundError(f"STL file not found: {stl_path}")

        # Use load_mesh with explicit file_type to avoid cascadio dependency in newer trimesh
        mesh = trimesh.load_mesh(stl_path, file_type='stl', process=True)
        if algorithm.upper() == "A":
            # Align to Z axis like the analysis engine does
            from scipy.linalg import eigh
            centered = mesh.vertices - mesh.vertices.mean(axis=0)
            _, eigvecs = eigh(centered.T @ centered)
            long_axis = eigvecs[:, -1]
            long_axis = long_axis / np.linalg.norm(long_axis)
            rot44 = trimesh.geometry.align_vectors(long_axis, np.array([0.0, 0.0, 1.0]))
            rotated = trimesh.transformations.transform_points(mesh.vertices, rot44)
            self.mesh = trimesh.Trimesh(vertices=rotated, faces=mesh.faces, process=True)
            # Remember the world→local transform so we can bring the
            # world-frame centerline into the mesh frame for slicing.
            self._mesh_world_to_local = np.asarray(rot44, dtype=float)
        else:
            self.mesh = mesh
            self._mesh_world_to_local = None
        self.extract_sections(delta=5.0)

    @staticmethod
    def _polygon_area(pts: np.ndarray) -> float:
        if pts is None or len(pts) < 3:
            return 0.0
        x = pts[:, 0]
        y = pts[:, 1]
        return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))

    @staticmethod
    def _ordered_fallback(pts: np.ndarray) -> np.ndarray:
        if pts is None or len(pts) < 3:
            return np.zeros((0, 2))
        pts = np.asarray(pts, dtype=float)[:, :2]
        center = pts.mean(axis=0)
        angles = np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0])
        return pts[np.argsort(angles)]

    def _outer_contour_from_section(self, section) -> np.ndarray:
        """Return the largest closed 2D loop from a trimesh section."""
        if section is None:
            return np.zeros((0, 2))
        planar = section.to_planar()
        path2d = planar[0] if isinstance(planar, tuple) else planar

        discrete = getattr(path2d, 'discrete', [])
        if callable(discrete):
            discrete = discrete()

        loops = []
        for loop in discrete or []:
            arr = np.asarray(loop, dtype=float)
            if arr.ndim != 2 or arr.shape[0] < 3:
                continue
            arr = arr[:, :2]
            if np.linalg.norm(arr[0] - arr[-1]) < 1e-6:
                arr = arr[:-1]
            if len(arr) >= 3:
                loops.append(arr)

        if not loops and getattr(path2d, 'vertices', None) is not None:
            fallback = self._ordered_fallback(np.asarray(path2d.vertices, dtype=float))
            if len(fallback) >= 3:
                loops.append(fallback)

        if not loops:
            return np.zeros((0, 2))

        # The outer wall is the loop with the largest enclosed area.
        return max(loops, key=lambda pts: abs(self._polygon_area(pts)))

    def extract_sections(self, delta: float = 5.0, mesh: "trimesh.Trimesh" = None):
        """Extract ordered outer contours at ``delta`` mm intervals.

        ``mesh`` defaults to ``self.mesh`` but can be overridden — typically
        with a Taubin-smoothed copy when generating the inner mold.
        """
        target_mesh = mesh if mesh is not None else self.mesh
        if target_mesh is None:
            raise ValueError("No mesh loaded for section extraction")
        bounds = target_mesh.bounds
        if bounds is None:
            raise ValueError("Mesh has no bounds — possible degenerate mesh")
        z_min, z_max = bounds[0][2], bounds[1][2]
        z_positions = np.arange(z_min + delta / 2, z_max, delta)
        self.sections = []
        self.section_positions = []
        for z in z_positions:
            try:
                sec = target_mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
                contour = self._outer_contour_from_section(sec)
            except Exception:
                contour = np.zeros((0, 2))
            self.sections.append(contour)
            self.section_positions.append(float(z))
        return self.sections

    def generate_model(self) -> trimesh.Trimesh:
        """Generate outer cavity mold = original mesh."""
        if self.mesh is None:
            raise ValueError("No mesh loaded")
        return self.mesh

    def _smoothed_outer_mesh_for_slicing(self) -> "trimesh.Trimesh":
        """Return a Taubin-smoothed copy of ``self.mesh`` for cross-section
        extraction. Removes high-frequency STL triangulation noise at the
        SOURCE before any slice is taken — this is what gets rid of the
        "orange peel" that even careful 2D processing cannot remove later.

        Taubin is non-shrinking and only attenuates high-curvature
        variations, so designed cross-section features (lobes, custom
        profiles) are preserved virtually unchanged. Falls back to the
        original mesh when iterations <= 0 or smoothing fails.
        """
        if int(self.inner_source_taubin_iterations) <= 0 or self.mesh is None:
            return self.mesh
        try:
            smooth = self.mesh.copy()
            _apply_taubin_smoothing(
                smooth,
                iterations=int(self.inner_source_taubin_iterations),
                lamb=float(self.inner_taubin_lamb),
                nu=float(self.inner_taubin_nu),
            )
            return smooth
        except Exception:
            return self.mesh

    def _centerline_in_mesh_frame(self) -> np.ndarray:
        """Return ``self.centerline`` transformed into the mesh's local frame.

        Empty / missing centerlines yield ``np.zeros((0, 3))``.
        """
        if self.centerline is None:
            return np.zeros((0, 3))
        cl = np.asarray(self.centerline, dtype=float)
        if cl.ndim != 2 or cl.shape[0] < 2 or cl.shape[1] != 3:
            return np.zeros((0, 3))
        if self._mesh_world_to_local is None:
            return cl
        # Apply the same 4×4 rotation that ``set_stl_path`` applied to the mesh.
        try:
            return trimesh.transformations.transform_points(cl, self._mesh_world_to_local)
        except Exception:
            return cl

    def generate_inner_mold(self) -> trimesh.Trimesh:
        """Generate the solid inner-diameter mold from the outer cavity mesh.

        Pipeline (matches the "peel off one wall-thickness of skin" intent):
          1. Slice the outer mesh perpendicular to the LOCAL centerline
             tangent (not the world Z axis) at ``inner_section_delta_mm``
             arc-length spacing. This is critical for curved tubes — the
             cross-section of a bent pipe under a Z-slice is a skewed
             ellipse, and offsetting that by ``t`` neither matches the true
             wall thickness nor preserves the original cross-section shape.
          2. For every slice, take the largest closed contour and apply a
             true 2D inward parallel offset (Shapely ``buffer(-t)``) — every
             outer edge moves inward by exactly ``t`` along its inward
             normal, with rounded fillets at concave corners. This replaces
             the old centroid-radial scaling that distorted non-circular
             cross-sections.
          3. Resample every offset contour at fixed polar angles in the
             local (u, v) frame, with frames computed by parallel-transport
             (rotation-minimizing) along the centerline. Index ``k`` then
             always points in the same angular direction across rings, so
             the loft has zero twist even on bent tubes.
          4. Smooth the (i, θ) parametric grid along the centerline with a
             Savitzky-Golay filter so STL-slicing noise and small
             wall-thickness jitter no longer propagate into the surface.
          5. Map each smoothed 2D ring back to 3D using its local frame and
             loft, then add planar fan caps and fix normals.

        Falls back to the older world-Z slicing path when no centerline is
        available — that path uses the same ``buffer(-t)`` offset and SG
        smoothing, so straight tubes still get the smoothness improvements.
        """
        if self.mesh is None or self.mesh.bounds is None:
            raise ValueError("No mesh loaded")

        z_data, thickness_data = self._collect_wall_thickness_series()
        if len(z_data) < 2:
            raise ValueError("缺少中心线长度-壁厚数据，无法生成实心内径模型")

        # Try the centerline-perpendicular path first when available.
        if self.inner_use_centerline:
            centerline_local = self._centerline_in_mesh_frame()
            if len(centerline_local) >= 4:
                try:
                    return self._generate_inner_via_centerline(
                        centerline_local, z_data, thickness_data
                    )
                except ValueError:
                    raise
                except Exception:
                    # Any unexpected failure (e.g. degenerate slice) falls
                    # back to the world-Z path so the user still gets a model.
                    pass

        return self._generate_inner_via_z_axis(z_data, thickness_data)

    def _generate_inner_via_z_axis(
        self,
        z_data: np.ndarray,
        thickness_data: np.ndarray,
    ) -> trimesh.Trimesh:
        """World-Z slicing path. Best for straight tubes; legacy fallback."""
        bounds = self.mesh.bounds
        z_min, z_max = float(bounds[0][2]), float(bounds[1][2])
        if z_max - z_min < 1.0:
            raise ValueError("外径形腔 Z 方向范围太小，无法生成实心内径模型")

        # ─ 1. Dense outer slicing (default 1 mm) on a Taubin-smoothed copy ─
        # The pre-slice Taubin removes STL triangulation noise at the source
        # so designed cross-section features are preserved while the
        # orange-peel high-frequency jitter is gone before any slice is cut.
        delta = max(0.2, float(self.inner_section_delta_mm))
        slicing_mesh = self._smoothed_outer_mesh_for_slicing()
        self.extract_sections(delta=delta, mesh=slicing_mesh)
        if not self.section_positions or not self.sections:
            raise ValueError("无法从外径形腔提取截面，无法生成实心内径模型")

        # ─ 2. Wall-thickness lookup helpers ─────────────────────────────────
        data_len = float(z_data[-1]) if z_data[-1] > z_data[0] else max(z_max - z_min, 1.0)
        # Optional: smooth the wall-thickness profile so radius noise does
        # not show up as concentric bumps on the inner surface.
        thickness_smooth = thickness_data
        if len(thickness_data) >= 7:
            try:
                from scipy.signal import savgol_filter as _sg
                w = min(11, len(thickness_data))
                if w % 2 == 0:
                    w -= 1
                if w >= 5:
                    thickness_smooth = _sg(thickness_data, w, 3, mode='nearest')
            except Exception:
                thickness_smooth = thickness_data

        def wall_thickness_at(z: float) -> float:
            if z_max - z_min < 1e-9:
                station = float(z)
            else:
                station = (float(z) - z_min) / (z_max - z_min) * data_len
            return float(np.interp(station, z_data, thickness_smooth,
                                   left=thickness_smooth[0], right=thickness_smooth[-1]))

        # ─ 3. True 2D inward offset + canonical angular resampling ──────────
        n_pts = max(16, int(self.inner_section_points))
        ref_angle = 0.0  # +X direction from each section's own centroid
        valid_z: list = []
        valid_rings: list = []
        offset_areas: list = []

        for z, section in zip(self.section_positions, self.sections):
            if section is None or section.ndim != 2 or section.shape[1] != 2:
                continue
            if len(section) < 3:
                continue
            t = wall_thickness_at(z)
            if t <= 0:
                continue
            inner = _polygon_buffer_inward(section, t)
            if inner is None or len(inner) < 3:
                continue
            area = abs(_signed_area(inner))
            if area < 1e-3:  # collapsed by buffer — skip
                continue
            ring = _resample_by_polar_angle(inner, n_pts, ref_angle=ref_angle)
            if ring.shape[0] != n_pts:
                continue
            ring = _fourier_smooth_ring(
                ring,
                keep_harmonics=int(self.inner_angular_keep_harmonics),
                ref_angle=ref_angle,
            )
            valid_z.append(float(z))
            valid_rings.append(ring)
            offset_areas.append(area)

        if len(valid_rings) < 4:
            raise ValueError("外径形腔截面不足，无法生成实心内径模型")

        # Drop catastrophic outliers (e.g. sections at the very ends where
        # the mesh end caps produced a degenerate ring even after offset).
        median_area = float(np.median(offset_areas))
        if median_area > 0:
            keep_mask = [a >= median_area * 0.30 for a in offset_areas]
            if sum(keep_mask) >= 4:
                valid_z = [z for z, k in zip(valid_z, keep_mask) if k]
                valid_rings = [r for r, k in zip(valid_rings, keep_mask) if k]

        # Sort by Z just in case extract_sections order ever changes.
        order = np.argsort(valid_z)
        valid_z = [valid_z[i] for i in order]
        valid_rings = [valid_rings[i] for i in order]

        # ─ 4. Smooth the (Nz, Nθ, 2) grid along Z ───────────────────────────
        rings = np.asarray(valid_rings, dtype=float)  # (Nz, Nθ, 2)
        window = max(3, int(self.inner_smooth_window_mm) | 1)  # force odd
        rings = _smooth_rings_along_axis(
            rings, window=window, poly_order=int(self.inner_smooth_polyorder)
        )

        # ─ 4b. Angular Gaussian low-pass on each ring (the "去小波浪") ────
        # 杀掉绕一圈方向上的高频抖动（STL 噪声 / polar 重采样毛刺 /
        # buffer 副产物），保留所有设计形状特征。
        sigma_a = float(self.inner_ring_angular_sigma_pts)
        if sigma_a > 0:
            for k in range(rings.shape[0]):
                rings[k] = _gaussian_smooth_ring_periodic(rings[k], sigma_pts=sigma_a)

        # Optional legacy down-sampling for tiny preview meshes.
        if self.inner_max_sections and rings.shape[0] > int(self.inner_max_sections):
            keep_idx = np.linspace(0, rings.shape[0] - 1, int(self.inner_max_sections))
            keep_idx = np.unique(np.round(keep_idx).astype(int))
            rings = rings[keep_idx]
            valid_z = [valid_z[int(i)] for i in keep_idx]

        # ─ 5. Build the lofted solid ────────────────────────────────────────
        z_arr = np.asarray(valid_z, dtype=float)
        sections_3d = []
        nθ = rings.shape[1]
        for i in range(rings.shape[0]):
            sec_3d = np.column_stack([
                rings[i, :, 0],
                rings[i, :, 1],
                np.full(nθ, z_arr[i]),
            ])
            sections_3d.append(sec_3d)

        # Stash for the NURBS STEP exporter.
        self.inner_rings_3d = [sec.copy() for sec in sections_3d]

        self.inner_mesh = loft_sections(
            np.column_stack([np.zeros_like(z_arr), np.zeros_like(z_arr), z_arr]),
            sections_3d,
            closed=True,
        )
        _apply_taubin_smoothing(
            self.inner_mesh,
            iterations=int(self.inner_taubin_iterations),
            lamb=float(self.inner_taubin_lamb),
            nu=float(self.inner_taubin_nu),
        )
        return self.inner_mesh

    def _generate_inner_via_centerline(
        self,
        centerline_local: np.ndarray,
        z_data: np.ndarray,
        thickness_data: np.ndarray,
    ) -> trimesh.Trimesh:
        """Centerline-perpendicular slicing path. Required for curved tubes.

        Slices the mesh at every centerline sample with the local tangent as
        plane normal, builds the inner contour via ``buffer(-t)`` in the
        slice's own (u, v) frame, smooths the parametric grid along the
        centerline, and lofts the rings back into 3D using rotation-
        minimizing local frames.
        """
        # ─ 1. Resample centerline at uniform arc length ─────────────────────
        step = max(0.2, float(self.inner_centerline_step_mm))
        cl = _resample_centerline_arc(centerline_local, step_mm=step)
        if len(cl) < 4:
            raise ValueError("中心线点数不足，无法沿法向切片")

        # ─ 1b. 中心线本身的高频抖动消除 ──────────────────────────────────────
        # PP 分析输出的中心线常带有亚毫米级抖动；这些抖动会被切片位置
        # 直接继承到内模 v 方向，表现为沿管轴的小波浪。重采样后用
        # 高斯核压平，整体走势（弯管的几十~几百 mm 半径弯）几乎不动。
        cl_sigma = float(self.inner_centerline_smooth_sigma_pts)
        if cl_sigma > 0 and len(cl) >= 5:
            cl = _smooth_centerline_arc(cl, sigma_pts=cl_sigma)

        # ─ 2. Tangents + parallel-transport (u, v) frames ──────────────────
        tangents = _centerline_tangents(cl)
        us, vs = _parallel_transport_frames(tangents)

        # ─ 3. Wall-thickness sampler (smoothed) by arc-length on centerline
        thickness_smooth = thickness_data
        if len(thickness_data) >= 7:
            try:
                from scipy.signal import savgol_filter as _sg
                w = min(11, len(thickness_data))
                if w % 2 == 0:
                    w -= 1
                if w >= 5:
                    thickness_smooth = _sg(thickness_data, w, 3, mode='nearest')
            except Exception:
                thickness_smooth = thickness_data

        # Arc length along the resampled centerline (matches z_data domain).
        cl_arc = np.concatenate([
            [0.0],
            np.cumsum(np.linalg.norm(np.diff(cl, axis=0), axis=1)),
        ])
        # Optionally rescale the centerline arc length to align with the
        # PP-side ``中心线长度(mm)`` axis. If they already match (PP produced
        # a 1 mm grid and we used the same), this is a no-op.
        ref_total = float(z_data[-1] - z_data[0])
        local_total = float(cl_arc[-1])
        if ref_total > 1e-3 and local_total > 1e-3:
            scaled_arc = cl_arc * (ref_total / local_total) + float(z_data[0])
        else:
            scaled_arc = cl_arc

        wt_at = np.interp(
            scaled_arc, z_data, thickness_smooth,
            left=thickness_smooth[0], right=thickness_smooth[-1],
        )

        # ─ 4. Slice perpendicular to local tangent at every centerline sample
        # Use a Taubin-smoothed copy of the source mesh so STL triangulation
        # noise is gone BEFORE the slice is taken (preserves designed
        # cross-section features while killing the orange-peel cause).
        n_pts = max(16, int(self.inner_section_points))
        slicing_mesh = self._smoothed_outer_mesh_for_slicing()
        valid_idx: list = []
        valid_rings: list = []  # 2D rings in local (u, v) frame
        offset_areas: list = []

        for i in range(len(cl)):
            t_wall = float(wt_at[i])
            if t_wall <= 0 or not np.isfinite(t_wall):
                continue
            try:
                section = slicing_mesh.section(
                    plane_origin=cl[i],
                    plane_normal=tangents[i],
                )
            except Exception:
                continue
            outer = _largest_loop_in_local_frame(section, cl[i], us[i], vs[i])
            if outer.shape[0] < 3:
                continue
            inner = _polygon_buffer_inward(outer, t_wall)
            if inner is None or len(inner) < 3:
                continue
            area = abs(_signed_area(inner))
            if area < 1e-3:
                continue
            ring = _resample_by_polar_angle(inner, n_pts, ref_angle=0.0)
            if ring.shape[0] != n_pts:
                continue
            # Per-ring Fourier low-pass — wipes STL triangulation noise.
            ring = _fourier_smooth_ring(
                ring,
                keep_harmonics=int(self.inner_angular_keep_harmonics),
                ref_angle=0.0,
            )
            valid_idx.append(i)
            valid_rings.append(ring)
            offset_areas.append(area)

        if len(valid_rings) < 4:
            raise ValueError("沿中心线法向有效截面不足，回退至 Z 轴切片路径")

        # Drop catastrophic outliers (mesh end caps usually).
        median_area = float(np.median(offset_areas))
        if median_area > 0:
            keep_mask = [a >= median_area * 0.30 for a in offset_areas]
            if sum(keep_mask) >= 4:
                valid_idx = [i for i, k in zip(valid_idx, keep_mask) if k]
                valid_rings = [r for r, k in zip(valid_rings, keep_mask) if k]

        # ─ 5a. Smooth the (Nz, Nθ, 2) grid along the centerline ────────────
        rings = np.asarray(valid_rings, dtype=float)
        window = max(3, int(self.inner_smooth_window_mm) | 1)
        rings = _smooth_rings_along_axis(
            rings, window=window, poly_order=int(self.inner_smooth_polyorder)
        )

        # ─ 5b. Angular Gaussian low-pass on each ring (u 方向"去小波浪") ────
        # 杀掉绕一圈方向上的高频抖动（STL 噪声 / polar 重采样毛刺 /
        # buffer 副产物），保留所有设计形状特征。
        sigma_a = float(self.inner_ring_angular_sigma_pts)
        if sigma_a > 0:
            for k in range(rings.shape[0]):
                rings[k] = _gaussian_smooth_ring_periodic(rings[k], sigma_pts=sigma_a)

        # Optional legacy down-sampling for tiny preview meshes.
        if self.inner_max_sections and rings.shape[0] > int(self.inner_max_sections):
            keep_idx = np.linspace(0, rings.shape[0] - 1, int(self.inner_max_sections))
            keep_idx = np.unique(np.round(keep_idx).astype(int))
            rings = rings[keep_idx]
            valid_idx = [valid_idx[int(j)] for j in keep_idx]

        # ─ 6. Map every smoothed 2D ring to 3D in the mesh's local frame ───
        sections_3d = []
        for k, i in enumerate(valid_idx):
            ring2d = rings[k]
            origin = cl[i]
            u = us[i]
            v = vs[i]
            ring3d = (
                ring2d[:, [0]] * u +    # x_local along u
                ring2d[:, [1]] * v +    # y_local along v
                origin
            )
            sections_3d.append(ring3d)

        # The first arg of loft_sections is unused except for length, but
        # passing the actual centerline points lets future readers debug.
        path = np.asarray([cl[i] for i in valid_idx], dtype=float)
        # Stash for the NURBS STEP exporter.
        self.inner_rings_3d = [sec.copy() for sec in sections_3d]
        self.inner_mesh = loft_sections(path, sections_3d, closed=True)
        _apply_taubin_smoothing(
            self.inner_mesh,
            iterations=int(self.inner_taubin_iterations),
            lamb=float(self.inner_taubin_lamb),
            nu=float(self.inner_taubin_nu),
        )
        return self.inner_mesh

    def _collect_wall_thickness_series(self) -> tuple:
        """Pull (z, wall_thickness) sorted arrays from ``perimeter_data``.

        Prefers ``修改后壁厚(mm)`` (post-edit value) and falls back to
        ``壁厚(mm)``. Removes non-positive samples and de-duplicates the Z
        axis so downstream interpolation remains monotonic.
        """
        z_list: list = []
        wt_list: list = []
        for row in self.perimeter_data or []:
            wt = row.get('修改后壁厚(mm)')
            if wt is None:
                wt = row.get('壁厚(mm)')
            z = row.get('中心线长度(mm)')
            if wt is None or z is None:
                continue
            try:
                wt_f = float(wt)
                z_f = float(z)
            except (TypeError, ValueError):
                continue
            if wt_f <= 0 or not np.isfinite(wt_f) or not np.isfinite(z_f):
                continue
            z_list.append(z_f)
            wt_list.append(wt_f)

        if len(z_list) < 2:
            return np.asarray(z_list, dtype=float), np.asarray(wt_list, dtype=float)

        z_arr = np.asarray(z_list, dtype=float)
        wt_arr = np.asarray(wt_list, dtype=float)
        order = np.argsort(z_arr)
        z_arr = z_arr[order]
        wt_arr = wt_arr[order]
        # Drop duplicate z (keep first occurrence) so np.interp stays valid.
        keep = np.concatenate([[True], np.diff(z_arr) > 1e-9])
        return z_arr[keep], wt_arr[keep]

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_shaping', 'shaping_outer_cavity.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        """Return outer mold as CAD-loadable STEP bytes."""
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return _mesh_or_nurbs_step(self.mesh, None, is_solid=True)

    def export_inner_stl(self, output_path=None):
        if self.inner_mesh is None:
            raise ValueError("No inner mold generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_shaping', 'shaping_solid_inner.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.inner_mesh.export(output_path)
        return output_path

    def get_inner_step_bytes(self) -> bytes:
        """Return inner mold as CAD-loadable STEP bytes.

        Prefers a true NURBS solid built via OCP from the precise 3D rings —
        CAD software opens this as continuous-curvature parametric surfaces
        with no facets and no orange-peel render artifacts. Falls back to an
        OCP triangular B-rep STEP (also CAD-loadable) when the NURBS build
        fails or OCP is missing.
        """
        if self.inner_mesh is None:
            raise ValueError("No inner mold generated")
        return _mesh_or_nurbs_step(
            self.inner_mesh, self.inner_rings_3d,
            axial_subsample=self.inner_step_axial_subsample,
            angular_subsample=self.inner_step_angular_subsample,
            is_solid=True,
        )


# ─── Factory ──────────────────────────────────────────────────────────────────

PROCESSOR_MAP = {
    'belling':    BellingProcessor,
    'bending':    BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping':    ShapingProcessor,
}


def get_processor(operation: str):
    cls = PROCESSOR_MAP.get(operation)
    if cls is None:
        raise ValueError(f"Unknown RFM operation: {operation}")
    return cls()
