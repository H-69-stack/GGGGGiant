"""Validated CAD solids shared by RFM and TP; preview and STEP use one shape."""
import logging
import os
import tempfile

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeRevol
from OCP.Bnd import Bnd_Box
from OCP.GProp import GProp_GProps
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from OCP.TColgp import TColgp_HArray1OfPnt
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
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


def revolve_smooth_mandrel(flare_z, flare_r, ext_before=None, ext_after=None):
    """扩口段光滑曲线旋转面 + 可选单端精确解析圆柱延伸段 + 两平面端盖（3~4 面精确实体）。"""
    z_raw = np.asarray(flare_z, dtype=float)
    r_raw = np.asarray(flare_r, dtype=float)
    if z_raw.ndim != 1 or r_raw.ndim != 1 or len(z_raw) != len(r_raw) or len(z_raw) < 2:
        raise ValueError('扩口母线点数不足')
    if not np.all(np.isfinite(z_raw)) or not np.all(np.isfinite(r_raw)) or np.any(r_raw <= 0):
        raise ValueError('扩口母线轴向或半径必须为有限正数')

    # 去重同时严格保留首尾端点，并保证轴向严格递增
    kept_idx = [0]
    for i in range(1, len(z_raw) - 1):
        if z_raw[i] - z_raw[kept_idx[-1]] > 1e-6 and float(np.hypot(z_raw[i] - z_raw[kept_idx[-1]], r_raw[i] - r_raw[kept_idx[-1]])) > 1e-6:
            kept_idx.append(i)
    if len(z_raw) - 1 != kept_idx[-1]:
        if z_raw[-1] - z_raw[kept_idx[-1]] <= 1e-6 and len(kept_idx) > 1:
            kept_idx[-1] = len(z_raw) - 1
        else:
            kept_idx.append(len(z_raw) - 1)
    z = z_raw[kept_idx]
    r = r_raw[kept_idx]
    if len(z) < 2 or float(z[-1] - z[0]) <= 1e-8 or np.any(np.diff(z) <= 0):
        raise ValueError('扩口母线轴向坐标必须严格递增')

    if ext_before is not None and ext_after is not None:
        raise ValueError('芯轴只允许从单个小端面直线拉伸')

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

    p_f0 = gp_Pnt(r_start, 0.0, z_f0)
    p_f1 = gp_Pnt(r_end, 0.0, z_f1)

    # 仅 2 点或所有点共线时直接构建解析直线边（圆锥/圆柱），否则拟合光滑 BSpline 曲线
    dz_tot = z_f1 - z_f0
    dr_tot = r_end - r_start
    chord_len = float(np.hypot(dz_tot, dr_tot))
    is_linear = len(z) == 2
    if not is_linear and chord_len > 1e-12:
        perp = np.abs((z - z_f0) * dr_tot - (r - r_start) * dz_tot) / chord_len
        is_linear = float(np.max(perp)) < 1e-7

    if is_linear:
        e_flare = BRepBuilderAPI_MakeEdge(p_f0, p_f1).Edge()
    else:
        arr = TColgp_HArray1OfPnt(1, len(z))
        for i, (zi, ri) in enumerate(zip(z, r), 1):
            arr.SetValue(i, gp_Pnt(float(ri), 0.0, float(zi)))
        interp = GeomAPI_Interpolate(arr, False, 1e-7)
        interp.Perform()
        if not interp.IsDone():
            raise ValueError('扩口段光滑母线插值失败')
        e_flare = BRepBuilderAPI_MakeEdge(interp.Curve()).Edge()

    wire = BRepBuilderAPI_MakeWire()
    if ext_before is not None:
        p_outer_start = gp_Pnt(r_start, 0.0, z_min)
        wire.Add(BRepBuilderAPI_MakeEdge(p_outer_start, p_f0).Edge())
    else:
        p_outer_start = p_f0

    wire.Add(e_flare)

    if ext_after is not None:
        p_outer_end = gp_Pnt(r_end, 0.0, z_max)
        wire.Add(BRepBuilderAPI_MakeEdge(p_f1, p_outer_end).Edge())
    else:
        p_outer_end = p_f1

    p_ax_end = gp_Pnt(0.0, 0.0, z_max)
    p_ax_start = gp_Pnt(0.0, 0.0, z_min)
    wire.Add(BRepBuilderAPI_MakeEdge(p_outer_end, p_ax_end).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_end, p_ax_start).Edge())
    wire.Add(BRepBuilderAPI_MakeEdge(p_ax_start, p_outer_start).Edge())
    if not wire.IsDone():
        raise ValueError('芯轴回转截面线框闭合失败')

    face = BRepBuilderAPI_MakeFace(wire.Wire(), True)
    if not face.IsDone():
        raise ValueError('芯轴回转截面成面失败')
    builder = BRepPrimAPI_MakeRevol(face.Face(), gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)))
    return valid_solid(builder.Shape())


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
