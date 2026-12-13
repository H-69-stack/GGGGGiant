"""Fit a connected bore with one periodic wall, preserving the STEP pose."""

from math import pi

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
from OCP.gp import gp_Dir, gp_Lin, gp_Pln, gp_Pnt, gp_Trsf

from .engine import bounds, make_end_cap, subshapes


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
            return wire_points(closed[0])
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


def fit_continuous_wall(body, end_wires, axis, progress):
    motion = to_x(axis)
    local = move(body, motion)
    rims = sorted((TopoDS.Wire_s(move(wire, motion)) for wire in end_wires), key=lambda rim: bounds(rim)[0])
    low, is_low_planar = rim_plane(rims[0], True)
    high, is_high_planar = rim_plane(rims[1], False)
    planes, planar = (low, high), (is_low_planar, is_high_planar)
    stations = station_parameters(local, planes)
    retained, loops = [], []
    sampled = None
    for index, station in enumerate(stations):
        if index % 20 == 0:
            progress(f"正在重建单张连续侧壁（{index + 1}/{len(stations)} 个截面）…")
        if station in (0., 1.):
            retained.append(station)
            loops.append(wire_points(rims[int(station)]))
            continue
        for offset in (0., 1e-6, -1e-6, 1e-5, -1e-5, .00005, -.00005):
            t = station + offset
            coefficients = (1 - t) * low + t * high
            try:
                loop = section_loop(local, coefficients)
            except ValueError:
                if sampled is None:
                    sampled = SampledSections(local)
                try:
                    loop = sampled.loop(coefficients)
                except ValueError:
                    continue
            retained.append(t)
            loops.append(loop)
            break
        else:
            if station - retained[-1] > .012:
                raise ValueError(f"内腔在轴向 {station:.1%} 附近无法形成可连续对应的截面。")

    directions = np.linspace(0, 2 * pi, 384, endpoint=False)
    directions = np.column_stack((np.cos(directions), np.sin(directions)))
    rings = [polar_ring(loop, directions) for loop in loops]
    if any(ring is None for ring in rings):
        rings = [arc_ring(loop, len(directions)) for loop in loops]
    for i, t in enumerate(retained):
        if t not in (0., 1.) or planar[int(t)]:
            coefficients = (1 - t) * low + t * high
            rings[i][:, 0] = coefficients[0] + rings[i][:, 1:] @ coefficients[1:]
    wall = periodic_surface(np.array(rings), retained)
    solid = solid_with_caps(wall, planes, planar)
    return move(solid, motion.Inverted()), local, motion, planes, retained, loops


def verify_fit(body, fit, progress):
    _, source, motion, (low, high), stations, loops = fit
    rebuilt = move(body, motion)
    intersectors = [IntCurvesFace_ShapeIntersector(), IntCurvesFace_ShapeIntersector()]
    for index, shape in zip(intersectors, (source, rebuilt)):
        index.Load(shape, 1e-7)
    limits = bounds(source)
    reach = 2 * max(limits[i + 3] - limits[i] for i in range(3))
    centers = np.array([loop_center(loop)[0] for loop in loops])
    errors = []
    mismatches = 0
    samples = np.r_[np.linspace(.006, .994, 67), .0005, .0015, .003, .997, .9985, .9995]
    progress("正在测量整面芯轴与原内腔的截面偏差…")
    for t in samples:
        c, a, b = (1 - t) * low + t * high
        y, z = [np.interp(t, stations, axis) for axis in centers.T]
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
                distances.append([value for i, value in enumerate(roots) if not i or value - roots[i - 1] > 1e-6])
            if len(distances) != 2 or not distances[0] or len(distances[0]) != len(distances[1]):
                mismatches += 1
                continue
            errors.extend(new - old for old, new in zip(*distances))
    if not errors:
        raise ValueError("没有获得可核对的内腔截面测点。")
    return {"fit_max_mm": max(abs(value) for value in errors), "fit_max_outward_mm": max(0., max(errors)),
            "fit_sample_count": len(errors), "fit_unmatched_rays": mismatches}
