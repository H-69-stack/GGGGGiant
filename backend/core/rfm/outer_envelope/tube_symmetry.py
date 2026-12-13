"""Longest vertical section chord and its two native CAD wall seams."""

from __future__ import annotations

from dataclasses import dataclass

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.Geom import Geom_SurfaceOfLinearExtrusion
from OCP.GeomAbs import GeomAbs_BSplineCurve
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt, gp_Vec
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopoDS import TopoDS, TopoDS_Face

from .tube_diagonal import (
    bounds, centroid_guide, connected_wires, lies_on_end_plane, side_of_guide, subshapes, terminal_faces
)

JOIN_TOLERANCE = 1e-5
POINT_TOLERANCE = 1e-7
GOLDEN_RATIO = (5 ** 0.5 - 1) / 2


@dataclass(frozen=True)
class Branch:
    curve: BRepAdaptor_Curve
    start: float
    end: float
    first: float
    last: float

    def vertical_at(self, coordinate, horizontal, vertical):
        low, high = self.start, self.end
        increasing = self.first < self.last
        for _ in range(42):
            middle = (low + high) / 2
            point = self.curve.Value(middle).Coord()
            offset = point[horizontal] - coordinate
            if abs(offset) < 1e-9:
                return point[vertical]
            if (offset < 0) == increasing:
                low = middle
            else:
                high = middle
        return self.curve.Value((low + high) / 2).Coord()[vertical]


@dataclass(frozen=True)
class Chord:
    horizontal: float
    lower: float
    upper: float

    @property
    def length(self):
        return self.upper - self.lower


def section_wire(solid, axis, location):
    origin, normal = [0., 0., 0.], [0., 0., 0.]
    origin[axis], normal[axis] = location, 1.
    plane = gp_Pln(gp_Pnt(*origin), gp_Dir(*normal))
    section = BRepAlgoAPI_Section(solid, plane)
    if not section.IsDone():
        raise ValueError("CAD 内核无法求出所选位置的轴向截面。")
    outlines = connected_wires(subshapes(section.Shape(), TopAbs_EDGE), JOIN_TOLERANCE)
    profiles = []
    for wire in outlines:
        if not BRep_Tool.IsClosed_s(wire):
            continue
        builder = BRepBuilderAPI_MakeFace(plane, wire, True)
        if not builder.IsDone():
            continue
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(builder.Face(), properties, 1e-6, False)
        if properties.Mass() > JOIN_TOLERANCE ** 2:
            profiles.append((properties.Mass(), wire, properties.CentreOfMass().Coord()))
    if not profiles:
        raise ValueError("轴向截面未形成闭合外轮廓。")
    profiles.sort(key=lambda item: item[0], reverse=True)
    if len(profiles) > 1 and profiles[1][0] > profiles[0][0] * 1e-4:
        raise ValueError("轴向截面存在多个轮廓，无法唯一确定最长竖直弦。")
    _, wire, center = profiles[0]
    return wire, center


def turning_parameters(curve, horizontal):
    first, last = curve.FirstParameter(), curve.LastParameter()
    if last <= first:
        return []
    spans = [first, last]
    if curve.GetType() == GeomAbs_BSplineCurve:
        spline = curve.BSpline()
        spans[1:1] = [spline.Knot(i) for i in range(1, spline.NbKnots() + 1)
                      if first < spline.Knot(i) < last]
    point, derivative = gp_Pnt(), gp_Vec()

    def slope(parameter):
        curve.D1(parameter, point, derivative)
        return derivative.Coord()[horizontal]

    # Probe native knot spans, but combine all consecutive spans that
    # remain monotone. Only a reversal introduces a new horizontal event.
    samples = {first + (last - first) * i / 32 for i in range(33)}
    for a, b in zip(spans, spans[1:]):
        samples.update((a, a + (b - a) * .25, (a + b) / 2, a + (b - a) * .75, b))
    turns = [first]
    previous = None
    for current in sorted(samples):
        current_slope = slope(current)
        if abs(current_slope) <= 1e-11:
            continue
        if previous and (previous[1] < 0) != (current_slope < 0):
            low, high = previous[0], current
            for _ in range(40):
                middle = (low + high) / 2
                if (slope(middle) < 0) == (previous[1] < 0):
                    low = middle
                else:
                    high = middle
            turns.append((low + high) / 2)
        previous = current, current_slope
    turns.append(last)
    return turns


def horizontal_branches(wire, horizontal):
    result = []
    for edge in subshapes(wire, TopAbs_EDGE):
        curve = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
        parameters = turning_parameters(curve, horizontal)
        for start, end in zip(parameters, parameters[1:]):
            first = curve.Value(start).Coord()[horizontal]
            last = curve.Value(end).Coord()[horizontal]
            if abs(first - last) > POINT_TOLERANCE:
                result.append(Branch(curve, start, end, first, last))
    return result


def chord_at(branches, value, horizontal, vertical, vertical_center):
    intersections = sorted(
        branch.vertical_at(value, horizontal, vertical) for branch in branches
        if min(branch.first, branch.last) < value < max(branch.first, branch.last)
    )
    crossings = []
    for item in intersections:
        if not crossings or item - crossings[-1] > POINT_TOLERANCE:
            crossings.append(item)
    if not crossings or len(crossings) % 2:
        return None
    chords = [
        Chord(value, low, high) for low, high in zip(crossings[::2], crossings[1::2])
        if high - low > POINT_TOLERANCE
    ]
    return max(chords, key=lambda chord: (chord.length, -abs(
        (chord.upper + chord.lower) / 2 - vertical_center
    )), default=None)


def refine_chord(evaluate, left, right):
    """Bounded local maximum after native intersections bracket a peak."""
    first = right - GOLDEN_RATIO * (right - left)
    second = left + GOLDEN_RATIO * (right - left)
    a, b = evaluate(first), evaluate(second)
    for _ in range(30):
        if right - left < 1e-7:
            break
        if (a.length if a else 0) < (b.length if b else 0):
            left, first, a = first, second, b
            second = left + GOLDEN_RATIO * (right - left)
            b = evaluate(second)
        else:
            right, second, b = second, first, a
            first = right - GOLDEN_RATIO * (right - left)
            a = evaluate(first)
    return max((item for item in (a, b) if item), key=lambda item: item.length, default=None)


def longest_vertical_chord(solid, axis, station):
    """Return the maximizing common horizontal coordinate and its endpoints."""
    horizontal, vertical = [i for i in range(3) if i != axis]
    wire, center = section_wire(solid, axis, station)
    branches = horizontal_branches(wire, horizontal)
    events = []
    for value in sorted([value for branch in branches for value in (branch.first, branch.last)]):
        if not events or value - events[-1] > POINT_TOLERANCE:
            events.append(value)
    if len(events) < 2:
        raise ValueError("截面横向尺寸不足，无法识别最长竖直弦。")

    def evaluate(position):
        return chord_at(branches, position, horizontal, vertical, center[vertical])

    best = None

    def include(chord):
        nonlocal best
        if chord is None:
            return
        if best is None or chord.length > best.length + POINT_TOLERANCE:
            best = chord
        elif abs(chord.length - best.length) <= POINT_TOLERANCE and (
            abs(chord.horizontal - center[horizontal]) < abs(best.horizontal - center[horizontal])
        ):
            best = chord

    width = events[-1] - events[0]
    # Between horizontal turning positions the native branches have fixed
    # crossing order. Sample each interval so separate peaks are considered.
    for first, last in zip(events, events[1:]):
        inset = min(1e-6, (last - first) * .04)
        low, high = first + inset, last - inset
        steps = max(3, round(72 * (last - first) / width))
        locations = [low + (high - low) * i / steps for i in range(steps + 1)]
        if low < center[horizontal] < high:
            locations.append(center[horizontal])
            locations.sort()
        values = [evaluate(location) for location in locations]
        for value in values:
            include(value)
        for i in range(1, len(values) - 1):
            a, b, c = values[i - 1:i + 2]
            if a and b and c and b.length >= max(a.length, c.length) and (
                b.length > min(a.length, c.length) + POINT_TOLERANCE
            ):
                include(refine_chord(evaluate, locations[i - 1], locations[i + 1]))
    if best is None:
        raise ValueError("截面边界没有形成有效内弦。")
    return best


def symmetry_chord_parting(solid, axis: int, progress=None, *, include_sheet=False):
    """Return the upper and lower wall wires of the longest vertical chord."""
    if axis not in (0, 1, 2):
        raise ValueError("请指定有效的轴向。")
    limits = bounds(solid)
    horizontal, vertical = [i for i in range(3) if i != axis]
    length = limits[axis + 3] - limits[axis]
    width = max(limits[i + 3] - limits[i] for i in (horizontal, vertical))
    if min(length, width) <= 1e-6:
        raise ValueError("所选轴向上的模型尺寸不足。")
    ends = terminal_faces(solid, axis, limits, width, exclude_sloping_walls=True)
    caps = [face for group in ends for face, _, _ in group]
    lower = max((last for _, _, last in ends[0]), default=limits[axis])
    upper = min((first for _, first, _ in ends[1]), default=limits[axis + 3])
    pad = max(.003 * length, .001)
    lower += pad
    upper -= pad
    if upper - lower < .65 * length:
        raise ValueError("所选轴向上无法确认连续的截面与端口。")

    if progress:
        progress("正在识别各截面的最长竖直弦…")
    fractions = sorted({i / 28 for i in range(29)} | {.012, .025, .975, .988, .5})
    centers = []
    for fraction in fractions:
        station = lower + (upper - lower) * fraction
        chord = longest_vertical_chord(solid, axis, station)
        center = [0., 0., 0.]
        center[axis] = station
        center[horizontal] = chord.horizontal
        center[vertical] = (chord.lower + chord.upper) / 2
        centers.append(tuple(center))

    guide = centroid_guide(centers, axis, limits, 1e-8)
    direction = [0., 0., 0.]
    direction[vertical] = 1.
    sheet = Geom_SurfaceOfLinearExtrusion(guide, gp_Dir(*direction))
    face = BRepBuilderAPI_MakeFace(
        sheet, guide.FirstParameter(), guide.LastParameter(), -2 * width, 2 * width, 1e-7
    ).Face()
    if progress:
        progress("正在提取外壁上缘和下缘的分型线…")
    section = BRepAlgoAPI_Section(solid, face, False)
    section.Approximation(True)
    section.ComputePCurveOn1(True)
    section.Build()
    if not section.IsDone():
        raise ValueError("CAD 内核无法求得竖直分型面与外壁的交线。")

    wall_edges = []
    for edge in subshapes(section.Shape(), TopAbs_EDGE):
        ancestor = TopoDS_Face()
        if section.HasAncestorFaceOn1(edge, ancestor):
            if any(ancestor.IsSame(cap) for cap in caps):
                continue
        else:
            extent = bounds(edge)
            start, end = extent[axis], extent[axis + 3]
            if (end - start < .004 * length and (end < lower or start > upper)
                    and lies_on_end_plane(edge, caps, JOIN_TOLERANCE)):
                continue
        wall_edges.append(edge)

    result = {}
    for wire in connected_wires(wall_edges, JOIN_TOLERANCE):
        extent = bounds(wire)
        if extent[axis + 3] - extent[axis] < .65 * length:
            continue
        if BRep_Tool.IsClosed_s(wire):
            raise ValueError("交线包含闭合端部，无法分离上下两条分型线。")
        side = side_of_guide(wire, guide, axis, direction, JOIN_TOLERANCE)
        if not side or side in result:
            raise ValueError("上下分型线存在分支或不连续。")
        result[side] = wire
    if set(result) != {-1, 1}:
        raise ValueError("未能提取两条贯通的最长竖直弦分型线。")
    wires = [result[1], result[-1]]
    return (wires, face) if include_sheet else wires

