"""Validated CAD solids shared by RFM and TP; preview and STEP use one shape."""
import logging
import math
import os
import tempfile

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire, BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_NurbsConvert,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeRevol
from OCP.Bnd import Bnd_Box
from OCP.GC import GC_MakeSegment
from OCP.GProp import GProp_GProps
from OCP.Geom import Geom_BSplineCurve
from OCP.GeomAPI import GeomAPI_Interpolate, GeomAPI_PointsToBSpline
from OCP.GeomAbs import GeomAbs_C2
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from OCP.TColgp import TColgp_Array1OfPnt, TColgp_HArray1OfPnt
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Dir, gp_Ax1, gp_Ax2, gp_Circ, gp_Elips

logger = logging.getLogger(__name__)


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-8, False, False)
    return float(props.Mass())


def valid_solid(shape):
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    count = 0
    while exp.More():
        count += 1
        exp.Next()
    if count != 1 or not BRepCheck_Analyzer(shape).IsValid() or volume(shape) <= 1e-7:
        raise ValueError('CAD 实体无效或发生自交，请检查截面、中心线及模具尺寸')
    return shape


def bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    values = box.Get()
    return np.array(values[:3]), np.array(values[3:])


def mesh_from_shape(shape, tolerance=0.04, angular_tolerance=0.16):
    import trimesh
    from core.pp.mesh_converter import shape_to_mesh
    data = shape_to_mesh(shape, tolerance=tolerance, angular_tolerance=angular_tolerance)
    return trimesh.Trimesh(np.array(data['vertices']).reshape(-1, 3),
                           np.array(data['faces']).reshape(-1, 3), process=True)


def step_bytes(shape):
    valid_solid(shape)
    writer = STEPControl_Writer()
    if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone:
        raise RuntimeError('CAD STEP 转换失败')
    fd, path = tempfile.mkstemp(suffix='.step')
    os.close(fd)
    try:
        if writer.Write(path) != IFSelect_RetDone:
            raise RuntimeError('CAD STEP 写出失败')
        with open(path, 'rb') as stream:
            return stream.read()
    finally:
        os.remove(path)


def ellipse_wire(center, normal, u, a, b, seam=None):
    center, normal, u = map(lambda x: np.asarray(x, float), (center, normal, u))
    normal = normal/np.linalg.norm(normal)
    if seam is not None:
        seam = np.asarray(seam, float)
        seam = seam-normal*np.dot(seam, normal)
        length = float(np.linalg.norm(seam))
        seam = seam/length if length > 1e-9 else None
    scale = max(abs(float(a)), abs(float(b)), 1e-9)
    if abs(a-b) <= 1e-9*scale:
        direction = u if seam is None else seam
        axes = gp_Ax2(gp_Pnt(*center), gp_Dir(*normal), gp_Dir(*direction))
        curve = gp_Circ(axes, float(a))
        return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(curve).Edge()).Wire()
    if b > a:
        a, b = b, a
        u = np.cross(normal, u)
    if seam is not None and np.dot(u, seam) < 0:
        u = -u
    axes = gp_Ax2(gp_Pnt(*center), gp_Dir(*normal), gp_Dir(*u))
    curve = gp_Elips(axes, float(a), float(b))
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(curve).Edge()).Wire()


def parting_arcs(center, normal, u, a, b, plane_normal, plane_point):
    """把一个截面（圆或椭圆）按分型平面切成两段弧，返回 ``(t1, t2)``。

    ``[t1, t2]`` 落在 ``plane_normal`` 正侧，``[t2, t1+2π]`` 落在负侧；
    两段弧的公共端点即为两条分型线。
    """
    center, normal, u = map(lambda x: np.asarray(x, float), (center, normal, u))
    plane_normal = np.asarray(plane_normal, float)
    normal = normal/np.linalg.norm(normal)
    plane_normal = plane_normal/np.linalg.norm(plane_normal)
    w = np.cross(normal, u)
    big = float(a) if abs(float(a)) >= abs(float(b)) else float(b)
    small = float(b) if abs(float(a)) >= abs(float(b)) else float(a)
    A = big*float(u@plane_normal)
    B = small*float(w@plane_normal)
    C = float((center-np.asarray(plane_point, float))@plane_normal)
    R = float(np.hypot(A, B))
    scale = max(abs(big), 1e-9)
    if R <= abs(C)+1e-9*scale:
        raise ValueError('分型平面切不到该截面（|C|=%.4f R=%.4f）' % (abs(C), R))
    psi = float(np.arctan2(B, A))
    dd = float(np.arccos(float(np.clip(-C/R, -1., 1.))))
    t1, t2 = psi-dd, psi+dd
    if t1 < 0:
        t1 += 2*np.pi
        t2 += 2*np.pi
    return t1, t2


def parting_wire(center, normal, u, a, b, plane_normal, plane_point):
    """构造一个被分型平面切成两段弧的截面 wire（原生 4 面实体的截面）。"""
    center, normal, u = map(lambda x: np.asarray(x, float), (center, normal, u))
    normal = normal/np.linalg.norm(normal)
    scale = max(abs(float(a)), abs(float(b)), 1e-9)
    if abs(float(a)-float(b)) <= 1e-9*scale:
        axes = gp_Ax2(gp_Pnt(*center), gp_Dir(*normal), gp_Dir(*u))
        curve = gp_Circ(axes, float(a))
    else:
        if float(b) > float(a):
            a, b = float(b), float(a)
            u = np.cross(normal, u)
        axes = gp_Ax2(gp_Pnt(*center), gp_Dir(*normal), gp_Dir(*u))
        curve = gp_Elips(axes, float(a), float(b))
    t1, t2 = parting_arcs(center, normal, u, a, b, plane_normal, plane_point)
    wire = BRepBuilderAPI_MakeWire()
    wire.Add(BRepBuilderAPI_MakeEdge(curve, float(t1), float(t2)).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(curve, float(t2), float(t1+2*np.pi)).Edge())
    return wire.Wire()


def contour_wire(points):
    pts = np.asarray(points, float)
    arr = TColgp_HArray1OfPnt(1, len(pts))
    for i, p in enumerate(pts):
        arr.SetValue(i+1, gp_Pnt(*p))
    curve = GeomAPI_Interpolate(arr, True, 1e-7)
    curve.Perform()
    if not curve.IsDone():
        raise ValueError('截面曲线拟合失败')
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(curve.Curve()).Edge()).Wire()


def _build_loft(wires, smooth):
    builder = BRepOffsetAPI_ThruSections(True, not smooth, 1e-6)
    builder.CheckCompatibility(False)
    for wire in wires:
        builder.AddWire(wire)
    if smooth:
        builder.SetMaxDegree(2)
    builder.Build()
    if not builder.IsDone():
        raise ValueError('截面放样失败')
    return valid_solid(builder.Shape())


def loft(wires, smooth=False, max_sections=300):
    """把一串截面放样成实体。

    smooth=False（默认）走直纹面，保持既有模块行为完全不变；
    smooth=True 走二次 B 样条插值曲面（SetMaxDegree(2)），配合 parting_wire
    原生直出 4 面光滑实体，失败时自动退回直纹面。
    """
    if len(wires) < 2:
        raise ValueError('至少需要两个截面')
    if smooth:
        chosen = wires
        if max_sections and len(wires) > max_sections:
            stride = int(np.ceil(len(wires)/float(max_sections)))
            indices = list(range(0, len(wires)-1, stride))+[len(wires)-1]
            chosen = [wires[i] for i in indices]
        try:
            return _build_loft(chosen, True)
        except Exception as exc:  # noqa: BLE001 - 任何失败都退回直纹面
            logger.warning('光滑放样失败，退回直纹面：%s', exc)
    return _build_loft(wires, False)


def revolve_profile(z, r):
    from shapely.geometry import Polygon
    points = np.column_stack((z, r))
    points = points[np.r_[True, np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-8]]
    polygon = Polygon(points)
    if not polygon.is_valid or polygon.area <= 1e-6 or np.min(r) < 0:
        raise ValueError('旋转截面未闭合、发生自交或半径无效')
    wire = BRepBuilderAPI_MakePolygon()
    for axial, radius in points:
        wire.Add(gp_Pnt(float(radius), 0, float(axial)))
    wire.Close()
    face = BRepBuilderAPI_MakeFace(wire.Wire()).Face()
    builder = BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)))
    return valid_solid(builder.Shape())


def _dedup_axial_profile(axial_raw, r_raw):
    """去重并确保轴向坐标严格递增、半径有限为正，同时严格保留首尾端点。"""
    z_raw = np.asarray(axial_raw, dtype=float)
    r_arr = np.asarray(r_raw, dtype=float)
    if z_raw.ndim != 1 or r_arr.ndim != 1 or len(z_raw) != len(r_arr) or len(z_raw) < 2:
        raise ValueError('回转母线点数不足')
    if not np.all(np.isfinite(z_raw)) or not np.all(np.isfinite(r_arr)) or np.any(r_arr <= 0):
        raise ValueError('回转母线轴向或半径必须为有限正数')

    kept_idx = [0]
    for i in range(1, len(z_raw) - 1):
        dz = z_raw[i] - z_raw[kept_idx[-1]]
        dr = r_arr[i] - r_arr[kept_idx[-1]]
        if dz > 1e-6 and float(np.hypot(dz, dr)) > 1e-6:
            kept_idx.append(i)
    if len(z_raw) - 1 != kept_idx[-1]:
        if z_raw[-1] - z_raw[kept_idx[-1]] <= 1e-6 and len(kept_idx) > 1:
            kept_idx[-1] = len(z_raw) - 1
        else:
            kept_idx.append(len(z_raw) - 1)
    z = z_raw[kept_idx]
    r = r_arr[kept_idx]
    if len(z) < 2 or float(z[-1] - z[0]) <= 1e-8 or np.any(np.diff(z) <= 0):
        raise ValueError('回转母线轴向坐标必须严格递增')
    return z, r


def _is_collinear_profile(z, r, tol=1e-7):
    dz_tot = float(z[-1] - z[0])
    dr_tot = float(r[-1] - r[0])
    chord = float(np.hypot(dz_tot, dr_tot))
    if len(z) <= 2 or chord <= 1e-12:
        return True
    perp = np.abs((z - z[0]) * dr_tot - (r - r[0]) * dz_tot) / chord
    return float(np.max(perp)) < tol


def _axial_pnt(axial, radius, axis='x'):
    if axis == 'x':
        return gp_Pnt(float(axial), 0.0, float(radius))
    return gp_Pnt(float(radius), 0.0, float(axial))


def _curve_for_segment(z_seg, r_seg, axis='x', approx_tol=0.005):
    z_seg, r_seg = _dedup_axial_profile(z_seg, r_seg)
    if _is_collinear_profile(z_seg, r_seg):
        return GC_MakeSegment(
            _axial_pnt(z_seg[0], r_seg[0], axis),
            _axial_pnt(z_seg[-1], r_seg[-1], axis),
        ).Value()
    if approx_tol is not None and len(z_seg) > 12:
        arr_approx = TColgp_Array1OfPnt(1, len(z_seg))
        for i, (zi, ri) in enumerate(zip(z_seg, r_seg), 1):
            arr_approx.SetValue(i, _axial_pnt(zi, ri, axis))
        approx = GeomAPI_PointsToBSpline(arr_approx, 3, 3, GeomAbs_C2, float(approx_tol))
        if approx.IsDone():
            bs = approx.Curve()
            bs.SetPole(1, _axial_pnt(z_seg[0], r_seg[0], axis))
            bs.SetPole(bs.NbPoles(), _axial_pnt(z_seg[-1], r_seg[-1], axis))
            return bs
    arr = TColgp_HArray1OfPnt(1, len(z_seg))
    for i, (zi, ri) in enumerate(zip(z_seg, r_seg), 1):
        arr.SetValue(i, _axial_pnt(zi, ri, axis))
    interp = GeomAPI_Interpolate(arr, False, 1e-7)
    interp.Perform()
    if not interp.IsDone():
        raise ValueError('回转光滑母线插值失败')
    return interp.Curve()


def _sample_subcurve(z, r, z_lo, z_hi):
    """截取 [z_lo, z_hi] 范围内的母线点列，端点通过线性插值精确补齐。"""
    mask = (z > z_lo + 1e-7) & (z < z_hi - 1e-7)
    r_lo = float(np.interp(z_lo, z, r))
    r_hi = float(np.interp(z_hi, z, r))
    zs = np.r_[float(z_lo), z[mask], float(z_hi)]
    rs = np.r_[r_lo, r[mask], r_hi]
    return zs, rs


def _hermite_fillet_points(x0, y0, m0, x1, y1, m1, n_pts=17):
    """Fritsch-Carlson 保单调三次 Hermite 圆角采样，零过冲、保证与直线段相切。"""
    dx = float(x1 - x0)
    alpha = (float(y1) - float(y0)) / dx
    if abs(alpha) < 1e-12:
        m0_c, m1_c = 0.0, 0.0
    elif alpha > 0:
        m0_c = float(np.clip(m0, 0.0, 3.0 * alpha))
        m1_c = float(np.clip(m1, 0.0, 3.0 * alpha))
    else:
        m0_c = float(np.clip(m0, 3.0 * alpha, 0.0))
        m1_c = float(np.clip(m1, 3.0 * alpha, 0.0))

    t = np.linspace(0.0, 1.0, n_pts)
    t2 = t * t
    t3 = t2 * t
    y = (
        (2.0 * t3 - 3.0 * t2 + 1.0) * y0
        + (t3 - 2.0 * t2 + t) * dx * m0_c
        + (-2.0 * t3 + 3.0 * t2) * y1
        + (t3 - t2) * dx * m1_c
    )
    y[0] = float(y0)
    y[-1] = float(y1)
    return x0 + dx * t, y


def _fit_edge_slope(z, r, anchor_z, side='right', win_mm=8.0):
    if side == 'right':
        mask = (z >= anchor_z - 1e-9) & (z <= anchor_z + win_mm + 1e-9)
        if int(np.sum(mask)) < 2:
            idx = int(np.searchsorted(z, anchor_z, side='right'))
            idx = max(1, min(len(z) - 1, idx))
            return float((r[idx] - r[idx - 1]) / max(1e-9, z[idx] - z[idx - 1]))
    else:
        mask = (z >= anchor_z - win_mm - 1e-9) & (z <= anchor_z + 1e-9)
        if int(np.sum(mask)) < 2:
            idx = int(np.searchsorted(z, anchor_z, side='left'))
            idx = max(0, min(len(z) - 2, idx - 1))
            return float((r[idx + 1] - r[idx]) / max(1e-9, z[idx + 1] - z[idx]))
    zs = z[mask]
    rs = r[mask]
    if float(zs[-1] - zs[0]) <= 1e-9:
        return 0.0
    m = float(np.polyfit(zs - anchor_z, rs, 1)[0])
    return m if np.isfinite(m) else 0.0


def _densify_straight_segment(z_a, z_b, radius, step_mm=1.0):
    """对直线圆柱延伸段均匀密化采样，保证全局 C2 B 样条拟合紧贴直圆柱轮廓。"""
    za, zb, rad = float(z_a), float(z_b), float(radius)
    span = abs(zb - za)
    n = max(3, min(800, int(math.ceil(span / float(step_mm))) + 1))
    return np.linspace(za, zb, n), np.full(n, rad, dtype=float)


def _densify_flare_segment(z_seg, r_seg, axis_key):
    """对稀疏扩口段（如少数测试截面）按光滑曲线加密采样，避免直-弧拼接全局拟合失真。"""
    z_arr = np.asarray(z_seg, dtype=float)
    r_arr = np.asarray(r_seg, dtype=float)
    if len(z_arr) < 20 and float(z_arr[-1] - z_arr[0]) > 2.0:
        curve = _curve_for_segment(z_arr, r_arr, axis_key, approx_tol=None)
        u0 = float(curve.FirstParameter())
        u1 = float(curve.LastParameter())
        n = max(25, min(200, int(math.ceil(float(z_arr[-1] - z_arr[0]) / 0.5)) + 1))
        us = np.linspace(u0, u1, n)
        pts = [curve.Value(float(u)) for u in us]
        if axis_key == 'x':
            z_dense = np.array([p.X() for p in pts], dtype=float)
            r_dense = np.array([p.Z() for p in pts], dtype=float)
        else:
            z_dense = np.array([p.Z() for p in pts], dtype=float)
            r_dense = np.array([p.X() for p in pts], dtype=float)
        z_dense[0], r_dense[0] = float(z_arr[0]), float(r_arr[0])
        z_dense[-1], r_dense[-1] = float(z_arr[-1]), float(r_arr[-1])
        return z_dense, r_dense
    return z_arr, r_arr


def revolve_curve_to_solid(curve, axis='x'):
    """将给定的轴向母线曲线绕指定坐标轴完整回转 2π，生成严格 3 面闭合实体。"""
    axis_key = str(axis or 'x').strip().lower()
    if axis_key not in ('x', 'z'):
        raise ValueError('回转轴向仅支持 x 或 z')

    u0 = float(curve.FirstParameter())
    u1 = float(curve.LastParameter())
    p_outer_start = curve.Value(u0)
    p_outer_end = curve.Value(u1)

    if axis_key == 'x':
        x_start, r_start = float(p_outer_start.X()), float(p_outer_start.Z())
        x_end, r_end = float(p_outer_end.X()), float(p_outer_end.Z())
    else:
        x_start, r_start = float(p_outer_start.Z()), float(p_outer_start.X())
        x_end, r_end = float(p_outer_end.Z()), float(p_outer_end.X())

    if (
        not np.isfinite(x_start)
        or not np.isfinite(x_end)
        or not np.isfinite(r_start)
        or not np.isfinite(r_end)
        or r_start <= 0.0
        or r_end <= 0.0
    ):
        raise ValueError('壁厚过大，芯轴半径必须大于零')
    if abs(x_end - x_start) <= 1e-8:
        raise ValueError('回转母线轴向长度不足')

    e_outer = BRepBuilderAPI_MakeEdge(curve).Edge()
    p_ax_start = _axial_pnt(x_start, 0.0, axis_key)
    p_ax_end = _axial_pnt(x_end, 0.0, axis_key)

    wire = BRepBuilderAPI_MakeWire()
    wire.Add(e_outer)
    wire.Add(BRepBuilderAPI_MakeEdge(p_outer_end, p_ax_end).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_end, p_ax_start).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_start, p_outer_start).Edge())
    if not wire.IsDone():
        raise ValueError('芯轴回转截面线框闭合失败')

    face = BRepBuilderAPI_MakeFace(wire.Wire(), True)
    if not face.IsDone():
        raise ValueError('芯轴回转截面成面失败')
    rev_axis = gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0) if axis_key == 'x' else gp_Dir(0, 0, 1))
    builder = BRepPrimAPI_MakeRevol(face.Face(), rev_axis)
    return valid_solid(builder.Shape())


def sample_axial_curve_radii(curve, x_vals, axis='x'):
    """在回转母线上密集采样并插值求取指定轴向坐标处的精确几何半径。"""
    axis_key = str(axis or 'x').strip().lower()
    if axis_key not in ('x', 'z'):
        raise ValueError('回转轴向仅支持 x 或 z')
    xs_target = np.asarray(x_vals, dtype=float)
    if xs_target.ndim != 1 or len(xs_target) == 0:
        raise ValueError('轴向采样坐标无效')

    u0 = float(curve.FirstParameter())
    u1 = float(curve.LastParameter())
    n_samples = max(401, int(len(xs_target)) * 4)
    us = np.linspace(u0, u1, n_samples)
    xs = np.empty(n_samples, dtype=float)
    rs = np.empty(n_samples, dtype=float)
    for idx, u_val in enumerate(us):
        pt = curve.Value(float(u_val))
        if axis_key == 'x':
            xs[idx] = float(pt.X())
            rs[idx] = float(pt.Z())
        else:
            xs[idx] = float(pt.Z())
            rs[idx] = float(pt.X())

    order = np.argsort(xs)
    xs = xs[order]
    rs = rs[order]
    out = np.interp(xs_target, xs, rs)
    # 严格锁定首尾端点精确值
    p0 = curve.Value(u0)
    p1 = curve.Value(u1)
    x0, r0 = (float(p0.X()), float(p0.Z())) if axis_key == 'x' else (float(p0.Z()), float(p0.X()))
    x1, r1 = (float(p1.X()), float(p1.Z())) if axis_key == 'x' else (float(p1.Z()), float(p1.X()))
    if x1 < x0:
        x0, r0, x1, r1 = x1, r1, x0, r0
    out = np.where(np.isclose(xs_target, x0, atol=1e-9, rtol=0.0), r0, out)
    out = np.where(np.isclose(xs_target, x1, atol=1e-9, rtol=0.0), r1, out)
    return out


def offset_axial_curve_radius(curve, delta_r, axis='x'):
    """将轴向回转母线沿径向统一平移 delta_r（常数壁厚时严格满足 R_m(x) = R_c(x) + delta_r）。"""
    axis_key = str(axis or 'x').strip().lower()
    if axis_key not in ('x', 'z'):
        raise ValueError('回转轴向仅支持 x 或 z')
    shift = float(delta_r)
    if not np.isfinite(shift):
        raise ValueError('径向偏置量必须是有限数值')

    u0 = float(curve.FirstParameter())
    u1 = float(curve.LastParameter())
    if isinstance(curve, Geom_BSplineCurve):
        bs_copy = curve.Copy()
        for i in range(1, bs_copy.NbPoles() + 1):
            pt = bs_copy.Pole(i)
            if axis_key == 'x':
                new_r = float(pt.Z()) + shift
                bs_copy.SetPole(i, gp_Pnt(float(pt.X()), float(pt.Y()), new_r))
            else:
                new_r = float(pt.X()) + shift
                bs_copy.SetPole(i, gp_Pnt(new_r, float(pt.Y()), float(pt.Z())))
        result_curve = bs_copy
    else:
        p0 = curve.Value(u0)
        p1 = curve.Value(u1)
        if axis_key == 'x':
            np0 = gp_Pnt(float(p0.X()), float(p0.Y()), float(p0.Z()) + shift)
            np1 = gp_Pnt(float(p1.X()), float(p1.Y()), float(p1.Z()) + shift)
        else:
            np0 = gp_Pnt(float(p0.X()) + shift, float(p0.Y()), float(p0.Z()))
            np1 = gp_Pnt(float(p1.X()) + shift, float(p1.Y()), float(p1.Z()))
        result_curve = GC_MakeSegment(np0, np1).Value()

    # 检查密集采样半径与所有 B 样条控制点（预防控制点或曲线段越过回转轴）
    sample_us = np.linspace(float(result_curve.FirstParameter()), float(result_curve.LastParameter()), 257)
    for u_val in sample_us:
        pt = result_curve.Value(float(u_val))
        rad = float(pt.Z()) if axis_key == 'x' else float(pt.X())
        if not np.isfinite(rad) or rad <= 0.0:
            raise ValueError('壁厚过大，芯轴半径必须大于零')
    return result_curve


def revolve_smooth_mandrel(flare_z, flare_r, ext_before=None, ext_after=None, fillet_mm=4.0, axis='x', return_info=False):
    """扩口段 + 可选小端直圆柱拉伸（有延伸必有交界圆角，默认 4 mm，硬性口径）→ 严格 3 面实体。

    交界圆角不再以“扩口端起始斜率是否超过阈值”决定是否启用：只要存在小端直线延伸段
    且几何空间允许，就必须在交界两侧各取一半长度（默认 4 mm）用单调 Hermite 平滑过渡。
    起始斜率≈0 时该过渡带数值上接近直圆柱，但仍按 4 mm 过渡带建模并记入 transition_length_mm。
    """
    z, r = _dedup_axial_profile(flare_z, flare_r)
    if ext_before is not None and ext_after is not None:
        raise ValueError('芯轴只允许从单个小端面直线拉伸')

    axis_key = str(axis or 'x').strip().lower()
    if axis_key not in ('x', 'z'):
        raise ValueError('回转轴向仅支持 x 或 z')

    r_start = float(r[0])
    r_end = float(r[-1])
    z_f0 = float(z[0])
    z_f1 = float(z[-1])
    z_min = z_f0
    z_max = z_f1
    if ext_before is not None:
        zb, rb = float(ext_before[0]), float(ext_before[1])
        if zb >= z_f0 - 1e-9 or abs(rb - r_start) > 1e-6:
            raise ValueError('前端直线圆柱拉伸起点或半径不匹配')
        z_min = zb
    if ext_after is not None:
        za, ra = float(ext_after[0]), float(ext_after[1])
        if za <= z_f1 + 1e-9 or abs(ra - r_end) > 1e-6:
            raise ValueError('后端直线圆柱拉伸终点或半径不匹配')
        z_max = za

    flare_span = z_f1 - z_f0
    used_fillet_mm = 0.0
    requested_fillet = max(0.0, float(fillet_mm or 0.0))
    if ext_before is not None:
        fillet_delta = min(requested_fillet, 0.25 * flare_span, 0.5 * (z_f0 - z_min))
    elif ext_after is not None:
        fillet_delta = min(requested_fillet, 0.25 * flare_span, 0.5 * (z_max - z_f1))
    else:
        fillet_delta = 0.0
    use_fillet_blend = fillet_delta >= 0.2

    # 若整条外轮廓本身严格共线且不要求交界圆角，直接用单条解析直线段旋转（精确零误差）。
    # 有延伸段且要求圆角时，即使起始斜率为0也必须进入圆角混合分支，保持4 mm过渡带口径。
    full_z = np.r_[z_min, z, z_max] if (ext_before is not None or ext_after is not None) else z
    full_r = np.r_[r_start, r, r_end] if (ext_before is not None or ext_after is not None) else r
    if _is_collinear_profile(full_z, full_r) and not use_fillet_blend:
        merged_curve = _curve_for_segment([z_min, z_max], [r_start, r_end], axis_key)
    elif ext_before is not None:
        ext_len = z_f0 - z_min
        delta = fillet_delta
        if use_fillet_blend:
            h = 0.5 * delta
            z_a = z_f0 - h
            z_b = z_f0 + h
            r_b = float(np.interp(z_b, z, r))
            m_b = _fit_edge_slope(z, r, z_b, side='right')
            zf, rf = _hermite_fillet_points(z_a, r_start, 0.0, z_b, r_b, m_b, n_pts=17)
            z_fl_sub, r_fl_sub = _sample_subcurve(z, r, z_b, z_f1)
            z_fl, r_fl = _densify_flare_segment(z_fl_sub, r_fl_sub, axis_key)
            z_ext, r_ext = _densify_straight_segment(z_min, z_a, r_start)
            zs = np.concatenate([z_ext[:-1], zf[:-1], z_fl])
            rs = np.concatenate([r_ext[:-1], rf[:-1], r_fl])
            used_fillet_mm = float(delta)
        else:
            z_ext, r_ext = _densify_straight_segment(z_min, z_f0, r_start)
            z_fl, r_fl = _densify_flare_segment(z, r, axis_key)
            zs = np.concatenate([z_ext[:-1], z_fl])
            rs = np.concatenate([r_ext[:-1], r_fl])
        merged_curve = _curve_for_segment(zs, rs, axis_key, approx_tol=0.005)
    elif ext_after is not None:
        ext_len = z_max - z_f1
        delta = fillet_delta
        if use_fillet_blend:
            h = 0.5 * delta
            z_a = z_f1 - h
            z_b = z_f1 + h
            r_a = float(np.interp(z_a, z, r))
            m_a = _fit_edge_slope(z, r, z_a, side='left')
            zf, rf = _hermite_fillet_points(z_a, r_a, m_a, z_b, r_end, 0.0, n_pts=17)
            z_fl_sub, r_fl_sub = _sample_subcurve(z, r, z_f0, z_a)
            z_fl, r_fl = _densify_flare_segment(z_fl_sub, r_fl_sub, axis_key)
            z_ext, r_ext = _densify_straight_segment(z_b, z_max, r_end)
            zs = np.concatenate([z_fl[:-1], zf[:-1], z_ext])
            rs = np.concatenate([r_fl[:-1], rf[:-1], r_ext])
            used_fillet_mm = float(delta)
        else:
            z_fl, r_fl = _densify_flare_segment(z, r, axis_key)
            z_ext, r_ext = _densify_straight_segment(z_f1, z_max, r_end)
            zs = np.concatenate([z_fl[:-1], z_ext])
            rs = np.concatenate([r_fl[:-1], r_ext])
        merged_curve = _curve_for_segment(zs, rs, axis_key, approx_tol=0.005)
    else:
        merged_curve = _curve_for_segment(z, r, axis_key, approx_tol=0.005)

    e_outer = BRepBuilderAPI_MakeEdge(merged_curve).Edge()

    p_outer_start = _axial_pnt(z_min, r_start, axis_key)
    p_outer_end = _axial_pnt(z_max, r_end, axis_key)
    p_ax_start = _axial_pnt(z_min, 0.0, axis_key)
    p_ax_end = _axial_pnt(z_max, 0.0, axis_key)

    wire = BRepBuilderAPI_MakeWire()
    wire.Add(e_outer)
    wire.Add(BRepBuilderAPI_MakeEdge(p_outer_end, p_ax_end).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_end, p_ax_start).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_start, p_outer_start).Edge())
    if not wire.IsDone():
        raise ValueError('芯轴回转截面线框闭合失败')

    face = BRepBuilderAPI_MakeFace(wire.Wire(), True)
    if not face.IsDone():
        raise ValueError('芯轴回转截面成面失败')
    rev_axis = gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0) if axis_key == 'x' else gp_Dir(0, 0, 1))
    builder = BRepPrimAPI_MakeRevol(face.Face(), rev_axis)
    shape = valid_solid(builder.Shape())
    if return_info:
        return shape, {'transition_length_mm': round(used_fillet_mm, 4)}
    return shape


def revolve_smooth_cavity_three_face(x_vals, r_vals):
    """原生 OCC 单一低节点 C2 母线绕 +X 完整回转 2π，直出严格 3 面闭合扩口腔体实体。

    1 张连续回转侧壁 + 2 个平面端盖，0 分型边，与扩口芯轴共享同一套 X 轴标准坐标系。
    """
    return revolve_smooth_mandrel(x_vals, r_vals, axis='x')


def revolve_smooth_cavity_four_face(x_vals, r_vals):
    """原生 OCC 双半回转 + 独立 NURBS 侧面生成标准 X 轴 4 面扩口腔体实体。

    两张半侧面先按低节点 C2 母线绕 +X 旋转 ±π，再各自转为独立 B_SPLINE_SURFACE_WITH_KNOTS
    （保持两端盖为精确平面），防止 SolidWorks 导入时合并回转面吞掉分型线，并消除网页看图
    软件在高密节点回转面上的离散凹陷。
    """
    x, r = _dedup_axial_profile(x_vals, r_vals)
    curve = _curve_for_segment(x, r, axis='x', approx_tol=0.005)
    e_merid = BRepBuilderAPI_MakeEdge(curve).Edge()
    ax_x = gp_Ax1(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0))

    f_half1 = BRepBuilderAPI_NurbsConvert(BRepPrimAPI_MakeRevol(e_merid, ax_x, math.pi).Shape(), True).Shape()
    f_half2 = BRepBuilderAPI_NurbsConvert(BRepPrimAPI_MakeRevol(e_merid, ax_x, -math.pi).Shape(), True).Shape()

    def _cap_face(x_pos, radius, normal_dir):
        circ = gp_Circ(gp_Ax2(gp_Pnt(float(x_pos), 0.0, 0.0), normal_dir, gp_Dir(0.0, 0.0, 1.0)), float(radius))
        w = BRepBuilderAPI_MakeWire()
        w.Add(BRepBuilderAPI_MakeEdge(circ, 0.0, math.pi).Edge())
        w.Add(BRepBuilderAPI_MakeEdge(circ, math.pi, 2.0 * math.pi).Edge())
        face = BRepBuilderAPI_MakeFace(w.Wire(), True)
        if not face.IsDone():
            raise ValueError('扩口腔体端盖成面失败')
        return face.Face()

    cap0 = _cap_face(float(x[0]), float(r[0]), gp_Dir(-1.0, 0.0, 0.0))
    cap1 = _cap_face(float(x[-1]), float(r[-1]), gp_Dir(1.0, 0.0, 0.0))

    sewing = BRepBuilderAPI_Sewing(1e-5)
    for sh in (f_half1, f_half2, cap0, cap1):
        sewing.Add(sh)
    sewing.Perform()
    shell = TopoDS.Shell_s(sewing.SewedShape())
    solid = BRepBuilderAPI_MakeSolid(shell).Solid()
    BRepLib.OrientClosedSolid_s(solid)
    return valid_solid(solid)


def cut_mold(cavity, config):
    """Centered XYZ block. Subtract the full outer envelope, never the tube wall."""
    low, high = bounds(cavity)
    extent = high-low
    margin = float(config.get('mold_margin', 15))
    if not np.isfinite(margin) or margin < 1 or margin > 500:
        raise ValueError('模具单侧余量必须在 1–500 mm 之间')
    recommended = np.ceil((extent+2*margin)*10)/10
    size = recommended.copy()
    if not config.get('mold_auto_size', True):
        size = np.array([float(config.get('mold_size_'+axis, 0)) for axis in 'xyz'])
        if not np.all(np.isfinite(size)) or np.any(size < extent+2):
            raise ValueError('模具 XYZ 尺寸必须比腔体包围盒至少大 2 mm（单侧 1 mm）')
    origin = (low+high-size)/2
    block = BRepPrimAPI_MakeBox(gp_Pnt(*origin), *map(float, size)).Shape()
    cutter = BRepAlgoAPI_Cut(block, cavity)
    cutter.Build()
    if not cutter.IsDone():
        raise ValueError('模具反切失败')
    result = valid_solid(cutter.Shape())
    expected = float(np.prod(size))-volume(cavity)
    if abs(volume(result)-expected) > max(0.01, expected*1e-7):
        raise ValueError('反切体积校验失败')
    return result, {'size_xyz_mm': size.tolist(), 'recommended_xyz_mm': recommended.tolist(),
                    'cavity_bounds_xyz_mm': [low.tolist(), high.tolist()],
                    'cavity_volume_mm3': volume(cavity), 'mold_volume_mm3': volume(result),
                    'minimum_margin_mm': float(np.min((size-extent)/2))}
