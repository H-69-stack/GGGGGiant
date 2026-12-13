"""Intersect an envelope with a centroid-guided diagonal sheet."""

from __future__ import annotations

from math import cos, isfinite, radians, sin

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.Geom import Geom_SurfaceOfLinearExtrusion
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TColgp import TColgp_HArray1OfPnt
from OCP.TColStd import TColStd_HArray1OfReal
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopTools import TopTools_HSequenceOfShape
from OCP.TopoDS import TopoDS, TopoDS_Face


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


def connected_wires(edges, tolerance):
    edge_sequence = TopTools_HSequenceOfShape()
    wire_sequence = TopTools_HSequenceOfShape()
    for edge in edges:
        edge_sequence.Append(edge)
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(
        edge_sequence, tolerance, False, wire_sequence
    )
    return [TopoDS.Wire_s(wire_sequence.Value(i)) for i in range(1, wire_sequence.Length() + 1)]


def end_cap_group(candidates, axis, tolerance, thin_span):
    planar = []
    for face, first, last in candidates:
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane:
            continue
        plane = surface.Plane()
        if abs(plane.Axis().Direction().Coord()[axis]) <= .4:
            continue
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, properties)
        planar.append(((face, first, last), plane, properties.Mass()))
    if not planar:
        return candidates

    # A steep wall face can lie in the same end region as the cap. Filter
    # only faces on the cap's common plane out of the sheet/wall intersection.
    groups = []
    for _, plane, _ in planar:
        normal = plane.Axis().Direction()
        coplanar = [(entry, area) for entry, other, area in planar
                    if normal.IsParallel(other.Axis().Direction(), 1e-7)
                    and plane.Distance(other.Location()) <= tolerance]
        groups.append((sum(area for _, area in coplanar), [entry for entry, _ in coplanar]))
    cap = max(groups, key=lambda group: group[0])[1]
    return [entry for entry in candidates if entry[2] - entry[1] <= thin_span
            or any(entry[0].IsSame(face) for face, _, _ in cap)]


def terminal_faces(solid, axis, limits, transverse_width, *, exclude_sloping_walls=False):
    length = limits[axis + 3] - limits[axis]
    thin_span = min(0.0025 * length, 0.1 * transverse_width)
    groups = ([], [])
    for face in subshapes(solid, TopAbs_FACE):
        face = TopoDS.Face_s(face)
        extent = bounds(face)
        first, last = extent[axis], extent[axis + 3]
        span = last - first
        surface = BRepAdaptor_Surface(face)
        cap_plane = (
            surface.GetType() == GeomAbs_Plane
            and abs(surface.Plane().Axis().Direction().Coord()[axis]) > 0.4
            and span < min(0.18 * length, 1.4 * transverse_width)
        )
        end_patch = span < thin_span
        if (cap_plane and last < limits[axis] + 0.16 * length) or (
            end_patch and last < limits[axis] + 0.005 * length
        ):
            groups[0].append((face, first, last))
        if (cap_plane and first > limits[axis + 3] - 0.16 * length) or (
            end_patch and first > limits[axis + 3] - 0.005 * length
        ):
            groups[1].append((face, first, last))
    if exclude_sloping_walls:
        tolerance = max(1e-5, 1e-6 * transverse_width)
        return tuple(end_cap_group(group, axis, tolerance, thin_span) for group in groups)
    return groups


def station_center(solid, axis, location, normal, tolerance):
    point = [0.0, 0.0, 0.0]
    point[axis] = location
    plane = gp_Pln(gp_Pnt(*point), normal)
    section = BRepAlgoAPI_Section(solid, plane)
    if not section.IsDone():
        return None
    outlines = connected_wires(subshapes(section.Shape(), TopAbs_EDGE), tolerance)
    profiles = []
    for wire in outlines:
        if not BRep_Tool.IsClosed_s(wire):
            continue
        builder = BRepBuilderAPI_MakeFace(plane, wire, True)
        if not builder.IsDone():
            continue
        measures = GProp_GProps()
        BRepGProp.SurfaceProperties_s(builder.Face(), measures, 1e-6, False)
        if measures.Mass() > tolerance * tolerance:
            profiles.append((measures.Mass(), measures.CentreOfMass().Coord()))
    if not profiles:
        return None
    profiles.sort(reverse=True)
    if len(profiles) > 1 and profiles[1][0] > 1e-4 * profiles[0][0]:
        raise ValueError("所选轴向的截面含有多个轮廓，无法唯一确定对角分型线。")
    center = list(profiles[0][1])
    center[axis] = location
    return tuple(center)


def extrapolate(location, first, second, axis):
    factor = (location - first[axis]) / (second[axis] - first[axis])
    return tuple(a + (b - a) * factor for a, b in zip(first, second))


def centroid_guide(centers, axis, limits, tolerance):
    length = limits[axis + 3] - limits[axis]
    points = [
        extrapolate(limits[axis] - 0.02 * length, centers[0], centers[1], axis),
        *centers,
        extrapolate(limits[axis + 3] + 0.02 * length, centers[-1], centers[-2], axis),
    ]
    poles = TColgp_HArray1OfPnt(1, len(points))
    parameters = TColStd_HArray1OfReal(1, len(points))
    for index, point in enumerate(points, 1):
        poles.SetValue(index, gp_Pnt(*point))
        parameters.SetValue(index, point[axis])
    interpolation = GeomAPI_Interpolate(poles, parameters, False, tolerance)
    interpolation.Perform()
    if not interpolation.IsDone():
        raise ValueError("无法构造连续截面中心线。")
    return interpolation.Curve()


def side_of_guide(wire, guide, axis, direction, tolerance):
    signs = set()
    for edge in subshapes(wire, TopAbs_EDGE):
        curve = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
        start, last = curve.FirstParameter(), curve.LastParameter()
        for fraction in (0.15, 0.5, 0.85):
            point = curve.Value(start + fraction * (last - start)).Coord()
            center = guide.Value(point[axis]).Coord()
            signed = sum((p - q) * v for p, q, v in zip(point, center, direction))
            if abs(signed) > tolerance:
                signs.add(1 if signed > 0 else -1)
    return signs.pop() if len(signs) == 1 else 0


def lies_on_end_plane(edge, cap_faces, tolerance):
    curve = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
    start, last = curve.FirstParameter(), curve.LastParameter()
    samples = [curve.Value(start + (last - start) * i / 4) for i in range(5)]
    for face in cap_faces:
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            if all(plane.Distance(point) <= tolerance for point in samples):
                return True
    return False


def diagonal_parting(solid, axis: int, angle_degrees: float, progress=None, *, include_sheet=False):
    """Return two CAD wires on the wall, using fixed perpendicular stations.

    The angle is measured from the first remaining global axis towards the
    second. At each sampled station the line crosses the enclosed area's
    centroid. The sheet interpolates these centroids and extrapolates through
    terminal caps.
    """
    if axis not in (0, 1, 2) or not isfinite(angle_degrees):
        raise ValueError("请指定有效的轴向和对角角度。")
    limits = bounds(solid)
    transverse = [coord for coord in range(3) if coord != axis]
    length = limits[axis + 3] - limits[axis]
    width = max(limits[i + 3] - limits[i] for i in transverse)
    if min(length, width) <= 1e-6:
        raise ValueError("所选轴向上的模型尺寸不足。")
    tolerance = 1e-5
    ends = terminal_faces(solid, axis, limits, width, exclude_sloping_walls=True)
    cap_faces = [cap for end in ends for cap, _, _ in end]
    axis_vector = [0.0, 0.0, 0.0]
    axis_vector[axis] = 1.0
    normal = gp_Dir(*axis_vector)
    lower = max((last for _, _, last in ends[0]), default=limits[axis])
    upper = min((first for _, first, _ in ends[1]), default=limits[axis + 3])
    end_pad = max(0.003 * length, 0.001)
    lower += end_pad
    upper -= end_pad
    if upper - lower < 0.65 * length:
        raise ValueError("所选轴向上无法确认连续的中间截面与端口。")

    if progress:
        progress("正在计算对角分型线的管件截面…")
    fractions = sorted({k / 28 for k in range(29)} | {0.008, 0.018, 0.026, 0.974, 0.982, 0.992})
    locations = [lower + (upper - lower) * fraction for fraction in fractions]
    centers = [station_center(solid, axis, value, normal, tolerance) for value in locations]
    if any(center is None for center in centers):
        raise ValueError("部分轴向截面未形成闭合轮廓。请检查轴向或实体表面。")
    guide = centroid_guide(centers, axis, limits, 1e-8)
    angle = radians(angle_degrees)
    direction = [0.0, 0.0, 0.0]
    direction[transverse[0]] = cos(angle)
    direction[transverse[1]] = sin(angle)
    sheet = Geom_SurfaceOfLinearExtrusion(guide, gp_Dir(*direction))
    sheet_face = BRepBuilderAPI_MakeFace(
        sheet, guide.FirstParameter(), guide.LastParameter(), -2 * width, 2 * width, 1e-7
    ).Face()

    if progress:
        progress("正在与原始外壁求交并连接两条分型线…")
    section = BRepAlgoAPI_Section(solid, sheet_face, False)
    section.Approximation(True)
    section.ComputePCurveOn1(True)
    section.Build()
    if not section.IsDone():
        raise ValueError("CAD 内核无法计算分型面与外壁的交线。")

    wall_edges = []
    for edge in subshapes(section.Shape(), TopAbs_EDGE):
        ancestor = TopoDS_Face()
        if section.HasAncestorFaceOn1(edge, ancestor):
            if any(ancestor.IsSame(cap) for cap in cap_faces):
                continue
        else:
            # An intersection may exactly coincide with an existing seam edge.
            # Keep longitudinal seams, and exclude shared edges in terminal rims.
            extent = bounds(edge)
            a, b = extent[axis], extent[axis + 3]
            if b - a < 0.004 * length and (b < lower or a > upper):
                continue
        wall_edges.append(edge)

    wires = connected_wires(wall_edges, tolerance)
    result = {}
    for wire in wires:
        extent = bounds(wire)
        if extent[axis + 3] - extent[axis] < 0.65 * length:
            continue
        if BRep_Tool.IsClosed_s(wire):
            raise ValueError("交线包含端面或闭环，无法输出两条独立的纵向分型线。")
        side = side_of_guide(wire, guide, axis, direction, tolerance)
        if not side or side in result:
            raise ValueError("外壁两侧的分型线存在分支或不连续。")
        result[side] = wire

    if set(result) != {-1, 1}:
        raise ValueError("未能从原始外壁提取两条贯通的对角分型线。")
    wires = [result[-1], result[1]]
    return (wires, sheet_face) if include_sheet else wires

