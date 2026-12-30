"""统一封装的外壁包络实体与分型面重建引擎（基于原始 STEP 实体，无需截面测量）。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
import io
from math import isfinite
import os
from pathlib import Path
from typing import Any, Callable, Optional

PARTING_MODES = ("ab", "cd", "none")
PARTING_TOPOLOGIES = ("three", "four", "exact")
COORDINATE_MODES = ("aligned", "unchanged", "original")


class EnvelopeError(RuntimeError):
    """STEP 文件读取、拓扑识别、分型或校验失败。"""


@dataclass
class OuterCavityResult:
    shape: Any
    step_bytes: bytes
    wires: list[Any] = field(default_factory=list)
    parting_mode: str = "ab"
    parting_topology: Optional[str] = "four"
    parting_angle_deg: Optional[float] = None
    coordinates: str = "aligned"
    alignment: Optional[dict[str, Any]] = None
    source_faces: int = 0
    retained_faces: int = 0
    sealed_openings: int = 0
    output_faces: int = 0
    output_edges: int = 0
    parting_edges: int = 0
    parting_wires: int = 0
    source_volume_mm3: float = 0.0
    tube_volume_mm3: float = 0.0
    output_volume_mm3: float = 0.0
    trim_cuts: list[dict[str, Any]] = field(default_factory=list)
    parting_measurements: dict[str, Any] = field(default_factory=dict)
    bbox: list[float] = field(default_factory=list)
    preview_data: Optional[dict[str, Any]] = None
    alignment_trsf: Any = None

    def metadata_dict(self) -> dict[str, Any]:
        return {
            "coordinates": self.coordinates,
            "alignment": self.alignment,
            "source_faces": self.source_faces,
            "retained_faces": self.retained_faces,
            "sealed_openings": self.sealed_openings,
            "output_faces": self.output_faces,
            "output_edges": self.output_edges,
            "parting_edges": self.parting_edges,
            "parting_wires": self.parting_wires,
            "source_volume_mm3": round(float(self.source_volume_mm3), 3),
            "tube_volume_mm3": round(float(self.tube_volume_mm3), 3),
            "output_volume_mm3": round(float(self.output_volume_mm3), 3),
            "trim_cuts": list(self.trim_cuts),
            "parting_mode": self.parting_mode,
            "parting_topology": self.parting_topology,
            "parting_angle_deg": self.parting_angle_deg,
            "parting_measurements": dict(self.parting_measurements),
            "bbox": list(self.bbox),
        }


def _emit(progress: Optional[Callable[[str], None]], text: str) -> None:
    if progress is not None:
        try:
            progress(str(text))
        except Exception:  # noqa: BLE001
            pass


def subshapes(shape, kind):
    from OCP.TopExp import TopExp_Explorer

    iterator = TopExp_Explorer(shape, kind)
    while iterator.More():
        yield iterator.Current()
        iterator.Next()


def single_solid(shape):
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    solids = list(subshapes(shape, TopAbs_SOLID))
    if len(solids) != 1:
        raise EnvelopeError(f"需要一份包含单个管件实体的 STEP。当前检测到 {len(solids)} 个实体。")
    return TopoDS.Solid_s(solids[0])


def read_step_shape(data: bytes):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    if reader.ReadStream("tube.step", io.BytesIO(data)) != IFSelect_RetDone or not reader.TransferRoots():
        raise EnvelopeError("无法读取这份 STEP 文件。")
    return reader.OneShape()


def checked_solid(shape):
    from OCP.BRepCheck import BRepCheck_Analyzer

    solid = single_solid(shape)
    if not BRepCheck_Analyzer(solid).IsValid():
        raise EnvelopeError("STEP 中的管件实体未通过 CAD 拓扑检查。")
    return solid


def read_step_buffer(data: bytes):
    return checked_solid(read_step_shape(data))


def solid_volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-6, True, False)
    return float(props.Mass())


def bounds(shape) -> tuple[float, ...]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


def write_step(shape) -> bytes:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    data = io.BytesIO()
    if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or writer.WriteStream(data) != IFSelect_RetDone:
        raise EnvelopeError("CAD 内核未能导出 STEP 文件。")
    return data.getvalue()


@dataclass(frozen=True)
class Opening:
    source_faces: frozenset
    outside_edges: frozenset
    inside_edges: frozenset
    faces_to_add: tuple
    inner_wire: object = None
    outer_wire: object = None


def projected_area(wire, axis: int) -> float:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopAbs import TopAbs_REVERSED

    transverse = [i for i in range(3) if i != axis]
    vertices = []
    edges = BRepTools_WireExplorer(wire)
    while edges.More():
        edge = edges.Current()
        curve = BRepAdaptor_Curve(edge)
        start, end = curve.FirstParameter(), curve.LastParameter()
        if edge.Orientation() == TopAbs_REVERSED:
            start, end = end, start
        for i in range(16):
            point = curve.Value(start + (end - start) * i / 16).Coord()
            vertices.append((point[transverse[0]], point[transverse[1]]))
        edges.Next()
    return abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(vertices, vertices[1:] + vertices[:1]))) / 2


class TubeTopology:
    def __init__(self, source):
        from OCP.BRep import BRep_Tool
        from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
        from OCP.TopExp import TopExp
        from OCP.TopTools import TopTools_IndexedMapOfShape
        from OCP.TopoDS import TopoDS

        self._BRep_Tool = BRep_Tool
        self.faces = [TopoDS.Face_s(face) for face in subshapes(source, TopAbs_FACE)]
        self.edge_map = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(source, TopAbs_EDGE, self.edge_map)
        self.edge_faces = defaultdict(set)
        self.face_edges = []
        for i, face in enumerate(self.faces):
            edge_ids = self.edges_of(face)
            self.face_edges.append(edge_ids)
            for edge in edge_ids:
                self.edge_faces[edge].add(i)
        self.neighbors = [
            set().union(*(self.edge_faces[e] for e in edges)) - {i}
            for i, edges in enumerate(self.face_edges)
        ]

    def edges_of(self, shape):
        from OCP.TopAbs import TopAbs_EDGE
        from OCP.TopoDS import TopoDS

        edges = set()
        for subshape in subshapes(shape, TopAbs_EDGE):
            edge = TopoDS.Edge_s(subshape)
            if not self._BRep_Tool.Degenerated_s(edge):
                index = self.edge_map.FindIndex(edge)
                if index:
                    edges.add(index)
        return frozenset(edges)

    def annular_openings(self):
        from OCP.BRep import BRep_Builder
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepTools import BRepTools
        from OCP.GeomAbs import GeomAbs_Plane
        from OCP.TopAbs import TopAbs_FORWARD, TopAbs_WIRE
        from OCP.TopoDS import TopoDS

        for index, face in enumerate(self.faces):
            if BRepAdaptor_Surface(face).GetType() != GeomAbs_Plane:
                continue
            forward = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
            wires = [TopoDS.Wire_s(wire) for wire in subshapes(forward, TopAbs_WIRE)]
            if len(wires) < 2:
                continue
            outer = BRepTools.OuterWire_s(forward)
            if outer.IsNull():
                continue
            outside = self.edges_of(outer)
            inner_wires = [wire for wire in wires if not wire.IsSame(outer)]
            inside = frozenset().union(*(self.edges_of(wire) for wire in inner_wires))
            if not outside or not inside or outside & inside:
                continue

            cap = TopoDS.Face_s(forward.EmptyCopied())
            BRep_Builder().Add(cap, outer)
            cap.Orientation(face.Orientation())
            yield Opening(frozenset({index}), outside, inside, (cap,))

    def terminal_groups(self, source):
        whole = bounds(source)
        axis = max(range(3), key=lambda i: whole[i + 3] - whole[i])
        length = whole[axis + 3] - whole[axis]
        face_bounds = [bounds(face) for face in self.faces]
        tried = set()
        for fraction in (0.002, 0.005, 0.01, 0.02, 0.04):
            band = fraction * length
            low = frozenset(i for i, span in enumerate(face_bounds) if span[axis + 3] <= whole[axis] + band)
            high = frozenset(i for i, span in enumerate(face_bounds) if span[axis] >= whole[axis + 3] - band)
            if not low or not high or low & high or (low, high) in tried:
                continue
            tried.add((low, high))
            first = self.terminal_patch(low, axis)
            last = self.terminal_patch(high, axis)
            if first and last:
                yield axis, (first, last)

    def terminal_patch(self, group, axis):
        from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
        from OCP.TopTools import TopTools_HSequenceOfShape
        from OCP.TopoDS import TopoDS

        if not group <= self.component(min(group), set(range(len(self.faces))) - group):
            return None
        boundary = TopTools_HSequenceOfShape()
        for index, adjacent in self.edge_faces.items():
            if adjacent & group and adjacent - group:
                boundary.Append(self.edge_map.FindKey(index))
        wires = TopTools_HSequenceOfShape()
        ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(boundary, 1e-6, True, wires)
        if wires.Length() != 2:
            return None
        loops = [TopoDS.Wire_s(wires.Value(i)) for i in (1, 2)]
        if not all(self._BRep_Tool.IsClosed_s(wire) for wire in loops):
            return None
        ranks = sorted((projected_area(wire, axis), i) for i, wire in enumerate(loops))
        if ranks[0][0] <= 0 or ranks[1][0] - ranks[0][0] <= ranks[1][0] * 1e-6:
            return None
        inner, outer = loops[ranks[0][1]], loops[ranks[1][1]]
        return Opening(group, self.edges_of(outer), self.edges_of(inner), (), inner, outer)

    def component(self, seed, blocked):
        connected = {seed}
        pending = [seed]
        while pending:
            neighbors = self.neighbors[pending.pop()] - blocked - connected
            connected.update(neighbors)
            pending.extend(neighbors)
        return connected

    def outer_faces(self, opening_pair):
        blocked = frozenset.union(*(opening.source_faces for opening in opening_pair))
        if len(blocked) != sum(len(opening.source_faces) for opening in opening_pair):
            return None
        outside = set()
        inside = set()
        for opening in opening_pair:
            for edge in opening.outside_edges:
                surrounding = self.edge_faces[edge] - blocked
                if len(surrounding) != 1:
                    return None
                outside.update(surrounding)
            for edge in opening.inside_edges:
                surrounding = self.edge_faces[edge] - blocked
                if len(surrounding) != 1:
                    return None
                inside.update(surrounding)
        if not outside or not inside or outside & inside:
            return None
        outer = self.component(min(outside), blocked)
        if not outside <= outer or inside & outer:
            return None
        return outer


def build_solid(topology: TubeTopology, outer_ids, openings):
    from OCP.BRep import BRep_Builder
    from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError, BRepCheck_Shell
    from OCP.BRepLib import BRepLib
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS_Shell, TopoDS_Solid

    builder = BRep_Builder()
    shell = TopoDS_Shell()
    builder.MakeShell(shell)
    for index in sorted(outer_ids):
        builder.Add(shell, topology.faces[index])
    for opening in openings:
        for face in opening.faces_to_add:
            builder.Add(shell, face)

    shell_check = BRepCheck_Shell(shell)
    if shell_check.Closed() != BRepCheck_NoError or shell_check.Orientation() != BRepCheck_NoError:
        return None
    shell.Closed(True)
    output = TopoDS_Solid()
    builder.MakeSolid(output)
    builder.Add(output, shell)
    if not BRepLib.OrientClosedSolid_s(output) or not BRepCheck_Analyzer(output).IsValid():
        return None
    output_faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(output, TopAbs_FACE, output_faces)
    if not all(output_faces.Contains(topology.faces[index]) for index in outer_ids):
        raise EnvelopeError("生成时发现原始外壁曲面未完整保留。")
    return output


def prepare_tube(source, topology: TubeTopology, progress):
    from .tube_endcap import boundary_is_planar, flatten_end

    for axis, pair in topology.terminal_groups(source):
        if not topology.outer_faces(pair):
            continue
        to_flatten = [
            (opening, inward)
            for opening, inward in zip(pair, (1, -1), strict=True)
            if not boundary_is_planar(opening.outer_wire, opening.inner_wire)
        ]
        cuts = []
        for opening, inward in to_flatten:
            _emit(progress, "正在切平非平面管口…")
            source, cut = flatten_end(source, axis, opening.outer_wire, opening.inner_wire, inward)
            cuts.append(cut)
        return source, cuts
    return source, []


def build_split_envelope(source, topology: TubeTopology, original_volume: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError, BRepCheck_Shell
    from OCP.BRepLib import BRepLib
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS
    from .tube_endcap import make_planar_cap

    planar_caps = {opening.source_faces: opening.faces_to_add[0] for opening in topology.annular_openings()}
    for _, pair in topology.terminal_groups(source):
        outside = topology.outer_faces(pair)
        if not outside:
            continue
        kept = outside.copy()
        sewing = BRepBuilderAPI_Sewing(0.001)
        try:
            for opening in pair:
                cap = planar_caps.get(opening.source_faces)
                if cap is None:
                    kept.update(opening.source_faces)
                    cap = make_planar_cap(opening.inner_wire)
                sewing.Add(cap)
            for index in sorted(kept):
                sewing.Add(topology.faces[index])
            sewing.Perform()
        except (RuntimeError, ValueError):
            continue
        shells = list(subshapes(sewing.SewedShape(), TopAbs_SHELL))
        if len(shells) != 1 or sewing.NbFreeEdges() != 0 or sewing.NbMultipleEdges() != 0:
            continue
        shell = TopoDS.Shell_s(shells[0])
        if BRepCheck_Shell(shell).Closed() != BRepCheck_NoError:
            continue
        output = BRepBuilderAPI_MakeSolid(shell).Solid()
        if not BRepLib.OrientClosedSolid_s(output) or not BRepCheck_Analyzer(output).IsValid():
            continue

        output_faces = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(output, TopAbs_FACE, output_faces)
        if not all(output_faces.Contains(topology.faces[i]) for i in kept):
            continue
        if max(abs(a - b) for a, b in zip(bounds(source), bounds(output))) > 0.001:
            continue
        volume = solid_volume(output)
        if volume > original_volume * (1 + 1e-7):
            return output, volume, topology, kept, pair
    return None


def find_annular_envelope(topology: TubeTopology, source_volume: float):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.TopAbs import TopAbs_SOLID

    openings = list(topology.annular_openings())
    results = []
    for pair in combinations(openings, 2):
        outer = topology.outer_faces(pair)
        if not outer:
            continue
        output = build_solid(topology, outer, pair)
        if output is None:
            continue
        volume = solid_volume(output)
        if volume <= source_volume * (1 + 1e-7):
            continue
        results.append((output, volume, topology, outer, pair))

    if not results:
        return None
    if len(results) == 1:
        return results[0]

    results.sort(key=lambda result: result[1], reverse=True)
    largest = results[0]
    for alternate in results[1:]:
        cut = BRepAlgoAPI_Cut(alternate[0], largest[0])
        if not cut.IsDone() or list(subshapes(cut.Shape(), TopAbs_SOLID)):
            raise EnvelopeError("找到多组可能的管口，无法自动确认应填充哪一处空腔。")
    return largest


def free_edge_count(shape, solid) -> int:
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    every, body = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, every)
    TopExp.MapShapes_s(solid, TopAbs_EDGE, body)
    return int(every.Extent() - body.Extent())


def pick_axis(shape) -> int:
    limit = bounds(shape)
    return max(range(3), key=lambda i: limit[i + 3] - limit[i])


def check_existing_envelope(shape) -> None:
    from OCP.gp import gp_Dir
    from .tube_diagonal import station_center

    axis = pick_axis(shape)
    limit = bounds(shape)
    direction = [0.0, 0.0, 0.0]
    direction[axis] = 1.0
    normal = gp_Dir(*direction)
    for fraction in (0.25, 0.5, 0.75):
        station = limit[axis] + (limit[axis + 3] - limit[axis]) * fraction
        if station_center(shape, axis, station, normal, 1e-5) is None:
            raise EnvelopeError("无法确认这是可用于分型的实心外壁，请先生成外壁实体。")


def _mesh_faces_json(faces, kind: str) -> dict[str, Any]:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location

    positions: list[float] = []
    indices: list[int] = []
    for face in faces:
        location = TopLoc_Location()
        triangles = BRep_Tool.Triangulation_s(face, location)
        if triangles is None:
            continue
        offset = len(positions) // 3 - 1
        transform = location.Transformation()
        for i in range(1, triangles.NbNodes() + 1):
            c = triangles.Node(i).Transformed(transform).Coord()
            positions.extend((round(float(c[0]), 2), round(float(c[1]), 2), round(float(c[2]), 2)))
        for i in range(1, triangles.NbTriangles() + 1):
            a, b, c = triangles.Triangle(i).Get()
            if face.Orientation() == TopAbs_REVERSED:
                b, c = c, b
            indices.extend((offset + a, offset + b, offset + c))
    if not indices:
        raise EnvelopeError("无法从外壁实体生成三维预览网格。")
    return {"kind": kind, "v": positions, "t": indices, "vn": len(positions) // 3, "fn": len(indices) // 3}


def _sample_wire_json(wire) -> list[float]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.TopAbs import TopAbs_REVERSED

    coords: list[float] = []
    edges = BRepTools_WireExplorer(wire)
    while edges.More():
        edge = edges.Current()
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        tess = GCPnts_QuasiUniformDeflection(curve, 0.08)
        if tess.IsDone() and tess.NbPoints() >= 2:
            points = [tess.Value(i) for i in range(1, tess.NbPoints() + 1)]
        else:
            points = [curve.Value(first + (last - first) * i / 24) for i in range(25)]
        if edge.Orientation() == TopAbs_REVERSED:
            points.reverse()
        for pt in points:
            x, y, z = pt.Coord()
            coords.extend((round(float(x), 3), round(float(y), 3), round(float(z), 3)))
        edges.Next()
    return coords


def build_preview_payload(
    solid,
    wires: list[Any],
    *,
    parting_mode: str,
    parting_topology: Optional[str],
    angle: Optional[float],
) -> dict[str, Any]:
    """生成前端 Three.js 高清预览所需的多区网格与高亮分型线 JSON。"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    BRepMesh_IncrementalMesh(solid, 0.12, False, 0.30, True)
    faces = [TopoDS.Face_s(face) for face in subshapes(solid, TopAbs_FACE)]
    parts: list[dict[str, Any]] = []
    four_faces = parting_mode != "none" and parting_topology == "four"
    three_faces = parting_mode != "none" and parting_topology == "three"
    if three_faces:
        caps, walls = [], []
        for face in faces:
            if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane:
                caps.append(face)
            else:
                walls.append(face)
        if len(walls) == 1 and len(caps) == 2:
            parts.append(_mesh_faces_json(walls, "shell"))
            parts.append(_mesh_faces_json(caps, "caps"))
        else:
            parts.append(_mesh_faces_json(faces, "shell"))
    elif four_faces:
        caps, walls = [], []
        for face in faces:
            if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane:
                caps.append(face)
            else:
                walls.append(face)
        if len(walls) == 2 and len(caps) == 2:
            parts.append(_mesh_faces_json([walls[0]], "wall_a"))
            parts.append(_mesh_faces_json([walls[1]], "wall_b"))
            parts.append(_mesh_faces_json(caps, "caps"))
        else:
            parts.append(_mesh_faces_json(faces, "shell"))
    else:
        parts.append(_mesh_faces_json(faces, "shell"))

    lines = [_sample_wire_json(wire) for wire in (wires or [])]
    box = [round(float(v), 2) for v in bounds(solid)]
    return {
        "parts": parts,
        "lines": lines,
        "bbox": box,
        "faces": len(faces),
        "parting_mode": parting_mode,
        "parting_topology": parting_topology,
        "angle": angle,
    }


def _extract_outer_envelope(
    source_bytes: Optional[bytes],
    *,
    require_envelope: bool = True,
    progress: Optional[Callable[[str], None]] = None,
    preloaded_source: Optional[tuple[Any, float]] = None,
):
    from OCP.TopAbs import TopAbs_SHELL

    if preloaded_source is not None:
        source, source_volume = preloaded_source
    else:
        _emit(progress, "正在读取管件 STEP…")
        source = read_step_buffer(source_bytes)
        source_volume = solid_volume(source)
    _emit(progress, "正在识别外壁和管口…")
    if len(list(subshapes(source, TopAbs_SHELL))) != 1:
        raise EnvelopeError("暂时无法确认这份 STEP 的管口和内部空腔。")

    tube, tube_volume, cuts = source, source_volume, []
    topology = TubeTopology(source)
    solution = find_annular_envelope(topology, source_volume)
    if solution is None:
        tube, cuts = prepare_tube(source, topology, progress)
        if cuts:
            topology = TubeTopology(tube)
            tube_volume = solid_volume(tube)
            solution = find_annular_envelope(topology, tube_volume)
        if solution is None:
            solution = build_split_envelope(tube, topology, tube_volume)

    if solution is None:
        if require_envelope:
            raise EnvelopeError("无法自动确认两端管口，或移除内壁后未形成有效的封闭外形。")
        check_existing_envelope(tube)
        _emit(progress, "已识别实心外壁，直接生成分型线…")
        output, volume, outer, openings = tube, tube_volume, set(range(len(topology.faces))), ()
    else:
        output, volume, topology, outer, openings = solution

    return source, source_volume, tube, tube_volume, cuts, topology, output, volume, outer, openings


def compute_tube_alignment(
    step_path_or_bytes: str | os.PathLike | bytes,
    *,
    progress: Optional[Callable[[str], None]] = None,
) -> tuple[Any, dict[str, Any]]:
    """计算与外径型腔完全一致的标准对齐刚体变换（小径端原点 O、大径端 +X、对称面 xOy）。"""
    from .tube_alignment import align_tube

    if isinstance(step_path_or_bytes, (bytes, bytearray)):
        raw_bytes = bytes(step_path_or_bytes)
    else:
        path = Path(step_path_or_bytes).resolve()
        if path.suffix.lower() not in {".stp", ".step"} or not path.is_file():
            raise EnvelopeError("请选择可读取的 .stp 或 .step 管件文件。")
        raw_bytes = path.read_bytes()

    _source, _svol, _tube, _tvol, _cuts, _topo, output, _vol, _outer, _openings = _extract_outer_envelope(
        raw_bytes,
        require_envelope=False,
        progress=progress,
    )
    _emit(progress, "正在定位小端口中心和管件对称面（对齐至标准坐标系）…")
    _aligned, motion, alignment = align_tube(output, pick_axis(output))
    return motion, alignment


def build_outer_cavity(
    input_path: str | os.PathLike,
    *,
    parting: str = "ab",
    angle: float = 45.0,
    parting_topology: str = "three",
    coordinates: str = "aligned",
    progress: Optional[Callable[[str], None]] = None,
    include_preview: bool = True,
    pool: Any = None,
    preloaded_source: Optional[tuple[Any, float]] = None,
    on_envelope_ready: Optional[Callable[[Any, Optional[dict[str, Any]]], None]] = None,
) -> OuterCavityResult:
    """从原始 STEP 管件直接提取外壁并重建外径型腔实体（默认 3 面连续实体 + 对齐坐标）。"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID

    parting = str(parting or "ab").strip().lower()
    parting_topology = str(parting_topology or "three").strip().lower()
    coordinates = str(coordinates or "aligned").strip().lower()
    if parting not in PARTING_MODES:
        raise EnvelopeError("分型模式仅支持 ab（1–2 最长竖直线段）、cd（C–D 斜对角）或 none（仅外壁实体）。")
    isocline = parting != "none" and parting_topology == "three"
    if isocline:
        if parting != "ab" or coordinates not in {"aligned", "unchanged"}:
            raise EnvelopeError("三面连续型腔仅适用于 1–2 方向及对齐坐标。")
        coordinates = "aligned"
    elif parting != "none" and parting_topology not in {"four", "exact"}:
        raise EnvelopeError("输出结构仅支持 three（三面实体）、four（四面实体）或 exact（保留原曲面）。")
    if coordinates not in COORDINATE_MODES:
        raise EnvelopeError("坐标输出仅支持 aligned / unchanged / original。")
    if parting == "cd" and (not isfinite(float(angle)) or not 0 < abs(float(angle)) < 90):
        raise EnvelopeError("斜对角角度绝对值须大于 0° 且小于 90°。")

    path = Path(input_path).resolve()
    if path.suffix.lower() not in {".stp", ".step"} or not path.is_file():
        raise EnvelopeError("请选择可读取的 .stp 或 .step 管件文件。")

    source, source_volume, tube, tube_volume, cuts, topology, output, volume, outer, openings = (
        _extract_outer_envelope(
            None if preloaded_source is not None else path.read_bytes(),
            require_envelope=(parting == "none"),
            progress=progress,
            preloaded_source=preloaded_source,
        )
    )

    original_envelope = output
    alignment = None
    motion = None
    if coordinates != "unchanged":
        from .tube_alignment import align_tube

        _emit(progress, "正在定位小端口中心和管件对称面（对齐至标准坐标系）…")
        output, motion, alignment = align_tube(output, pick_axis(output))

    envelope = output
    wires: list[Any] = []
    measurements: dict[str, Any] = {}
    rebuilt = parting != "none" and parting_topology in {"three", "four"}
    axis = 0
    source_wires: list[Any] = []

    if isocline:
        from .four_face_parting import check_end_outlines
        from .isocline_cavity import build_cavity, trace_isoclines

        axis = 0
        output = build_cavity(envelope, lambda text: _emit(progress, text), pool=pool)
        # 外径切片已完成、进程池刚空闲：若调用方提供回调，立刻启动芯轴切片与后续主线程核验并行重叠
        if on_envelope_ready is not None:
            on_envelope_ready(motion, alignment)
    elif parting != "none":
        axis = 0 if motion is not None else pick_axis(output)
        if parting == "ab":
            from .tube_symmetry import symmetry_chord_parting

            wires, sheet = symmetry_chord_parting(output, axis, progress, include_sheet=True)
        else:
            from .tube_diagonal import diagonal_parting

            wires, sheet = diagonal_parting(output, axis, float(angle), progress, include_sheet=True)
        if len(wires) != 2:
            raise EnvelopeError("未能得到两条独立的纵向分型线。")
        if rebuilt:
            from .four_face_parting import build_four_face, four_face_wires

            source_wires = wires
            output, wires, measurements = build_four_face(
                envelope,
                source_wires,
                axis,
                progress=progress,
                mirror_seams=motion is not None and parting == "ab",
            )
        else:
            from .surface_parting import imprint_parting, recover_parting

            _emit(progress, "正在沿两条分型线分割原外壁曲面…")
            output, wires = imprint_parting(envelope, sheet, wires, axis)

    output_count = len(list(subshapes(output, TopAbs_FACE)))
    expected_faces = 3 if isocline else 4
    if rebuilt and output_count != expected_faces:
        raise EnvelopeError(f"未生成要求的 {expected_faces} 面实体，当前检测到 {output_count} 个面。")

    _emit(progress, "正在导出并回读核对 STEP 拓扑与体积…")
    data = write_step(output)
    assembled = read_step_shape(data)
    reloaded = checked_solid(assembled)
    if len(list(subshapes(reloaded, TopAbs_FACE))) != output_count:
        raise EnvelopeError("重新读入输出 STEP 时，检测到曲面数发生变化。")
    if isocline:
        if free_edge_count(assembled, reloaded):
            raise EnvelopeError("三面型腔中含有游离边。")
        _emit(progress, "正在从回读的 STEP 侧壁追踪 Y 向 0° 等斜度线…")
        wires, iso_metrics = trace_isoclines(reloaded)
        measurements.update(iso_metrics)
    elif wires:
        if free_edge_count(assembled, reloaded):
            raise EnvelopeError("重新读入的 STEP 含有游离边。")
        if rebuilt:
            from .four_face_parting import four_face_wires

            wires = four_face_wires(reloaded, wires, axis)
        else:
            from .surface_parting import recover_parting

            wires = recover_parting(reloaded, wires, axis)
    edge_count = 0 if isocline else sum(len(list(subshapes(wire, TopAbs_EDGE))) for wire in wires)
    if rebuilt:
        volume = solid_volume(output)
    roundtrip_volume = solid_volume(reloaded)
    if abs(roundtrip_volume - volume) > max(1e-2, volume * 5e-4):
        raise EnvelopeError("重新读入的 STEP 未通过体积核对。")

    original_frame_body = reloaded
    original_frame_data = data
    if motion is not None:
        from .tube_alignment import transformed

        inverse = motion.Inverted()
        if coordinates == "original":
            _emit(progress, "正在还原原坐标并核对姿态…")
            original_frame_data = write_step(transformed(output, inverse))
            original_shape = read_step_shape(original_frame_data)
            original_frame_body = checked_solid(original_shape)
            if (
                len(list(subshapes(original_frame_body, TopAbs_FACE))) != output_count
                or free_edge_count(original_shape, original_frame_body)
            ):
                raise EnvelopeError("还原到原坐标后，STEP 的分面结构发生变化。")
            checked_in_aligned = transformed(original_frame_body, motion)
            if wires:
                if rebuilt:
                    from .four_face_parting import four_face_wires

                    four_face_wires(checked_in_aligned, wires, axis)
                else:
                    from .surface_parting import recover_parting

                    recover_parting(checked_in_aligned, wires, axis)
        elif cuts or (not rebuilt and any(opening.inner_wire is not None for opening in openings)):
            original_frame_body = transformed(reloaded, inverse)
        if parting == "ab" and wires and not isocline:
            from .tube_alignment import mirror_gap

            measurements["parting_mirror_sample_max_mm"] = round(float(mirror_gap(wires)), 6)

    from .tube_endcap import has_flat_section

    for cut in cuts:
        if not has_flat_section(original_frame_body, "XYZ".index(cut["axis"]), cut["plane_mm"]):
            raise EnvelopeError("重新读入输出 STEP 时，未能核实切平的端面。")

    if rebuilt:
        from .parting_measure import measure_parting

        if isocline:
            _emit(progress, "正在核对三面实体的端面轮廓与外壁截面偏差…")
            measurements["end_outline_deviations_mm"] = check_end_outlines(envelope, reloaded, axis)
            measurements.update(measure_parting(envelope, reloaded, None, wires, axis))
        else:
            _emit(progress, "正在核对四面实体的端面、外壁和分型边偏差…")
            measurements.update(measure_parting(envelope, reloaded, source_wires, wires, axis))

    if cuts or any(opening.inner_wire is not None for opening in openings):
        _emit(progress, "正在核对原外壁实体和管件的包含关系…" if rebuilt else "正在核对封口和管件的包含关系…")
        remaining = BRepAlgoAPI_Cut(tube, original_envelope if rebuilt else original_frame_body)
        if not remaining.IsDone() or list(subshapes(remaining.Shape(), TopAbs_SOLID)):
            raise EnvelopeError("外壁实体未能完整包住处理后的管件。")

    final_shape = original_frame_body if coordinates == "original" else reloaded
    final_data = original_frame_data if coordinates == "original" else data
    final_total_edges = len(list(subshapes(final_shape, TopAbs_EDGE)))
    final_bbox = [round(float(v), 3) for v in bounds(final_shape)]

    # 3 面连续实体对外不暴露分型线：STEP 零分型边、预览纯净无分型线
    public_wires = [] if isocline else wires
    preview_data = None
    if include_preview:
        preview_data = build_preview_payload(
            reloaded,
            public_wires,
            parting_mode=parting,
            parting_topology=parting_topology if parting != "none" else None,
            angle=float(angle) if parting == "cd" else None,
        )

    return OuterCavityResult(
        shape=final_shape,
        step_bytes=final_data,
        wires=public_wires,
        parting_mode=parting,
        parting_topology=parting_topology if parting != "none" else None,
        parting_angle_deg=float(angle) if parting == "cd" else None,
        coordinates=coordinates,
        alignment=alignment,
        source_faces=len(list(subshapes(source, TopAbs_FACE))) if cuts else len(topology.faces),
        retained_faces=len(outer),
        sealed_openings=len(openings),
        output_faces=output_count,
        output_edges=final_total_edges,
        parting_edges=edge_count,
        parting_wires=0 if isocline else len(public_wires),
        source_volume_mm3=source_volume,
        tube_volume_mm3=tube_volume,
        output_volume_mm3=roundtrip_volume,
        trim_cuts=cuts,
        parting_measurements=measurements,
        bbox=final_bbox,
        preview_data=preview_data,
        alignment_trsf=motion,
    )
