"""Native CAD measurements for a rebuilt, four-face parting solid."""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, dist, hypot, pi, sin, sqrt

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def box_of(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


@dataclass(frozen=True)
class CapPlane:
    offset: float
    horizontal: float
    vertical: float

    def axial_position(self, h, v):
        return self.offset + self.horizontal * h + self.vertical * v

    @property
    def normal_components(self):
        scale = sqrt(1 + self.horizontal ** 2 + self.vertical ** 2)
        return (1 / scale, -self.horizontal / scale, -self.vertical / scale)


@dataclass(frozen=True)
class Stations:
    axis: int
    horizontal: int
    vertical: int
    start: CapPlane
    end: CapPlane

    def parameter(self, point):
        h, v = point[self.horizontal], point[self.vertical]
        left = self.start.axial_position(h, v)
        length = self.end.axial_position(h, v) - left
        if length <= 0:
            raise ValueError("两端平面在管件局部方向相交，无法定义稳定的横截面。")
        return (point[self.axis] - left) / length

    def plane_coefficients(self, t):
        return (
            (1 - t) * self.start.offset + t * self.end.offset,
            (1 - t) * self.start.horizontal + t * self.end.horizontal,
            (1 - t) * self.start.vertical + t * self.end.vertical,
        )


def end_planes(shape, axis, transverse):
    points = [BRep_Tool.Pnt_s(TopoDS.Vertex_s(vertex)).Coord()
              for vertex in subshapes(shape, TopAbs_VERTEX)]
    if not points:
        raise ValueError("实体没有可用于检查端面的 CAD 顶点。")
    ends = [[], []]
    for part in subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(part)
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane:
            continue
        plane = surface.Plane()
        location = plane.Location().Coord()
        normal = plane.Axis().Direction().Coord()
        if abs(normal[axis]) <= .25:
            continue
        h, v = transverse
        a, b = -normal[h] / normal[axis], -normal[v] / normal[axis]
        support = CapPlane(location[axis] - a * location[h] - b * location[v], a, b)
        signed = [(point[axis] - support.axial_position(point[h], point[v]))
                  * abs(normal[axis]) for point in points]
        left = min(signed) >= -.002 and max(signed) > .1
        right = max(signed) <= .002 and min(signed) < -.1
        if not left and not right:
            continue
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, properties, 1e-6, False)
        # The enclosing end with the largest projected planar face avoids
        # mistaking small planar shoulders for a terminal cap.
        area = properties.Mass() * abs(normal[axis])
        if left:
            ends[0].append((area, support))
        if right:
            ends[1].append((area, support))
    if not all(ends):
        raise ValueError("未能为实体识别两个明确的平面端盖，无法在同一组斜截面上测量。")
    return tuple(max(group, key=lambda item: item[0])[1] for group in ends)


def cap_deviation(source_caps, rebuilt_caps, box, transverse):
    h_axis, v_axis = transverse
    probes = [(h, v) for h in (box[h_axis], box[h_axis + 3])
              for v in (box[v_axis], box[v_axis + 3])]
    largest = 0.
    for old, new in zip(source_caps, rebuilt_caps, strict=True):
        normal_gap = dist(old.normal_components, new.normal_components)
        gap = max(abs(old.axial_position(h, v) - new.axial_position(h, v))
                  * new.normal_components[0] for h, v in probes)
        largest = max(largest, gap)
        if normal_gap > 1e-6 or gap > 1e-4:
            raise ValueError(f"重构端盖与原件不在同一平面，端盖位置差约 {gap:.6g} mm。")
    return largest


class WireStations:
    def __init__(self, wire, stations):
        self.stations = stations
        self.spans = []
        self.ends = []
        for part in subshapes(wire, TopAbs_EDGE):
            curve = BRepAdaptor_Curve(TopoDS.Edge_s(part))
            a, b = curve.FirstParameter(), curve.LastParameter()
            nodes = [a + (b - a) * i / 20 for i in range(21)]
            points = [curve.Value(parameter).Coord() for parameter in nodes]
            ts = [stations.parameter(point) for point in points]
            self.ends += [(ts[0], points[0]), (ts[-1], points[-1])]
            self.spans.extend((min(t0, t1), max(t0, t1), curve, u0, u1, t0, t1)
                              for u0, u1, t0, t1 in zip(nodes, nodes[1:], ts, ts[1:]))
        if not self.ends:
            raise ValueError("分型线缺少可测量的 CAD 曲线段。")

    def at(self, parameter):
        points = []
        for low, high, curve, first, last, t_first, t_last in self.spans:
            if parameter < low - 1e-10 or parameter > high + 1e-10:
                continue
            if abs(t_first - parameter) < 1e-10:
                points.append(curve.Value(first).Coord())
                continue
            if abs(t_last - parameter) < 1e-10:
                points.append(curve.Value(last).Coord())
                continue
            if high - low < 1e-12:
                continue
            increasing = t_first < t_last
            for _ in range(38):
                middle = (first + last) / 2
                point = curve.Value(middle).Coord()
                position = self.stations.parameter(point)
                if abs(position - parameter) < 1e-11:
                    break
                if (position < parameter) == increasing:
                    first = middle
                else:
                    last = middle
            points.append(point)
        unique = []
        for point in points:
            if not any(dist(point, other) <= 1e-5 for other in unique):
                unique.append(point)
        return unique[0] if len(unique) == 1 else None

    def endpoint(self, index):
        select = min if index == 0 else max
        return select(self.ends, key=lambda item: item[0])


def wire_match(original, rebuilt):
    old = [wire.at(.5) for wire in original]
    new = [wire.at(.5) for wire in rebuilt]
    if all(point is not None for point in old + new):
        direct = dist(old[0], new[0]) + dist(old[1], new[1])
        crossed = dist(old[0], new[1]) + dist(old[1], new[0])
        if crossed < direct:
            return rebuilt[::-1]
    return rebuilt


def ray_parameters(intersector, line, radius):
    intersector.Perform(line, -radius, radius)
    if not intersector.IsDone():
        return []
    hits = sorted(intersector.WParameter(i) for i in range(1, intersector.NbPnt() + 1))
    unique = []
    for hit in hits:
        if not unique or hit - unique[-1] > 1e-6:
            unique.append(hit)
    return unique


def measure_parting(original, rebuilt, original_wires, rebuilt_wires, axis):
    """Compare true STEP geometry at common oblique stations.

    The surface metric is directional radial discrepancy, not the continuous
    Hausdorff distance. Seam metrics compare corresponding 3D points at the
    same station, including the endpoints.
    """
    if axis not in (0, 1, 2) or (original_wires is not None and len(original_wires) != 2) or len(rebuilt_wires) != 2:
        raise ValueError("需要一个有效轴向以及原始、重构各两条分型线。")
    transverse = [coordinate for coordinate in range(3) if coordinate != axis]
    originals = end_planes(original, axis, transverse)
    rebuilds = end_planes(rebuilt, axis, transverse)
    box = box_of(original)
    cap_error = cap_deviation(originals, rebuilds, box, transverse)
    stations = Stations(axis, *transverse, *originals)
    # The three-face wall has no imprinted edges. Use its isoclines only
    # to center the radial probes, independently of the former chord guides.
    source_wires = [WireStations(wire, stations) for wire in (original_wires or rebuilt_wires)]
    target_wires = []
    if original_wires is not None:
        target_wires = wire_match(source_wires, [WireStations(wire, stations) for wire in rebuilt_wires])

    intersectors = [IntCurvesFace_ShapeIntersector(), IntCurvesFace_ShapeIntersector()]
    for intersector, shape in zip(intersectors, (original, rebuilt), strict=True):
        intersector.Load(shape, 1e-7)
    radius = 2 * hypot(*(box[k + 3] - box[k] for k in range(3)))
    near_cap = (.000125, .00025, .0005, .00075, .0015, .0025)
    locations = sorted({.004 + .992 * i / 64 for i in range(65)}
                       | set(near_cap) | {1 - fraction for fraction in near_cap})
    angles = [(i * pi / 48, cos(i * pi / 48), sin(i * pi / 48)) for i in range(48)]
    surface_count = seam_count = failed_rays = failed_seams = 0
    surface_min, surface_max, surface_abs = float("inf"), float("-inf"), 0.
    seam_max = endpoint_max = 0.
    surface_peak = seam_peak = None

    for fraction in locations:
        source_points = [wire.at(fraction) for wire in source_wires]
        rebuilt_points = [wire.at(fraction) for wire in target_wires]
        for index, (p, q) in enumerate(zip(source_points, rebuilt_points)):
            if p is None or q is None:
                failed_seams += 1
                continue
            seam_count += 1
            error = dist(p, q)
            if error > seam_max:
                seam_max, seam_peak = error, (fraction, index + 1, p, q)
        if any(point is None for point in source_points):
            failed_rays += len(angles)
            continue
        center = [(p + q) / 2 for p, q in zip(*source_points)]
        x0, ah, av = stations.plane_coefficients(fraction)
        h, v = transverse
        center[axis] = x0 + ah * center[h] + av * center[v]
        for angle, dh, dv in angles:
            direction = [0., 0., 0.]
            direction[h], direction[v] = dh, dv
            direction[axis] = ah * dh + av * dv
            line = gp_Lin(gp_Pnt(*center), gp_Dir(*direction))
            first, second = [ray_parameters(intersector, line, radius)
                             for intersector in intersectors]
            if (len(first) != len(second) or len(first) < 2
                    or not first[0] < 0 < first[-1] or not second[0] < 0 < second[-1]
                    or any((a < 0) != (b < 0) for a, b in zip(first, second))):
                failed_rays += 1
                continue
            for index, (a, b) in enumerate(zip(first, second, strict=True)):
                radial = b - a if a > 0 else a - b
                surface_count += 1
                surface_min = min(surface_min, radial)
                surface_max = max(surface_max, radial)
                if abs(radial) > surface_abs:
                    surface_abs = abs(radial)
                    surface_peak = (fraction, angle * 180 / pi, index + 1, radial)

    for index, (old, new) in enumerate(zip(source_wires, target_wires)):
        for end in (0, 1):
            a, p = old.endpoint(end)
            b, q = new.endpoint(end)
            if abs(a - end) > .005 or abs(b - end) > .005:
                raise ValueError("分型线端点未达到同一组端面，无法核对整条曲线。")
            error = dist(p, q)
            seam_count += 1
            endpoint_max = max(endpoint_max, error)
            if error > seam_max:
                seam_max, seam_peak = error, (float(end), index + 1, p, q)

    if failed_rays > .02 * len(locations) * len(angles) or surface_count == 0:
        raise ValueError(f"有 {failed_rays} 条径向测线缺少对应的原件和重构交点，无法可靠核对尺寸。")
    if failed_seams:
        raise ValueError(f"有 {failed_seams} 个分型线截面无法找到唯一对应的测点。")
    metrics = {
        "surface_deviation_mm": surface_abs,
        "surface_min_radial_delta_mm": surface_min,
        "surface_max_radial_delta_mm": surface_max,
        "surface_sample_count": surface_count,
        "surface_station_count": len(locations),
        "surface_failed_ray_count": failed_rays,
        "surface_deviation_location": surface_peak,
        "cap_deviation_mm": cap_error,
    }
    if original_wires is None:
        return metrics
    return {
        **metrics,
        "seam_deviation_mm": seam_max,
        "seam_endpoint_deviation_mm": endpoint_max,
        "seam_sample_count": seam_count,
        "seam_deviation_location": seam_peak,
    }

