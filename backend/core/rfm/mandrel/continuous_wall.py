"""Fit a connected bore with one periodic wall, preserving the STEP pose."""

from math import cos, pi, sin
import os

import numpy as np
from scipy.interpolate import make_interp_spline
from scipy.spatial import cKDTree

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepLib import BRepLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.Geom import Geom_BSplineSurface
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_HSequenceOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Dir, gp_Lin, gp_Pln, gp_Pnt, gp_Trsf, gp_Vec

from .engine import bounds, make_end_cap, subshapes


# 2026-12-20 fix for 24TK_1324-1 local ripple:
#   section planarity gate -> direct-section retry with tiny plane offsets
#   -> true B-Rep ray rings -> guarded local-quadratic axial regularization.
# Planarity gate tolerance; this is a sampling guard, not a change to CAD tolerances.
SECTION_PLANE_TOL_MM = 5e-4
# Guarded post-fit regularizer (candidate is adopted only if dense probes improve).
LOESS_BANDWIDTH_MM = 1.0
LOESS_MAX_NODE_CHANGE_UM = 1.5
# Exposed after fit_continuous_wall for make_mandrel / audit reports.
LAST_FIT_DIAGNOSTICS = {}


def move(shape, transform):
    return BRepBuilderAPI_Transform(shape, transform, False).Shape()


def to_x(axis):
    transform = gp_Trsf()
    rotation = np.eye(3)[[axis, (axis + 1) % 3, (axis + 2) % 3]]
    transform.SetValues(*np.column_stack((rotation, np.zeros(3))).ravel())
    return transform


def rim_plane(wire, start):
    cap = BRepBuilderAPI_MakeFace(wire, True)
    if cap.IsDone():
        plane = BRepAdaptor_Surface(cap.Face()).Plane()
        normal = np.array(plane.Axis().Direction().Coord())
        if abs(normal[0]) > .25:
            location = np.array(plane.Location().Coord())
            return np.r_[normal @ location / normal[0], -normal[1:] / normal[0]], True
    # Reference slicing plane just inside the nonplanar rim. The endpoint
    # row itself is still sampled on the original three-dimensional rim.
    limit = bounds(wire)
    return np.array([limit[3 if start else 0], 0., 0.]), False


def plane_at(coefficients):
    c, a, b = coefficients
    return gp_Pln(gp_Pnt(c, 0, 0), gp_Dir(1, -a, -b))


def plane_max_deviation(points, coefficients):
    """Max perpendicular distance |x - a*y - b*z - c| / sqrt(1+a^2+b^2), in mm."""
    c, a, b = [float(v) for v in coefficients]
    p = np.asarray(points, dtype=float)
    if p.ndim != 2 or p.shape[1] != 3 or not len(p):
        return float("inf")
    norm = float(np.sqrt(1.0 + a * a + b * b))
    return float(np.max(np.abs(p[:, 0] - a * p[:, 1] - b * p[:, 2] - c)) / norm)


def wire_points(wire):
    points = []
    cursor = BRepTools_WireExplorer(wire)
    while cursor.More():
        edge = cursor.Current()
        cursor.Next()
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        sampled = GCPnts_QuasiUniformDeflection(curve, .0005)
        if sampled.IsDone() and sampled.NbPoints() >= 2:
            segment = [sampled.Value(i).Coord() for i in range(1, sampled.NbPoints() + 1)]
        else:
            start, end = curve.FirstParameter(), curve.LastParameter()
            segment = [curve.Value(float(u)).Coord() for u in np.linspace(start, end, 65)]
        if edge.Orientation() == TopAbs_REVERSED:
            segment.reverse()
        # STEP edges can share a vertex even when their numerical curve
        # endpoints differ within that vertex's stored sewing tolerance.
        first = TopExp.FirstVertex_s(edge, True)
        last = TopExp.LastVertex_s(edge, True)
        if not first.IsNull():
            segment[0] = BRep_Tool.Pnt_s(first).Coord()
        if not last.IsNull():
            segment[-1] = BRep_Tool.Pnt_s(last).Coord()
        points.extend(segment)

    if len(points) < 4:
        raise ValueError("内腔截面缺少完整的封闭边界。")
    points = np.array(points)
    points = points[np.r_[True, np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-8]]
    if len(points) < 4 or np.linalg.norm(points[0] - points[-1]) > .003:
        raise ValueError("内腔截面有开口，无法建立连续侧壁。")
    points[-1] = points[0]
    return points


def section_loop(body, coefficients):
    section = BRepAlgoAPI_Section(body, plane_at(coefficients))
    if not section.IsDone():
        raise ValueError("CAD 内核无法提取内腔截面。")
    edges = TopTools_HSequenceOfShape()
    for edge in subshapes(section.Shape(), TopAbs_EDGE):
        if not BRep_Tool.Degenerated_s(TopoDS.Edge_s(edge)):
            edges.Append(edge)
    for tolerance in (1e-5, .0002, .001):
        wires = TopTools_HSequenceOfShape()
        ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, tolerance, False, wires)
        closed = [TopoDS.Wire_s(wires.Value(i)) for i in range(1, wires.Length() + 1)
                  if BRep_Tool.IsClosed_s(TopoDS.Wire_s(wires.Value(i)))]
        if len(closed) == 1:
            loop = wire_points(closed[0])
            deviation = plane_max_deviation(loop, coefficients)
            if deviation > SECTION_PLANE_TOL_MM:
                raise ValueError(
                    f"截面环不共面：最大偏离设计平面 {deviation * 1000.0:.3f} µm"
                    f"（允许 {SECTION_PLANE_TOL_MM * 1000.0:.2f} µm）"
                )
            return loop
    raise ValueError("内腔截面无法识别为单一闭合轮廓。")


def join_segments(points, tolerance):
    parents = list(range(len(points)))

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for a, b in cKDTree(points).query_pairs(tolerance):
        parents[root(b)] = root(a)
    nodes = [root(i) for i in range(len(points))]
    neighbors = {}
    for a, b in zip(nodes[::2], nodes[1::2]):
        if a != b:
            neighbors.setdefault(a, set()).add(b)
            neighbors.setdefault(b, set()).add(a)
    if not neighbors or any(len(linked) != 2 for linked in neighbors.values()):
        return None
    start = min(neighbors)
    path = [start]
    previous, current = start, min(neighbors[start])
    while current != start:
        path.append(current)
        previous, current = current, next(iter(neighbors[current] - {previous}))
    if len(path) != len(neighbors):
        return None
    return points[[*path, start]]


class SampledSections:
    """Recover a closed cross-section where the CAD section operation stalls."""

    def __init__(self, body):
        BRepMesh_IncrementalMesh(body, .0012, False, .16, True)
        triangles = []
        for shape in subshapes(body, TopAbs_FACE):
            face = TopoDS.Face_s(shape)
            location = TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face, location)
            if mesh is None:
                raise ValueError("无法从内壁恢复闭合轮廓。")
            transform = location.Transformation()
            nodes = np.array([mesh.Node(i).Transformed(transform).Coord() for i in range(1, mesh.NbNodes() + 1)])
            indices = np.array([mesh.Triangle(i).Get() for i in range(1, mesh.NbTriangles() + 1)], dtype=int)
            triangles.append(nodes[indices - 1])
        self.triangles = np.concatenate(triangles)

    def loop(self, coefficients):
        c, a, b = coefficients
        signed = self.triangles @ np.array([1., -a, -b]) - c
        hits = (signed.min(axis=1) < 0) & (signed.max(axis=1) >= 0)
        cut = self.triangles[hits]
        offsets = signed[hits]
        next_offsets = np.roll(offsets, -1, axis=1)
        cross = (offsets < 0) != (next_offsets < 0)
        start = cut[cross]
        stop = np.roll(cut, -1, axis=1)[cross]
        t = offsets[cross] / (offsets[cross] - next_offsets[cross])
        points = start + t[:, None] * (stop - start)
        for tolerance in (.00015, .0007, .002, .005):
            loop = join_segments(points, tolerance)
            if loop is not None:
                return loop
        raise ValueError("离散截面也未能形成唯一闭合轮廓。")


def loop_center(loop):
    a, b = loop[:-1, 1:], loop[1:, 1:]
    cross = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    twice_area = cross.sum()
    if abs(twice_area) < 1e-10:
        raise ValueError("内腔截面面积不足，无法拟合。")
    return ((a + b) * cross[:, None]).sum(axis=0) / (3 * twice_area), twice_area > 0


def polar_ring(loop, directions):
    center, _ = loop_center(loop)
    a = loop[:-1, 1:] - center
    edge = np.diff(loop, axis=0)
    dy, dz = directions[:, 0, None], directions[:, 1, None]
    det = dy * edge[:, 2] - dz * edge[:, 1]
    stable = abs(det) > 1e-12
    det = np.where(stable, det, 1.)
    radii = (a[:, 0] * edge[:, 2] - a[:, 1] * edge[:, 1]) / det
    fractions = (a[:, 0] * dz - a[:, 1] * dy) / det
    hits = stable & (radii > 0) & (fractions >= -1e-8) & (fractions <= 1 + 1e-8)
    lower = np.where(hits, radii, np.inf).min(axis=1)
    upper = np.where(hits, radii, -np.inf).max(axis=1)
    if not np.isfinite(lower).all() or (upper - lower).max() > .01:
        return None
    index = np.where(hits, radii, np.inf).argmin(axis=1)
    return loop[index] + fractions[np.arange(len(index)), index, None] * edge[index]


def arc_ring(loop, count):
    center, counterclockwise = loop_center(loop)
    if not counterclockwise:
        loop = loop[::-1]
    edges = np.diff(loop, axis=0)
    lengths = np.r_[0., np.cumsum(np.linalg.norm(edges, axis=1))]
    transverse = edges[:, 2]
    fraction = np.divide(center[1] - loop[:-1, 2], transverse,
                         out=np.full(len(edges), -1.), where=abs(transverse) > 1e-12)
    hits = (fraction >= 0) & (fraction <= 1)
    lateral = loop[:-1, 1] + fraction * edges[:, 1]
    if hits.any():
        index = np.where(hits, lateral, -np.inf).argmax()
        start = lengths[index] + fraction[index] * (lengths[index + 1] - lengths[index])
    else:
        start = lengths[loop[:-1, 1].argmax()]
    arclengths = (start + lengths[-1] * np.arange(count) / count) % lengths[-1]
    return np.column_stack([np.interp(arclengths, lengths, component) for component in loop.T])


def knots(values):
    unique, counts = np.unique(values, return_counts=True)
    knots_array = TColStd_Array1OfReal(1, len(unique))
    multiplicities = TColStd_Array1OfInteger(1, len(unique))
    for i, (value, count) in enumerate(zip(unique, counts), 1):
        knots_array.SetValue(i, float(value))
        multiplicities.SetValue(i, int(count))
    return knots_array, multiplicities


def periodic_surface(rings, stations):
    repeats = np.concatenate((rings, rings[:, :1]), axis=1)
    circumferential = make_interp_spline(np.linspace(0, 1, repeats.shape[1]),
                                         repeats.swapaxes(0, 1), k=3, bc_type="periodic")
    axial = make_interp_spline(stations, circumferential.c.swapaxes(0, 1), k=3)
    grid = axial.c.swapaxes(0, 1)
    poles = TColgp_Array2OfPnt(1, grid.shape[0], 1, grid.shape[1])
    for i, row in enumerate(grid, 1):
        for j, point in enumerate(row, 1):
            poles.SetValue(i, j, gp_Pnt(*point))
    u, u_mult = knots(circumferential.t)
    v, v_mult = knots(axial.t)
    side = Geom_BSplineSurface(poles, u, v, u_mult, v_mult, 3, 3)
    side.SetUPeriodic()
    return side


def solid_with_caps(side, end_planes, planar):
    maker = BRepBuilderAPI_MakeFace(side, 1e-7)
    if not maker.IsDone():
        raise ValueError("不能从周期曲面建立一张连续侧壁。")
    wall = maker.Face()
    edges = [TopoDS.Edge_s(edge) for edge in subshapes(wall, TopAbs_EDGE)]
    rings = [edge for edge in edges if BRep_Tool.IsClosed_s(edge)]
    if len(rings) != 2:
        raise ValueError("连续侧壁缺少两个可封闭的端缘。")
    rings.sort(key=lambda edge: bounds(edge)[0])
    join = BRepBuilderAPI_Sewing(1e-6)
    join.Add(wall)
    for edge, plane, is_planar in zip(rings, end_planes, planar):
        wire = BRepBuilderAPI_MakeWire(edge).Wire()
        if is_planar:
            cap = BRepBuilderAPI_MakeFace(plane_at(plane), wire, True)
            if not cap.IsDone():
                raise ValueError("不能在原端口平面封闭整面芯轴。")
            join.Add(cap.Face())
        else:
            caps, _ = make_end_cap(0, wire)
            for face in caps:
                join.Add(face)
    join.Perform()
    shell = join.SewedShape()
    if shell.IsNull() or shell.ShapeType() != TopAbs_SHELL or join.NbFreeEdges() or join.NbMultipleEdges():
        raise ValueError("连续侧壁和端盖未组成单一闭合外壳。")
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shell)).Solid()
    if not BRepLib.OrientClosedSolid_s(solid) or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("整面芯轴未通过闭合实体检查。")
    if sum(1 for _ in subshapes(solid, TopAbs_FACE)) != 3:
        raise ValueError("整面芯轴没有形成一张侧壁和两个端盖。")
    return solid


def station_parameters(body, planes):
    lo, hi = planes
    features = set()
    for vertex in subshapes(body, TopAbs_VERTEX):
        x, y, z = BRep_Tool.Pnt_s(TopoDS.Vertex_s(vertex)).Coord()
        start = lo[0] + lo[1] * y + lo[2] * z
        end = hi[0] + hi[1] * y + hi[2] * z
        if end <= start:
            raise ValueError("两端口平面交错，无法沿同一轴向拟合。")
        t = (x - start) / (end - start)
        if .003 < t < .997:
            features.add(round(t, 3))
    dense = [round(t + offset, 6) for t in features for offset in (-.003, -.001, 0., .001, .003)
             if .001 < t + offset < .999]
    values = sorted(set(np.r_[np.linspace(0, 1, 97), .0005, .0015, .003, .006, .994, .997, .9985, .9995, dense]))
    distinct = [0.]
    for t in values[1:-1]:
        if t - distinct[-1] > .00016:
            distinct.append(float(t))
    return [*distinct, 1.]


def _cast_ray_roots(inter, origin, a, b, dy, dz, reach):
    """Intersect a ray along (a*dy+b*dz, dy, dz); nudge slightly if it grazes a seam."""
    line = gp_Lin(origin, gp_Dir(float(a * dy + b * dz), float(dy), float(dz)))
    inter.Perform(line, 0.0, float(reach))
    if inter.IsDone():
        roots = sorted(
            float(inter.WParameter(j))
            for j in range(1, inter.NbPnt() + 1)
            if inter.WParameter(j) > 1e-9
        )
        if roots:
            return roots, False
    # Seam-grazing retry (e.g. theta=180 deg symmetry split on half-shells).
    nudged = []
    for delta in (1e-5, -1e-5):
        cd, sd = cos(delta), sin(delta)
        dy2 = float(dy * cd - dz * sd)
        dz2 = float(dy * sd + dz * cd)
        nline = gp_Lin(origin, gp_Dir(float(a * dy2 + b * dz2), dy2, dz2))
        inter.Perform(nline, 0.0, float(reach))
        if inter.IsDone():
            roots2 = sorted(
                float(inter.WParameter(j))
                for j in range(1, inter.NbPnt() + 1)
                if inter.WParameter(j) > 1e-9
            )
            if roots2:
                nudged.append(min(roots2))
    if len(nudged) == 2:
        return [0.5 * (nudged[0] + nudged[1])], True
    if len(nudged) == 1:
        return [nudged[0]], True
    return [], False


def _ray_rings(body, loops, retained, planes, directions, *, pool=None, bore_brep_path=None):
    """Reconstruct interior rings by real B-Rep ray intersection.

    Polygon-chord ray hits (polar_ring) are kept only for the two end rims,
    where they are the original 3-D rim curves. Every interior station is
    measured by intersecting the actual inner-wall B-Rep from the station's
    area centroid. If any rim or interior section is non-star-shaped (concave
    or multi-hit), the entire tube consistently falls back to arc_ring so end
    and interior parameterizations never twist against each other.
    """
    low, high = np.asarray(planes[0], dtype=float), np.asarray(planes[1], dtype=float)
    centers = np.array([loop_center(loop)[0] for loop in loops], dtype=float)
    limits = bounds(body)
    reach = float(max(500.0, 2.0 * max(limits[i + 3] - limits[i] for i in range(3))))
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(body, 1e-7)
    rings = [None] * len(loops)
    ray_hits = 0
    ray_missing = 0
    seam_nudge_hits = 0
    multi_hit_rays = 0
    non_star_shaped = False
    last = len(loops) - 1

    interior_tasks = []
    for idx, (t, loop) in enumerate(zip(retained, loops)):
        if idx in (0, last):
            ring = polar_ring(loop, directions)
            if ring is None:
                non_star_shaped = True
                ring = arc_ring(loop, len(directions))
            rings[idx] = np.asarray(ring, dtype=float).copy()
        else:
            interior_tasks.append((idx, float(t), loop, float(centers[idx, 0]), float(centers[idx, 1])))

    used_parallel = False
    if pool is not None and getattr(pool, "enabled", False) and interior_tasks:
        try:
            from core.rfm.shaping_parallel import _worker_mandrel_ray_rings, dump_brep_file

            bpath = bore_brep_path or pool.temp_path("mandrel_bore_local.binbrep")
            if not bore_brep_path:
                dump_brep_file(body, bpath)
            futures = pool.submit_chunked(
                _worker_mandrel_ray_rings,
                (bpath, low, high, reach, directions),
                interior_tasks,
                multiplier=2,
            )
            for fut in futures:
                for item in fut.result():
                    rings[item["idx"]] = item["ring"]
                    ray_hits += item["ray_hits"]
                    ray_missing += item["ray_missing"]
                    seam_nudge_hits += item["seam_nudge_hits"]
                    multi_hit_rays += item["multi_hit_rays"]
                    if item["non_star_shaped"]:
                        non_star_shaped = True
            used_parallel = all(r is not None for r in rings)
        except Exception as exc:  # noqa: BLE001
            pool.disable(f"芯轴射线求交并行失败：{exc}")
            used_parallel = False
            ray_hits = ray_missing = seam_nudge_hits = multi_hit_rays = 0

    if not used_parallel:
        for idx, t, loop, cy, cz in interior_tasks:
            c0, a, b = (1.0 - t) * low + t * high
            x0 = float(c0 + a * cy + b * cz)
            origin = gp_Pnt(x0, cy, cz)
            ring = np.empty((len(directions), 3), dtype=float)
            fallback = None
            checked_star = False
            for k, (dy, dz) in enumerate(directions):
                roots, used_nudge = _cast_ray_roots(inter, origin, a, b, float(dy), float(dz), reach)
                if roots:
                    if used_nudge:
                        seam_nudge_hits += 1
                    if len(roots) >= 2 and (max(roots) - min(roots)) > 0.5:
                        multi_hit_rays += 1
                        if not checked_star:
                            checked_star = True
                            if polar_ring(loop, directions) is None:
                                non_star_shaped = True
                    d = min(roots)
                    direction = gp_Dir(float(a * dy + b * dz), float(dy), float(dz))
                    vx, vy, vz = direction.Coord()
                    ring[k] = (x0 + d * vx, cy + d * vy, cz + d * vz)
                    ray_hits += 1
                else:
                    if fallback is None:
                        fallback = polar_ring(loop, directions)
                        if fallback is None:
                            non_star_shaped = True
                            fallback = arc_ring(loop, len(directions))
                    ring[k] = fallback[k]
                    ray_missing += 1
            rings[idx] = ring

    fallback_to_arc = bool(non_star_shaped)
    if fallback_to_arc:
        rings = [np.asarray(arc_ring(loop, len(directions)), dtype=float).copy() for loop in loops]
    stats = {
        "method": "arc_ring_fallback_for_non_star_section" if fallback_to_arc else "true_BRep_ray_intersection_for_interior_rings",
        "interior_stations": max(0, len(loops) - 2),
        "directions_per_station": len(directions),
        "ray_hits": ray_hits,
        "ray_missing": ray_missing,
        "seam_nudge_hits": seam_nudge_hits,
        "multi_hit_rays": multi_hit_rays,
        "reach_mm": reach,
        "fallback_to_arc_ring": fallback_to_arc,
        "rim_stations_kept_from_original_rim_wire": 2,
    }
    return rings, centers, inter, stats, reach


def _set_station_x(rings, retained, planes, planar):
    """Put interior and planar-rim rings' x back on their slicing plane (x = c + a*y + b*z)."""
    low, high = np.asarray(planes[0], dtype=float), np.asarray(planes[1], dtype=float)
    out = [np.asarray(r, dtype=float).copy() for r in rings]
    last = len(retained) - 1
    for idx, t in enumerate(retained):
        if idx not in (0, last) or planar[0 if idx == 0 else 1]:
            c0, a, b = (1.0 - t) * low + t * high
            out[idx][:, 0] = c0 + a * out[idx][:, 1] + b * out[idx][:, 2]
    return np.asarray(out, dtype=float)


def _loess_regularize(rings, xstations, bandwidth=LOESS_BANDWIDTH_MM):
    """Local quadratic weighted regression along x, y/z coordinates only.

    Dense feature stations and steep flare curvature make a plain Gaussian
    average biased. A local quadratic fit preserves constant/linear/quadratic
    axial trend and only damps very short wavelength residual jitter. End
    rings are strictly unchanged so caps/sewing stay untouched.
    """
    base = np.asarray(rings, dtype=float)
    n = len(base)
    out = base.copy()
    if n < 7 or bandwidth <= 0:
        return out, {"applied": False, "reason": "too few stations or zero bandwidth"}
    values = base[:, :, 1:].reshape(n, -1)
    smoothed = np.empty_like(values)
    for i, xx in enumerate(xstations):
        dx = xstations - xx
        w = np.exp(-0.75 * (dx / float(bandwidth)) ** 2)
        design = np.column_stack((np.ones(n), dx, dx * dx))
        atw = design.T * w
        normal = atw @ design + np.eye(3) * 1e-12
        smoothed[i] = np.linalg.solve(normal, atw @ values)[0]
    out[:, :, 1:] = smoothed.reshape(n, base.shape[1], 2)
    out[0] = base[0]
    out[-1] = base[-1]
    delta_um = np.linalg.norm(out[:, :, 1:] - base[:, :, 1:], axis=2) * 1000.0
    stats = {
        "method": "local_quadratic_LOESS_on_axial_rings",
        "bandwidth_mm": float(bandwidth),
        "node_change_rms_um": float(np.sqrt(np.mean(delta_um ** 2))),
        "node_change_max_um": float(np.max(delta_um)),
        "endpoints_unchanged": True,
    }
    return out, stats


def _guard_validation_t(retained, planes):
    """Dense axial probes around the densest station cluster (feature region)."""
    length = float(np.asarray(planes[1])[0] - np.asarray(planes[0])[0])
    x = np.asarray(retained, dtype=float) * length
    gaps = np.diff(x)
    positive = gaps[gaps > 1e-9]
    typical = float(np.median(positive)) if len(positive) else 0.0
    threshold = min(2.0, 0.35 * typical) if typical > 0 else 0.0
    dense = np.where(gaps < threshold)[0] if threshold > 0 else np.array([], dtype=int)
    # End stations are intentionally refined too; the guarded regularizer is
    # only for interior feature clusters, so ignore gaps touching the ends.
    if len(dense):
        dense = np.array([i for i in dense if 4 <= i <= len(gaps) - 5], dtype=int)
    if len(dense):
        # Several pipe types have multiple interior feature clusters. Probing
        # from the first to the last would cover almost the whole pipe and is
        # needlessly expensive, so guard the single most densely sampled
        # interior cluster (smallest station gap).
        runs = []
        run = [int(dense[0])]
        for idx in dense[1:]:
            if int(idx) == run[-1] + 1:
                run.append(int(idx))
            else:
                runs.append(run)
                run = [int(idx)]
        runs.append(run)
        best = min(runs, key=lambda rr: min(float(gaps[i]) for i in rr))
        station_ids = list(range(best[0], best[-1] + 2))
        lo = float(x[min(station_ids)] - 4.0)
        hi = float(x[max(station_ids)] + 6.0)
        xs = np.arange(lo, hi + 1e-9, 0.25)
        info = {"mode": "around_densest_interior_station_cluster", "dense_station_indices": station_ids,
                "dense_cluster_count": len(runs), "chosen_cluster_min_gap_mm": float(min(gaps[i] for i in best)),
                "x_range_mm": [float(xs[0]), float(xs[-1])], "step_mm": 0.25}
    else:
        xs = np.linspace(float(x[2]), float(x[-3]), 161)
        info = {"mode": "uniform_interior", "x_range_mm": [float(xs[0]), float(xs[-1])], "step_mm": float(xs[1] - xs[0])}
    return np.asarray(xs) / length, info


def _radial_error_matrix(surface, retained, centers, inter, planes, directions, t_values, reach=500.0):
    """Radial error (µm) of a candidate spline against actual inner-wall B-Rep."""
    low, high = np.asarray(planes[0], dtype=float), np.asarray(planes[1], dtype=float)
    t_arr = np.asarray(retained, dtype=float)
    u_values = np.arange(len(directions), dtype=float) / float(len(directions))
    errors = np.empty((len(t_values), len(directions)), dtype=float)
    for row, t in enumerate(t_values):
        cy = float(np.interp(t, t_arr, centers[:, 0]))
        cz = float(np.interp(t, t_arr, centers[:, 1]))
        c0, a, b = (1.0 - t) * low + t * high
        x0 = float(c0 + a * cy + b * cz)
        origin = gp_Pnt(x0, cy, cz)
        for k, (dy, dz) in enumerate(directions):
            roots, _ = _cast_ray_roots(inter, origin, a, b, float(dy), float(dz), reach)
            if not roots:
                errors[row, k] = np.nan
                continue
            actual_r = min(roots)
            q = surface.Value(float(u_values[k]), float(t))
            final_r = float(np.linalg.norm((q.X() - x0, q.Y() - cy, q.Z() - cz)))
            errors[row, k] = (final_r - actual_r) * 1000.0
    return errors


def _check_surface_regularity(surface, n_v=240, n_u=96):
    """Detect zero/degenerate Jacobian or normal flips (surface folds) via D1."""
    u1, u2, v1, v2 = surface.Bounds()
    vs = np.linspace(v1, v2, int(n_v))
    us = np.linspace(u1, u2, int(n_u), endpoint=False)
    normals = np.empty((len(vs), len(us), 3), dtype=float)
    jacs = np.empty((len(vs), len(us)), dtype=float)
    p = gp_Pnt()
    du = gp_Vec()
    dv = gp_Vec()
    for iv, v in enumerate(vs):
        fv = float(v)
        for iu, u in enumerate(us):
            surface.D1(float(u), fv, p, du, dv)
            n = du.Crossed(dv)
            mag = float(n.Magnitude())
            jacs[iv, iu] = mag
            if mag > 1e-12:
                normals[iv, iu] = (n.X() / mag, n.Y() / mag, n.Z() / mag)
            else:
                normals[iv, iu] = (0.0, 0.0, 0.0)
    min_jac = float(np.min(jacs))
    dot_v = np.sum(normals[:-1] * normals[1:], axis=2)
    min_dot_v = float(np.min(dot_v))
    iv_v = int(np.unravel_index(np.argmin(dot_v), dot_v.shape)[0])
    normals_wrap = np.concatenate((normals, normals[:, :1]), axis=1)
    dot_u = np.sum(normals_wrap[:, :-1] * normals_wrap[:, 1:], axis=2)
    min_dot_u = float(np.min(dot_u))
    iv_u = int(np.unravel_index(np.argmin(dot_u), dot_u.shape)[0])
    worst_v = float(vs[iv_v]) if min_dot_v <= min_dot_u else float(vs[iv_u])
    ok = bool(min_jac > 1e-10 and min_dot_v >= 0.0 and min_dot_u >= 0.0)
    return {
        "ok": ok,
        "min_dot_v": min_dot_v,
        "min_dot_u": min_dot_u,
        "min_jacobian": min_jac,
        "worst_v": worst_v,
        "worst_v_dot_v": float(vs[iv_v]),
        "worst_v_dot_u": float(vs[iv_u]),
        "grid": [int(n_v), int(n_u)],
    }


def _error_metrics(err, patch_k):
    finite = err[np.isfinite(err)]
    patch = err[:, patch_k]
    patch = patch[np.isfinite(patch)]
    return {
        "max_abs_um": float(np.max(np.abs(finite))),
        "rms_um": float(np.sqrt(np.mean(finite ** 2))),
        "peak_to_peak_um": float(np.max(finite) - np.min(finite)),
        "critical_k_patch": int(patch_k),
        "critical_patch_max_abs_um": float(np.max(np.abs(patch))),
        "critical_patch_peak_to_peak_um": float(np.max(patch) - np.min(patch)),
        "nan_count": int(np.sum(~np.isfinite(err))),
    }


_SLICE_OFFSETS = (0., 1e-6, -1e-6, 1e-5, -1e-5, .00005, -.00005)


def fit_continuous_wall_submit_slices(pool, bore_brep_path, low, high, stations):
    """提前向共享进程池异步提交芯轴 Stage 1 全部内站切片任务。"""
    from core.rfm.shaping_parallel import _worker_mandrel_slices

    interior_tasks = [
        (index, float(station))
        for index, station in enumerate(stations)
        if station not in (0., 1.)
    ]
    if not interior_tasks:
        return []
    length_axis = float(np.asarray(high)[0] - np.asarray(low)[0])
    return pool.submit_chunked(
        _worker_mandrel_slices,
        (bore_brep_path, np.asarray(low, dtype=float), np.asarray(high, dtype=float), length_axis, _SLICE_OFFSETS),
        interior_tasks,
        multiplier=2,
    )


def fit_continuous_wall(body, end_wires, axis, progress, *, pool=None, pre_submitted_slices=None):
    if pre_submitted_slices is not None:
        local = pre_submitted_slices["local"]
        motion = pre_submitted_slices["motion"]
        rims = pre_submitted_slices["rims"]
        planes = pre_submitted_slices["planes"]
        planar = pre_submitted_slices["planar"]
        low, high = planes
        stations = pre_submitted_slices["stations"]
        bore_brep_path = pre_submitted_slices.get("bore_brep_path")
        submitted_futures = pre_submitted_slices.get("futures")
    else:
        motion = to_x(axis)
        local = move(body, motion)
        rims = sorted((TopoDS.Wire_s(move(wire, motion)) for wire in end_wires), key=lambda rim: bounds(rim)[0])
        low, is_low_planar = rim_plane(rims[0], True)
        high, is_high_planar = rim_plane(rims[1], False)
        planes, planar = (low, high), (is_low_planar, is_high_planar)
        stations = station_parameters(local, planes)
        bore_brep_path = None
        submitted_futures = None

    requested_station_count = len(stations)
    offsets = _SLICE_OFFSETS
    retained, loops = [], []
    sampled = None
    section_events = []
    accepted_retries = []
    sampled_fallbacks = []
    length_axis = float(high[0] - low[0])

    # Stage 1: 并行切片（优先复用交错阶段提前提交的 futures）
    parallel_results = None
    if pool is not None and getattr(pool, "enabled", False):
        try:
            from core.rfm.shaping_parallel import dump_brep_file

            if submitted_futures is None:
                bore_brep_path = bore_brep_path or pool.temp_path("mandrel_bore_local.binbrep")
                dump_brep_file(local, bore_brep_path)
                progress(f"正在并行重建单张连续侧壁（{len(stations) - 2} 个内站，{pool.workers} 进程）…")
                submitted_futures = fit_continuous_wall_submit_slices(
                    pool, bore_brep_path, low, high, stations
                )
            by_idx = {}
            for fut in submitted_futures:
                for item in fut.result():
                    by_idx[int(item["index"])] = item
            parallel_results = by_idx
        except Exception as exc:  # noqa: BLE001
            pool.disable(f"芯轴切片并行失败：{exc}")
            parallel_results = None

    for index, station in enumerate(stations):
        if station in (0., 1.):
            retained.append(station)
            loops.append(wire_points(rims[int(station)]))
            continue
        if parallel_results is not None and index in parallel_results:
            item = parallel_results[index]
            section_events.extend(item["events"])
            if item["accepted"]:
                retained.append(item["t"])
                loops.append(item["loop"])
                if item["retry"] is not None:
                    accepted_retries.append(item["retry"])
                if item["sampled_fallback"] is not None:
                    sampled_fallbacks.append(item["sampled_fallback"])
                continue
            if station - retained[-1] > .012:
                raise ValueError(f"内腔在轴向 {station:.1%} 附近无法形成可连续对应的截面。")
            continue

        if index % 20 == 0:
            progress(f"正在重建单张连续侧壁（{index + 1}/{len(stations)} 个截面）…")
        # Stage 1: planarity-gated direct section, with existing tiny offsets.
        accepted = None
        for offset in offsets:
            t = station + offset
            coefficients = (1 - t) * low + t * high
            try:
                loop = section_loop(local, coefficients)
            except ValueError as exc:
                section_events.append({
                    "station_index": int(index), "requested_t": float(station),
                    "offset": float(offset), "tried_t": float(t), "reason": str(exc),
                })
                continue
            accepted = (t, loop, offset)
            break
        if accepted is not None:
            t, loop, offset = accepted
            retained.append(t)
            loops.append(loop)
            if offset != 0.:
                accepted_retries.append({
                    "station_index": int(index), "requested_t": float(station),
                    "accepted_t": float(t), "offset_t": float(offset),
                    "plane_shift_mm": float(offset * length_axis),
                })
            continue

        # Stage 1 fallback: only after every direct offset fails, use mesh sections.
        if sampled is None:
            sampled = SampledSections(local)
        accepted = None
        for offset in offsets:
            t = station + offset
            coefficients = (1 - t) * low + t * high
            try:
                loop = sampled.loop(coefficients)
                deviation = plane_max_deviation(loop, coefficients)
                if deviation > SECTION_PLANE_TOL_MM:
                    raise ValueError(f"采样回退截面环仍不共面（{deviation * 1000:.2f} µm）")
            except ValueError:
                continue
            accepted = (t, loop, offset)
            break
        if accepted is not None:
            t, loop, offset = accepted
            retained.append(t)
            loops.append(loop)
            sampled_fallbacks.append({
                "station_index": int(index), "requested_t": float(station),
                "accepted_t": float(t), "offset_t": float(offset),
            })
            continue
        if station - retained[-1] > .012:
            raise ValueError(f"内腔在轴向 {station:.1%} 附近无法形成可连续对应的截面。")

    directions = np.linspace(0, 2 * pi, 384, endpoint=False)
    directions = np.column_stack((np.cos(directions), np.sin(directions)))
    # Stage 2: real B-Rep ray rings for every interior station (with seam nudge
    # and consistent full-tube arc_ring fallback for non-star-shaped sections).
    ray_rings_raw, centers, inter, ray_stats, reach = _ray_rings(
        local, loops, retained, planes, directions, pool=pool, bore_brep_path=bore_brep_path
    )

    def placed(rows, stations_seq):
        return _set_station_x(rows, stations_seq, planes, planar)

    base_rings = placed(ray_rings_raw, retained)
    base_wall = periodic_surface(base_rings, retained)

    # Stage 3: guarded local-quadratic regularization. Check the cheap node
    # displacement bound first so pipes exceeding the limit skip dense probes.
    fallback_to_arc = bool(ray_stats.get("fallback_to_arc_ring"))
    probe_t = np.array([], dtype=float)
    probe_info = None
    base_metrics = None
    candidate_wall = None
    candidate_metrics = None
    critical_k = None
    if fallback_to_arc:
        reg_stats = {"applied": False, "reason": "skipped because full-tube arc_ring fallback was used"}
        node_ok = False
        guard_checks = {
            "finite_both": False,
            "max_abs_improved": False,
            "rms_improved": False,
            "critical_patch_peak_to_peak_improved": False,
            "critical_patch_max_abs_improved": False,
            "node_change_within_limit": False,
        }
        smoothing_accepted = False
        wall = base_wall
        guard_reason = "candidate skipped: arc_ring fallback used; kept unsmoothed arc-ring result"
    else:
        smoothed_raw, reg_stats = _loess_regularize(ray_rings_raw, np.asarray(retained) * length_axis, LOESS_BANDWIDTH_MM)
        node_ok = reg_stats.get("node_change_max_um", float("inf")) <= LOESS_MAX_NODE_CHANGE_UM
        if not node_ok:
            guard_checks = {
                "finite_both": False,
                "max_abs_improved": False,
                "rms_improved": False,
                "critical_patch_peak_to_peak_improved": False,
                "critical_patch_max_abs_improved": False,
                "node_change_within_limit": False,
            }
            smoothing_accepted = False
            wall = base_wall
            guard_reason = (f"candidate skipped before dense probes: node_change_max_um={reg_stats.get('node_change_max_um'):.4f} "
                            f"exceeds limit {LOESS_MAX_NODE_CHANGE_UM} um; kept unsmoothed ray-ring result")
        else:
            progress("正在对修复后芯轴做密集射线守门核验…")
            probe_t, probe_info = _guard_validation_t(retained, planes)
            base_err = _radial_error_matrix(base_wall, retained, centers, inter, planes, directions, probe_t, reach=reach)
            col_scores = np.where(np.any(np.isfinite(base_err), axis=0), np.nanmax(np.abs(base_err), axis=0), -1.0)
            critical_k = int(np.argmax(col_scores))
            base_metrics = _error_metrics(base_err, critical_k)
            smoothed_rings = placed(smoothed_raw, retained)
            candidate_wall = periodic_surface(smoothed_rings, retained)
            candidate_err = _radial_error_matrix(candidate_wall, retained, centers, inter, planes, directions, probe_t, reach=reach)
            candidate_metrics = _error_metrics(candidate_err, critical_k)
            guard_checks = {
                "finite_both": base_metrics["nan_count"] == 0 and candidate_metrics["nan_count"] == 0,
                "max_abs_improved": candidate_metrics["max_abs_um"] < base_metrics["max_abs_um"],
                "rms_improved": candidate_metrics["rms_um"] < base_metrics["rms_um"],
                "critical_patch_peak_to_peak_improved": candidate_metrics["critical_patch_peak_to_peak_um"] < base_metrics["critical_patch_peak_to_peak_um"],
                "critical_patch_max_abs_improved": candidate_metrics["critical_patch_max_abs_um"] < base_metrics["critical_patch_max_abs_um"],
                "node_change_within_limit": True,
            }
            smoothing_accepted = bool(all(guard_checks.values()) and candidate_wall is not None)
            if smoothing_accepted:
                wall = candidate_wall
                guard_reason = "candidate strictly reduced dense-ray errors and node perturbation stayed within limit"
            else:
                wall = base_wall
                guard_reason = "candidate rejected; kept unsmoothed ray-ring result: " + ", ".join(k for k, v in guard_checks.items() if not v)

    # Stage 4: surface regularity check (detect normal flips / folds).
    # Automatically prune dense stations near the worst flip (up to 2 rounds);
    # hard-fail if the surface still folds.
    regularity = _check_surface_regularity(wall)
    prune_rounds = []
    if not regularity["ok"]:
        work_retained = list(retained)
        work_rings = [r.copy() for r in base_rings]
        work_loops = list(loops)
        for round_idx in range(1, 3):
            worst_v = regularity["worst_v"]
            candidates = []
            for idx in range(1, len(work_retained) - 1):
                t_val = float(work_retained[idx])
                if abs(t_val - worst_v) <= 0.012:
                    min_gap = min(t_val - work_retained[idx - 1], work_retained[idx + 1] - t_val)
                    if min_gap < 0.004:
                        candidates.append((abs(t_val - worst_v), idx, t_val))
            candidates.sort()
            drop = set()
            for _, idx, _ in candidates:
                if idx in drop:
                    continue
                left = idx - 1
                while left in drop and left > 0:
                    left -= 1
                right = idx + 1
                while right in drop and right < len(work_retained) - 1:
                    right += 1
                if work_retained[right] - work_retained[left] <= 0.015:
                    drop.add(idx)
            if not drop:
                break
            dropped_t = [float(work_retained[i]) for i in sorted(drop)]
            work_retained = [t for i, t in enumerate(work_retained) if i not in drop]
            work_rings = [r for i, r in enumerate(work_rings) if i not in drop]
            work_loops = [lp for i, lp in enumerate(work_loops) if i not in drop]
            wall = periodic_surface(np.asarray(work_rings, dtype=float), work_retained)
            smoothing_accepted = False
            regularity = _check_surface_regularity(wall)
            prune_rounds.append({
                "round": round_idx,
                "dropped_t": dropped_t,
                "after_ok": regularity["ok"],
                "after_min_dot_v": regularity["min_dot_v"],
                "after_min_dot_u": regularity["min_dot_u"],
            })
            if regularity["ok"]:
                retained = work_retained
                loops = work_loops
                break
        if not regularity["ok"]:
            raise ValueError(
                f"连续侧壁在轴向 v={regularity['worst_v']:.4f} 附近检测到曲面翻折或自交"
                f"（min_dot_v={regularity['min_dot_v']:.3f}, min_dot_u={regularity['min_dot_u']:.3f}），已中止导出。"
            )
    regularity["prune_rounds"] = prune_rounds

    solid = solid_with_caps(wall, planes, planar)
    diagnostics = {
        "repair_version": "continuous_wall_v2_2026-12-23",
        "section_gate": {
            "plane_tolerance_um": SECTION_PLANE_TOL_MM * 1000.0,
            "requested_station_count": int(requested_station_count),
            "retained_station_count": len(retained),
            "failed_offset_attempts": section_events,
            "accepted_direct_retries": accepted_retries,
            "sampled_mesh_fallbacks": sampled_fallbacks,
        },
        "ray_rings": ray_stats,
        "regularization": {
            **reg_stats,
            "max_node_change_limit_um": LOESS_MAX_NODE_CHANGE_UM,
            "accepted": smoothing_accepted,
            "guard_reason": guard_reason,
            "guard_checks": guard_checks,
            "guard_validation": probe_info,
            "guard_t_count": int(len(probe_t)),
            "guard_directions": len(directions),
            "critical_k": critical_k,
            "baseline_metrics": base_metrics,
            "candidate_metrics": candidate_metrics,
        },
        "surface_regularity": regularity,
        "adopted": {
            "used_planarity_retry": bool(accepted_retries),
            "used_true_ray_rings": not fallback_to_arc,
            "used_arc_ring_fallback": fallback_to_arc,
            "used_smoothed_rings": smoothing_accepted,
            "used_fold_prune_retry": bool(prune_rounds),
        },
        "retained_stations": [float(t) for t in retained],
    }
    LAST_FIT_DIAGNOSTICS.clear()
    LAST_FIT_DIAGNOSTICS.update(diagnostics)
    return move(solid, motion.Inverted()), local, motion, planes, retained, loops


def verify_fit(body, fit, progress, *, pool=None, bore_brep_path=None):
    _, source, motion, (low, high), stations, loops = fit
    rebuilt = move(body, motion)
    limits = bounds(source)
    reach = 2 * max(limits[i + 3] - limits[i] for i in range(3))
    centers = np.array([loop_center(loop)[0] for loop in loops])
    samples = np.r_[np.linspace(.006, .994, 67), .0005, .0015, .003, .997, .9985, .9995]
    progress("正在测量整面芯轴与原内腔的截面偏差…")

    tasks = [
        (float(t), float(np.interp(t, stations, centers[:, 0])), float(np.interp(t, stations, centers[:, 1])))
        for t in samples
    ]

    if pool is not None and getattr(pool, "enabled", False) and tasks:
        try:
            from core.rfm.shaping_parallel import _worker_mandrel_verify_rays, dump_brep_file

            bpath = bore_brep_path or pool.temp_path("mandrel_bore_local.binbrep")
            if not bore_brep_path or not os.path.isfile(bpath):
                dump_brep_file(source, bpath)
            rpath = pool.temp_path("mandrel_rebuilt_verify.binbrep")
            dump_brep_file(rebuilt, rpath)
            futures = pool.submit_chunked(
                _worker_mandrel_verify_rays,
                (bpath, rpath, np.asarray(low, dtype=float), np.asarray(high, dtype=float), float(reach)),
                tasks,
                multiplier=2,
            )
            errors = []
            mismatches = 0
            for fut in futures:
                chunk_err, chunk_mis = fut.result()
                errors.extend(chunk_err)
                mismatches += int(chunk_mis)
            if not errors:
                raise ValueError("没有获得可核对的内腔截面测点。")
            return {"fit_max_mm": max(abs(value) for value in errors), "fit_max_outward_mm": max(0., max(errors)),
                    "fit_sample_count": len(errors), "fit_unmatched_rays": mismatches}
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001
            pool.disable(f"芯轴偏差核验并行失败：{exc}")

    intersectors = [IntCurvesFace_ShapeIntersector(), IntCurvesFace_ShapeIntersector()]
    for index, shape in zip(intersectors, (source, rebuilt)):
        index.Load(shape, 1e-7)
    errors = []
    mismatches = 0
    for t, y, z in tasks:
        c, a, b = (1 - t) * low + t * high
        origin = gp_Pnt(c + a * y + b * z, y, z)
        for angle in np.linspace(0, 2*pi, 64, endpoint=False) + pi / 64:
            dy, dz = np.cos(angle), np.sin(angle)
            line = gp_Lin(origin, gp_Dir(a * dy + b * dz, dy, dz))
            distances = []
            for intersector in intersectors:
                intersector.Perform(line, 0., reach)
                if not intersector.IsDone():
                    break
                roots = sorted(intersector.WParameter(i) for i in range(1, intersector.NbPnt() + 1))
                distances.append([value for i, value in enumerate(roots) if not i or value - roots[i - 1] > 1e-2])
            if len(distances) != 2 or not distances[0] or len(distances[0]) != len(distances[1]):
                mismatches += 1
                continue
            errors.extend(new - old for old, new in zip(*distances))
    if not errors:
        raise ValueError("没有获得可核对的内腔截面测点。")
    return {"fit_max_mm": max(abs(value) for value in errors), "fit_max_outward_mm": max(0., max(errors)),
            "fit_sample_count": len(errors), "fit_unmatched_rays": mismatches}
