"""Classify and flatten a locally raised STEP tube rim before shell construction."""
from math import ceil, floor

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_FindPlane, BRepBuilderAPI_MakeFace
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.Bnd import Bnd_Box
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.TopTools import TopTools_ListOfShape
from OCP.gp import gp_Pnt


def _children(shape, kind, cast):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield cast(explorer.Current())
        explorer.Next()


def _bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


def boundary_is_planar(outer, inner):
    rim = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(rim)
    builder.Add(rim, outer)
    builder.Add(rim, inner)
    return BRepBuilderAPI_FindPlane(rim, 0.001).Found()


def make_planar_cap(wire):
    cap = BRepBuilderAPI_MakeFace(wire, True)
    if not cap.IsDone() or not BRepCheck_Analyzer(cap.Face()).IsValid():
        raise RuntimeError("管口内缘无法在同一平面上封闭。")
    return cap.Face()


def _face_matches_plane(face, axis, coordinate):
    surface = BRepAdaptor_Surface(face)
    if surface.GetType() != GeomAbs_Plane:
        return False
    plane = surface.Plane()
    if abs(plane.Location().Coord()[axis] - coordinate) > 1e-6:
        return False
    if abs(plane.Axis().Direction().Coord()[axis]) < 1 - 1e-9:
        return False

    # A new planar support alone does not guarantee its 3D rim was clipped.
    for vertex in _children(face, TopAbs_VERTEX, TopoDS.Vertex_s):
        if abs(BRep_Tool.Pnt_s(vertex).Coord()[axis] - coordinate) > 1e-5:
            return False
    for edge in _children(face, TopAbs_EDGE, TopoDS.Edge_s):
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        start, end = curve.FirstParameter(), curve.LastParameter()
        for index in range(17):
            point = curve.Value(start + (end - start) * index / 16)
            if abs(point.Coord()[axis] - coordinate) > 1e-5:
                return False
    return True


def has_flat_section(shape, axis, coordinate, *, annular=False):
    for face in _children(shape, TopAbs_FACE, TopoDS.Face_s):
        if annular and len(list(_children(face, TopAbs_WIRE, TopoDS.Wire_s))) != 2:
            continue
        if _face_matches_plane(face, axis, coordinate):
            return True
    return False


def _cut_at(shape, extent, axis, coordinate, inward):
    # Put every cutting-box face except the intended plane outside the tube.
    span = max(extent[i + 3] - extent[i] for i in range(3))
    low = [value - span for value in extent[:3]]
    high = [value + span for value in extent[3:]]
    if inward < 0:
        low[axis] = coordinate
    else:
        high[axis] = coordinate
    waste = BRepPrimAPI_MakeBox(gp_Pnt(*low), gp_Pnt(*high)).Solid()

    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(shape)
    tools.Append(waste)
    cut = BRepAlgoAPI_Cut()
    cut.SetArguments(arguments)
    cut.SetTools(tools)
    cut.SetNonDestructive(True)
    cut.Build()
    if not cut.IsDone():
        return None
    solids = list(_children(cut.Shape(), TopAbs_SOLID, TopoDS.Solid_s))
    if len(solids) != 1 or not BRepCheck_Analyzer(solids[0]).IsValid():
        return None
    return solids[0] if has_flat_section(solids[0], axis, coordinate, annular=True) else None


def flatten_end(shape, axis, outer, inner, inward):
    extent = _bounds(shape)
    rim_bounds = [_bounds(wire) for wire in (outer, inner)]
    if inward < 0:
        start = min(box[axis] for box in rim_bounds)
        end = extent[axis + 3]
        grid = floor
    else:
        start = max(box[axis + 3] for box in rim_bounds)
        end = extent[axis]
        grid = ceil

    # Try the nearest inboard plane first, then move past the source rim's
    # vertex tolerances if OCCT retains a near-coincident original vertex.
    first_plane = grid(1000 * start) / 1000
    rim_tolerance = max(
        BRep_Tool.Tolerance_s(vertex)
        for wire in (outer, inner)
        for vertex in _children(wire, TopAbs_VERTEX, TopoDS.Vertex_s)
    )
    step = max(0.001, rim_tolerance)
    used = set()
    for factor in (0, 1, 2, 2.25, 3, 4):
        coordinate = round(first_plane + inward * round(factor * step, 3), 3)
        if coordinate in used or not extent[axis] < coordinate < extent[axis + 3]:
            continue
        used.add(coordinate)
        clipped = _cut_at(shape, extent, axis, coordinate, inward)
        if clipped is not None:
            return clipped, {"axis": "XYZ"[axis], "plane_mm": coordinate, "max_removed_mm": abs(end - coordinate)}
    raise RuntimeError("识别到非平面管口，但在局部切除范围内未得到有效的平面环形端口。")

