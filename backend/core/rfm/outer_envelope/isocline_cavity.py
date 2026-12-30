"""Construct a periodic cavity wall and follow its zero-draft contours along Y."""

import numpy as np
from scipy.interpolate import make_interp_spline
from scipy.optimize import brentq

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
from OCP.Geom import Geom_BSplineCurve, Geom_BSplineSurface
from OCP.GeomAbs import GeomAbs_BSplineSurface, GeomAbs_Plane
from OCP.TColgp import TColgp_Array1OfPnt, TColgp_Array2OfPnt
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Vec

from .four_face_parting import cut_profile, occ_knots, outer_loop, plane_at, terminal_data
from .tube_diagonal import bounds, subshapes


def sample_ring(loop, count):
    yz = loop[:, 1:]
    if np.sum(yz[:-1, 0] * yz[1:, 1] - yz[:-1, 1] * yz[1:, 0]) < 0:
        loop = loop[::-1]
    # Set the periodic seam on the +Y flank, away from both isoclines.
    height = loop[:, 2] - (loop[:, 2].max() + loop[:, 2].min()) / 2
    cuts = np.flatnonzero((height[:-1] <= 0) & (height[1:] > 0))
    if not len(cuts):
        raise ValueError("截面上找不到稳定的周向起点。")
    edges = np.diff(loop, axis=0)
    lengths = np.r_[0., np.cumsum(np.linalg.norm(edges[:, 1:], axis=1))]
    fraction = -height[cuts] / (height[cuts + 1] - height[cuts])
    best = np.argmax(loop[cuts, 1] + fraction * edges[cuts, 1])
    i = cuts[best]
    start = lengths[i] + fraction[best] * (lengths[i + 1] - lengths[i])
    params = (start + np.arange(count) * (lengths[-1] / count)) % lengths[-1]
    return np.column_stack([np.interp(params, lengths, component) for component in loop.T])


def periodic_wall(grid, stations):
    # Use the measured polygon as the periodic cubic control polygon. Interpolating
    # every chord can add extra extrema near nearly flat shoulders.
    along = make_interp_spline(stations, grid)
    controls = along.c.swapaxes(0, 1)
    poles = TColgp_Array2OfPnt(1, controls.shape[0], 1, controls.shape[1])
    for i, row in enumerate(controls, 1):
        for j, point in enumerate(row, 1):
            poles.SetValue(i, j, gp_Pnt(*point))
    u, mu = occ_knots(np.linspace(0., 1., len(controls) + 1))
    v, mv = occ_knots(along.t)
    return Geom_BSplineSurface(poles, u, v, mu, mv, 3, 3, True, False)


def cap_wall(surface, caps):
    side = BRepBuilderAPI_MakeFace(surface, 1e-7).Face()
    rims = [TopoDS.Edge_s(edge) for edge in subshapes(side, TopAbs_EDGE) if BRep_Tool.IsClosed_s(edge)]
    sewing = BRepBuilderAPI_Sewing(1e-6)
    sewing.Add(side)
    for edge, (plane, _, _) in zip(sorted(rims, key=lambda e: bounds(e)[0]), caps, strict=True):
        wire = BRepBuilderAPI_MakeWire(edge).Wire()
        cap = BRepBuilderAPI_MakeFace(plane_at(plane), wire, True)
        if not cap.IsDone():
            raise ValueError("连续侧壁未能沿原端口平面封闭。")
        sewing.Add(cap.Face())
    sewing.Perform()
    shell = sewing.SewedShape()
    if shell.IsNull() or shell.ShapeType() != TopAbs_SHELL or sewing.NbFreeEdges() or sewing.NbMultipleEdges():
        raise ValueError("连续侧壁与两个端盖未形成闭合壳体。")
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shell)).Solid()
    if not BRepLib.OrientClosedSolid_s(solid) or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("三面型腔未通过实体有效性检查。")
    return solid


def preview_wire(points, stations):
    # Auxiliary interpolation for the HTML preview and comparison only.
    line = make_interp_spline(stations, points)
    poles = TColgp_Array1OfPnt(1, len(line.c))
    for i, point in enumerate(line.c, 1):
        poles.SetValue(i, gp_Pnt(*point))
    spline = Geom_BSplineCurve(poles, *occ_knots(line.t), 3)
    edge = BRepBuilderAPI_MakeEdge(spline).Edge()
    return BRepBuilderAPI_MakeWire(edge).Wire()


def check_branches(surface):
    """Bound the Y normal on every bicubic knot cell, including between samples.

    The unnormalized Y component has bidegree at most (5,5). Bernstein
    coefficients bound its range and first differences bound its U derivative.
    Each half-turn has opposite boundary signs. If every possible zero
    crosses in the same direction, that half has exactly one regular branch.
    """
    from math import comb

    spline = surface.BSpline()
    if (spline.UDegree(), spline.VDegree()) != (3, 3) or spline.IsURational() or spline.IsVRational():
        raise ValueError("等斜度验证要求非有理双三次侧壁。")
    us = np.array([spline.UKnot(i) for i in range(1, spline.NbUKnots() + 1)])
    vs = np.array([spline.VKnot(i) for i in range(1, spline.NbVKnots() + 1)])
    half = (len(us) - 1) // 2
    t = np.arange(6) / 5
    inverse = np.linalg.inv(np.column_stack([comb(5, i) * t**i * (1 - t)**(5-i) for i in range(6)]))
    samples = (us[:-1, None] + np.diff(us)[:, None] * t).ravel()
    p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()

    def normal_y(u, v):
        surface.D1(u, v, p, du, dv)
        return du.Z() * dv.X() - du.X() * dv.Z()

    def monotone_or_clear(c, depth):
        if c.min() > eps or c.max() < -eps or np.max(np.diff(c, axis=0)) < -eps:
            return True
        if not depth:
            return False
        # Split ambiguous patches at their midpoints by de Casteljau.
        axis = depth % 2
        current = c.swapaxes(axis, 0)
        left, right = [current[0]], [current[-1]]
        for _ in range(5):
            current = .5 * (current[1:] + current[:-1])
            left.append(current[0])
            right.append(current[-1])
        return all(monotone_or_clear(np.array(part).swapaxes(axis, 0), depth - 1)
                   for part in (left, right[::-1]))

    for a, b in zip(vs, vs[1:]):
        values = np.array([[normal_y(u, v) for u in samples] for v in a + t * (b - a)])
        coeff = inverse @ values.T.reshape(-1, 6, 6) @ inverse.T
        eps = 1.e-9 * np.max(np.abs(coeff))
        coeff[half:] *= -1
        if coeff[[0, half], 0].min() <= eps or coeff[[half-1, -1], -1].max() >= -eps:
            raise ValueError(f"轴向参数 {a:.5f} 附近等斜度线接近侧壁接缝或半周边界。")
        candidates = (coeff.min(axis=(1, 2)) <= eps) & (coeff.max(axis=(1, 2)) >= -eps)
        for c in coeff[candidates]:
            if not monotone_or_clear(c, 12):
                raise ValueError(f"轴向参数 {a:.5f} 至 {b:.5f} 之间无法排除局部零斜度分支或相切。")
    return float(us[half])


def trace_isoclines(solid):
    """Check both branches on the actual imported side, including the two rims."""
    faces = [TopoDS.Face_s(face) for face in subshapes(solid, TopAbs_FACE)]
    walls = [face for face in faces if BRepAdaptor_Surface(face).GetType() == GeomAbs_BSplineSurface]
    if len(faces) != 3 or len(walls) != 1 or sum(
            BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane for face in faces) != 2:
        raise ValueError("三面型腔需要一张连续侧壁和两个平面端盖。")
    wall = walls[0]
    surface = BRepAdaptor_Surface(wall)
    spline = surface.BSpline()
    if not surface.IsUPeriodic() or not spline.IsCNu(2) or not spline.IsCNv(2):
        raise ValueError("回读侧壁未达到周向周期闭合及二阶连续要求。")
    u0, u1, v0, v1 = BRepTools.UVBounds_s(wall)
    mid = check_branches(surface)
    knots = [spline.VKnot(i) for i in range(1, spline.NbVKnots() + 1)]
    levels = np.unique([v0, v1] + [a + (b - a) * k / 4 for a, b in zip(knots, knots[1:])
                                     for k in range(4) if v0 <= a < b <= v1])
    point, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
    paths = [[], []]
    max_angle = 0.
    for v in levels:
        def slope(u):
            surface.D1(u, v, point, du, dv)
            return du.Z() * dv.X() - du.X() * dv.Z()

        for path, (lo, hi) in zip(paths, ((u0, mid), (mid, u1))):
            root = brentq(slope, lo, hi, xtol=1.e-13)
            residual = abs(slope(root))
            scale = du.Crossed(dv).Magnitude()
            if scale < 1.e-9 or dv.X() <= 0:
                raise ValueError("等斜度曲线附近有退化或轴向反折的侧壁。")
            max_angle = max(max_angle, float(np.degrees(np.arcsin(min(1., residual / scale)))))
            path.append(point.Coord())
    if max_angle > 1.e-5:
        raise ValueError("回读的等斜度曲线未通过 0° 法向校验。")
    wires = [preview_wire(path, levels) for path in paths]
    return wires, {"isocline_station_count": len(levels), "isocline_max_angle_deg": max_angle,
                   "isocline_cell_count": (spline.NbUKnots() - 1) * (spline.NbVKnots() - 1)}


def build_cavity(solid, progress=None, *, pool=None, env_brep_path=None):
    caps = terminal_data(solid)
    left, right = [cap[0] for cap in caps]
    ends = np.array([.0005, .0015, .003, .006, .01, .014, .02, .024, .029, .035, .04, .046,
                     .052, .058, .067, .076, .085, .095])
    stations = np.unique(np.r_[np.linspace(0., 1., 97), ends, 1 - ends])
    rings = [None] * len(stations)

    interior_tasks = []
    for i, t in enumerate(stations):
        plane = (1 - t) * left + t * right
        if t in (0., 1.):
            profile = outer_loop(caps[int(t)][1], .00012)
            ring = sample_ring(profile, 384)
            ring[:, 0] = plane[0] + ring[:, 1:] @ plane[1:]
            rings[i] = ring
        else:
            interior_tasks.append((i, plane))

    used_parallel = False
    if pool is not None and getattr(pool, "enabled", False) and interior_tasks:
        try:
            from core.rfm.shaping_parallel import _worker_outer_slices, dump_brep_file

            brep_path = env_brep_path or pool.temp_path("outer_envelope.binbrep")
            if not env_brep_path:
                dump_brep_file(solid, brep_path)
            if progress is not None:
                progress(f"正在并行沿原外壁构造三面型腔（{len(interior_tasks)} 个内站，{pool.workers} 进程）…")
            futures = pool.submit_chunked(
                _worker_outer_slices,
                (brep_path,),
                interior_tasks,
                multiplier=2,
            )
            done = 0
            for fut in futures:
                chunk_out = fut.result()
                for idx, ring in chunk_out:
                    rings[idx] = ring
                    done += 1
                if progress is not None:
                    progress(f"正在沿原外壁构造三面型腔（{done + 2}/{len(stations)} 个截面）…")
            used_parallel = all(r is not None for r in rings)
        except Exception as exc:  # noqa: BLE001 - 并行异常自动回退串行
            pool.disable(f"外径切片并行失败：{exc}")
            used_parallel = False

    if not used_parallel:
        for seq, (i, plane) in enumerate(interior_tasks):
            if rings[i] is not None:
                continue
            if seq % 12 == 0 and progress is not None:
                progress(f"正在沿原外壁构造三面型腔（{i + 1}/{len(stations)} 个截面）…")
            profile = cut_profile(solid, plane, .00012)
            ring = sample_ring(profile, 384)
            ring[:, 0] = plane[0] + ring[:, 1:] @ plane[1:]
            rings[i] = ring

    return cap_wall(periodic_wall(np.array(rings), stations), caps)
