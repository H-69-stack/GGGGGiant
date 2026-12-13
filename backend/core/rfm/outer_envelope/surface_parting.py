"""Imprint a cutting sheet onto the original wall supports of a tube."""

from collections import defaultdict

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError, BRepCheck_Shell
from OCP.BRepLib import BRepLib
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Shell, TopoDS_Solid

from .tube_diagonal import bounds, connected_wires, subshapes, terminal_faces


def wall_topology(solid, axis):
    faces = TopTools_IndexedMapOfShape()
    edges = TopTools_IndexedMapOfShape()
    for face in subshapes(solid, TopAbs_FACE):
        faces.Add(face)
    limits = bounds(solid)
    width = max(limits[i + 3] - limits[i] for i in range(3) if i != axis)
    caps = {faces.FindIndex(face) for group in terminal_faces(solid, axis, limits, width)
            for face, _, _ in group if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane}
    walls = set(range(1, faces.Extent() + 1)) - caps
    owners = defaultdict(set)
    for face_index in range(1, faces.Extent() + 1):
        for edge in subshapes(faces.FindKey(face_index), TopAbs_EDGE):
            owners[edges.Add(edge)].add(face_index)
    return walls, caps, edges, owners


def check_wall_regions(walls, owners, seams):
    adjacent = defaultdict(set)
    for edge_id, faces in owners.items():
        if edge_id not in seams:
            sides = faces & walls
            for face in sides:
                adjacent[face].update(sides - {face})
    region = {}
    for face in walls:
        if face in region:
            continue
        stack = [face]
        region[face] = face
        while stack:
            for neighbor in adjacent[stack.pop()]:
                if neighbor not in region:
                    region[neighbor] = face
                    stack.append(neighbor)
    if len(set(region.values())) != 2 or any(len({region[f] for f in owners[i]}) != 2 for i in seams):
        raise ValueError("两条分型边未能把原外壁分成两个连续区域。")


def curve_point(edge, fraction):
    curve = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
    first, last = curve.FirstParameter(), curve.LastParameter()
    return curve.Value(first + fraction * (last - first))


def wire_curves(wire):
    for edge in subshapes(wire, TopAbs_EDGE):
        edge = TopoDS.Edge_s(edge)
        if BRep_Tool.Degenerated_s(edge):
            continue
        adaptor = BRepAdaptor_Curve(edge)
        yield BRep_Tool.Curve_s(edge, 0., 0.), adaptor.FirstParameter(), adaptor.LastParameter()


def curve_gap(point, curves):
    nearest = float("inf")
    for curve, first, last in curves:
        projection = GeomAPI_ProjectPointOnCurve(point, curve, first, last)
        if projection.NbPoints():
            nearest = min(nearest, projection.LowerDistance())
        nearest = min(nearest, point.Distance(curve.Value(first)), point.Distance(curve.Value(last)))
    return nearest


def follows(edge, curves):
    return not BRep_Tool.Degenerated_s(TopoDS.Edge_s(edge)) and all(
        curve_gap(curve_point(edge, f), curves) <= 1e-3 for f in (.15, .5, .85))


def recover_parting(solid, wires, axis):
    """Find and verify both imprinted edge chains on a native solid."""
    walls, _, edges, owners = wall_topology(solid, axis)
    recovered = []
    known = set()
    for guide in wires:
        guide_curves = list(wire_curves(guide))
        matches = {i for i, faces in owners.items() if i not in known and len(faces) == 2
                   and faces <= walls and follows(edges.FindKey(i), guide_curves)}
        chains = connected_wires([edges.FindKey(i) for i in sorted(matches)], 1e-5)
        if len(chains) != 1 or BRep_Tool.IsClosed_s(chains[0]):
            raise ValueError("未能从原外壁实体中读回完整的纵向分型边。")
        chain_curves = list(wire_curves(chains[0]))
        if not all(follows(edge, chain_curves) for edge in subshapes(guide, TopAbs_EDGE)):
            raise ValueError("原外壁上的分型边未覆盖整条选定分型线。")
        recovered.append(chains[0])
        known.update(matches)
    check_wall_regions(walls, owners, known)
    return recovered


def imprint_parting(solid, sheet, wires, axis):
    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(solid)
    tools.Append(sheet)
    splitter = BRepAlgoAPI_Splitter()
    splitter.SetArguments(arguments)
    splitter.SetTools(tools)
    splitter.SetNonDestructive(True)
    splitter.Build()
    halves = list(subshapes(splitter.Shape(), TopAbs_SOLID)) if splitter.IsDone() else []
    if len(halves) != 2:
        raise ValueError("无法沿选定分型线分割原外壁。")

    faces = TopTools_IndexedMapOfShape()
    left, right = ({faces.Add(face) for face in subshapes(half, TopAbs_FACE)} for half in halves)
    if not left & right:
        raise ValueError("未能识别用于分型的内部构造面。")
    divider_edges = TopTools_IndexedMapOfShape()
    for index in left & right:
        for edge in subshapes(faces.FindKey(index), TopAbs_EDGE):
            divider_edges.Add(edge)
    builder, shell = BRep_Builder(), TopoDS_Shell()
    builder.MakeShell(shell)
    for index in sorted(left ^ right):
        builder.Add(shell, faces.FindKey(index))
    check = BRepCheck_Shell(shell)
    if check.Closed() != BRepCheck_NoError or check.Orientation() != BRepCheck_NoError:
        raise ValueError("原外壁沿分型线处理后未能形成完整闭合外壳。")
    shell.Closed(True)
    output = TopoDS_Solid()
    builder.MakeSolid(output)
    builder.Add(output, shell)
    if not BRepLib.OrientClosedSolid_s(output):
        raise ValueError("原外壁分型实体未通过方向检查。")

    _, caps, edges, owners = wall_topology(output, axis)
    merge = ShapeUpgrade_UnifySameDomain(output, False, True, False)
    merge.SetSafeInputMode(True)
    merge.SetLinearTolerance(1e-7)
    merge.SetAngularTolerance(1e-9)
    for edge_id, found in owners.items():
        if not found <= caps:
            merge.KeepShape(edges.FindKey(edge_id))
    merge.Build()
    merged = merge.Shape()
    if BRepCheck_Analyzer(merged).IsValid():
        output = merged
    elif not BRepCheck_Analyzer(output).IsValid():
        # The trimmed 3D edges and the face trims must use the same parameter.
        BRepLib.SameParameter_s(output, 1e-6, True)
    if not BRepCheck_Analyzer(output).IsValid():
        raise ValueError("保留原曲面的分型实体未通过 CAD 拓扑检查。")

    walls, _, edges, owners = wall_topology(output, axis)
    seams = {i for i, faces in owners.items() if len(faces) == 2 and faces <= walls
             and divider_edges.Contains(edges.FindKey(i))}
    chains = connected_wires([edges.FindKey(i) for i in sorted(seams)], 1e-5)
    if len(chains) != 2 or any(BRep_Tool.IsClosed_s(chain) for chain in chains):
        raise ValueError("未能通过内部构造面的边界建立两条连续的侧壁分型边。")
    check_wall_regions(walls, owners, seams)
    guide_curves = list(wire_curves(wires[0]))
    return output, sorted(chains, key=lambda chain: max(
        curve_gap(curve_point(edge, .5), guide_curves) for edge in subshapes(chain, TopAbs_EDGE)))
