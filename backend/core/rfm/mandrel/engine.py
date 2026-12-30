"""硬模成型 · 整面芯轴实体生成（移植自 芯轴实体Demo，支持对齐坐标系与三维预览）."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import io
from itertools import combinations
from math import hypot, isfinite
import os
from pathlib import Path
from typing import Any, Callable, Optional

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_MakeVertex,
    BRepBuilderAPI_Sewing,
    BRepBuilderAPI_Transform,
)
from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError, BRepCheck_Shell
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.Bnd import Bnd_Box
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_ManifoldSolidBrep, STEPControl_Reader, STEPControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_FORWARD,
    TopAbs_REVERSED,
    TopAbs_SHELL,
    TopAbs_SOLID,
    TopAbs_WIRE,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_HSequenceOfShape, TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS
from OCP.XCAFDoc import XCAFDoc_DocumentTool
from OCP.gp import gp_Pnt


class MandrelError(RuntimeError):
    """STEP 内腔读取、拓扑识别、整面重建或体积校验失败。"""


@dataclass
class MandrelResult:
    shape: Any
    step_bytes: bytes
    coordinates: str = "aligned"
    alignment: Optional[dict[str, Any]] = None
    source_inner_faces: int = 0
    side_faces: int = 1
    faces: int = 3
    edges: int = 0
    cap_types: list[str] = field(default_factory=list)
    volume_mm3: float = 0.0
    fit_max_mm: Optional[float] = None
    fit_max_outward_mm: Optional[float] = None
    fit_sample_count: int = 0
    fit_unmatched_rays: int = 0
    bbox: list[float] = field(default_factory=list)
    preview_data: Optional[dict[str, Any]] = None

    def metadata_dict(self) -> dict[str, Any]:
        return {
            "coordinates": self.coordinates,
            "alignment": self.alignment,
            "source_inner_faces": self.source_inner_faces,
            "side_faces": self.side_faces,
            "faces": self.faces,
            "edges": self.edges,
            "cap_types": list(self.cap_types),
            "volume_mm3": round(float(self.volume_mm3), 3),
            "fit_max_mm": round(float(self.fit_max_mm), 6) if self.fit_max_mm is not None else None,
            "fit_max_outward_mm": (
                round(float(self.fit_max_outward_mm), 6)
                if self.fit_max_outward_mm is not None
                else None
            ),
            "fit_sample_count": self.fit_sample_count,
            "fit_unmatched_rays": self.fit_unmatched_rays,
            "bbox": list(self.bbox),
        }


def _emit(progress: Optional[Callable[[str], None]], text: str) -> None:
    if progress is not None:
        try:
            progress(str(text))
        except Exception:  # noqa: BLE001
            pass


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def read_solid(data: bytes):
    reader = STEPControl_Reader()
    if reader.ReadStream("tube.step", io.BytesIO(data)) != IFSelect_RetDone or not reader.TransferRoots():
        raise MandrelError("无法读取 STEP 文件。")
    solids = list(subshapes(reader.OneShape(), TopAbs_SOLID))
    if len(solids) != 1:
        raise MandrelError(f"请提供单个管件实体的 STEP，目前识别到 {len(solids)} 个实体。")
    solid = TopoDS.Solid_s(solids[0])
    if len(list(subshapes(solid, TopAbs_SHELL))) != 1 or not BRepCheck_Analyzer(solid).IsValid():
        raise MandrelError("STEP 没有形成一个可用的闭合管件实体。")
    return solid


def bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


def volume(solid, *, split_spans: bool = False) -> float:
    properties = GProp_GProps()
    if split_spans:
        error = BRepGProp.VolumePropertiesGK_s(solid, properties, 1e-6, True, True)
        if not isfinite(error) or error < 0:
            raise MandrelError("CAD 内核未能核对芯轴的曲面体积。")
    else:
        BRepGProp.VolumeProperties_s(solid, properties, 1e-6, True, False)
    return float(properties.Mass())


def _face_area(face) -> float:
    properties = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, properties, 1e-6, False)
    return float(properties.Mass())


def projected_loop(wire, axis: int):
    transverse = [i for i in range(3) if i != axis]
    points = []
    explorer = BRepTools_WireExplorer(wire)
    while explorer.More():
        edge = explorer.Current()
        if not BRep_Tool.Degenerated_s(edge):
            curve = BRepAdaptor_Curve(edge)
            first, last = curve.FirstParameter(), curve.LastParameter()
            if edge.Orientation() == TopAbs_REVERSED:
                first, last = last, first
            for i in range(24):
                point = curve.Value(first + (last - first) * i / 24).Coord()
                points.append(tuple(point[j] for j in transverse))
        explorer.Next()
    return points


def projected_area(wire, axis: int) -> float:
    points = projected_loop(wire, axis)
    return abs(sum(a * d - b * c for (a, b), (c, d) in zip(points, points[1:] + points[:1]))) / 2


@dataclass(frozen=True)
class Rim:
    faces: frozenset
    inner: object
    outer: object
    inner_edges: frozenset
    outer_edges: frozenset


class TubeTopology:
    def __init__(self, solid):
        self.faces = [TopoDS.Face_s(face) for face in subshapes(solid, TopAbs_FACE)]
        self.edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(solid, TopAbs_EDGE, self.edges)
        self.owners = defaultdict(set)
        self.face_edges = [self.edge_ids(face) for face in self.faces]
        for i, edges in enumerate(self.face_edges):
            for edge in edges:
                self.owners[edge].add(i)
        self.neighbors = [
            set().union(*(self.owners[edge] for edge in edges)) - {i}
            for i, edges in enumerate(self.face_edges)
        ]
        extent = bounds(solid)
        self.axis = max(range(3), key=lambda i: extent[i + 3] - extent[i])
        self.low, self.high = extent[self.axis], extent[self.axis + 3]

    def edge_ids(self, shape):
        return frozenset(
            self.edges.FindIndex(edge)
            for edge in subshapes(shape, TopAbs_EDGE)
            if not BRep_Tool.Degenerated_s(TopoDS.Edge_s(edge))
        )

    def rim(self, faces, inner, outer):
        inner_edges, outer_edges = self.edge_ids(inner), self.edge_ids(outer)
        if (
            not inner_edges
            or not outer_edges
            or inner_edges & outer_edges
            or not BRep_Tool.IsClosed_s(inner)
            or not BRep_Tool.IsClosed_s(outer)
        ):
            return None
        return Rim(faces, inner, outer, inner_edges, outer_edges)

    def component(self, seed, blocked):
        faces = {seed}
        pending = [seed]
        while pending:
            adjacent = self.neighbors[pending.pop()] - blocked - faces
            faces.update(adjacent)
            pending.extend(adjacent)
        return faces

    def patch_rim(self, faces):
        others = set(range(len(self.faces))) - faces
        if self.component(min(faces), others) != faces:
            return None
        edges, wires = TopTools_HSequenceOfShape(), TopTools_HSequenceOfShape()
        for edge, adjacent in self.owners.items():
            if adjacent & faces and adjacent & others:
                edges.Append(self.edges.FindKey(edge))
        ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, 1e-6, True, wires)
        if wires.Length() != 2:
            return None
        loops = [TopoDS.Wire_s(wires.Value(i)) for i in (1, 2)]
        loops.sort(key=lambda wire: projected_area(wire, self.axis))
        if projected_area(loops[0], self.axis) <= 0:
            return None
        return self.rim(faces, *loops)

    def rims(self):
        known = set()
        for index, face in enumerate(self.faces):
            forward = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
            wires = [TopoDS.Wire_s(wire) for wire in subshapes(forward, TopAbs_WIRE)]
            if len(wires) != 2:
                continue
            outer = BRepTools.OuterWire_s(forward)
            if outer.IsNull():
                continue
            inner = next(wire for wire in wires if not wire.IsSame(outer))
            rim = self.rim(frozenset({index}), inner, outer)
            if rim:
                known.add(rim.faces)
                yield rim

        spans = [bounds(face) for face in self.faces]
        for fraction in (.002, .005, .01, .02, .04):
            band = fraction * (self.high - self.low)
            for group in (
                frozenset(i for i, span in enumerate(spans) if span[self.axis + 3] <= self.low + band),
                frozenset(i for i, span in enumerate(spans) if span[self.axis] >= self.high - band),
            ):
                if group and group not in known:
                    known.add(group)
                    rim = self.patch_rim(group)
                    if rim:
                        yield rim

    def bore_faces(self, pair):
        blocked = pair[0].faces | pair[1].faces
        if pair[0].faces & pair[1].faces:
            return None
        inside, outside = set(), set()
        for opening in pair:
            for edges, faces in ((opening.inner_edges, inside), (opening.outer_edges, outside)):
                for edge in edges:
                    adjacent = self.owners[edge] - blocked
                    if len(adjacent) != 1:
                        return None
                    faces.update(adjacent)
        if not inside or not outside or inside & outside:
            return None
        bore = self.component(min(inside), blocked)
        skin = self.component(min(outside), blocked)
        if not inside <= bore or not outside <= skin or bore & skin:
            return None
        if len(bore | skin | blocked) != len(self.faces):
            return None
        return bore


def make_end_cap(axis: int, wire):
    cap = BRepBuilderAPI_MakeFace(wire, True)
    if cap.IsDone() and BRepCheck_Analyzer(cap.Face()).IsValid():
        return [cap.Face()], "plane"

    # Connect the exact 3D inner rim to an interior point inside its axial
    # extent. A ruled cap stays local even when the rim is stepped or slanted.
    limit = bounds(wire)
    center = [(a + b) / 2 for a, b in zip(limit[:3], limit[3:])]
    h, v = (i for i in range(3) if i != axis)
    points = projected_loop(wire, axis)
    signs = []
    for (a, b), (c, d) in zip(points, points[1:] + points[:1]):
        span = hypot(c - a, d - b)
        cross = (a - center[h]) * (d - b) - (b - center[v]) * (c - a)
        if span > 1e-8 and abs(cross) > 1e-5 * span:
            signs.append(cross > 0)
    if not signs or any(sign != signs[0] for sign in signs):
        raise MandrelError("非平面内缘的轮廓无法用一张连续端盖封闭。")

    loft = BRepOffsetAPI_ThruSections(False, True, 1e-6)
    loft.SetMutableInput(False)
    loft.CheckCompatibility(False)
    loft.AddWire(wire)
    loft.AddVertex(BRepBuilderAPI_MakeVertex(gp_Pnt(*center)).Vertex())
    loft.Build()
    if not loft.IsDone() or not BRepCheck_Analyzer(loft.Shape()).IsValid():
        raise MandrelError("非平面内缘无法封闭。")
    return [TopoDS.Face_s(face) for face in subshapes(loft.Shape(), TopAbs_FACE)], "ruled"


def build_mandrel(topology: TubeTopology, wall_ids, ends):
    sewing = BRepBuilderAPI_Sewing(1e-5)
    walls = [topology.faces[index] for index in sorted(wall_ids)]
    for wall in walls:
        sewing.Add(wall.Reversed())
    cap_types = []
    cap_count = 0
    for rim in ends:
        faces, kind = make_end_cap(topology.axis, rim.inner)
        for face in faces:
            sewing.Add(face)
        cap_count += len(faces)
        cap_types.append(kind)
    sewing.Perform()
    shape = sewing.SewedShape()
    if shape.IsNull() or shape.ShapeType() != TopAbs_SHELL or sewing.NbFreeEdges() or sewing.NbMultipleEdges():
        raise MandrelError("内壁与两个端盖未组成单一闭合外壳。")
    shell = TopoDS.Shell_s(shape)
    if BRepCheck_Shell(shell).Closed() != BRepCheck_NoError:
        raise MandrelError("芯轴外壳还有开放边界。")
    solid = BRepBuilderAPI_MakeSolid(shell).Solid()
    if not BRepLib.OrientClosedSolid_s(solid) or not BRepCheck_Analyzer(solid).IsValid() or volume(solid) <= 0:
        raise MandrelError("内壁未能构成有效的芯轴实体。")
    if len(list(subshapes(solid, TopAbs_FACE))) != len(walls) + cap_count:
        raise MandrelError("封口后内壁面数量异常。")
    result_faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_FACE, result_faces)
    for wall in walls:
        retained = sewing.Modified(wall) if sewing.IsModified(wall) else wall
        if not result_faces.Contains(retained):
            raise MandrelError("芯轴未完整保留选定的管件内壁。")
        source_location, result_location = TopLoc_Location(), TopLoc_Location()
        source_surface = BRep_Tool.Surface_s(wall, source_location)
        result_surface = BRep_Tool.Surface_s(TopoDS.Face_s(retained), result_location)
        if source_surface is not result_surface or not source_location.IsEqual(result_location):
            raise MandrelError("封口过程中原管件内壁的曲面发生变化。")
    return solid, cap_types


def extract_bore(tube, progress: Callable[[str], None]):
    topology = TubeTopology(tube)
    candidates = []
    axis = topology.axis
    for pair in combinations(topology.rims(), 2):
        inside = topology.bore_faces(pair)
        if not inside:
            continue
        limits = sorted((bounds(rim.outer) for rim in pair), key=lambda extent: extent[axis])
        coverage = limits[1][axis + 3] - limits[0][axis]
        score = (coverage, -sum(len(rim.faces) for rim in pair))
        candidates.append((score, inside, pair))
    if not candidates:
        raise MandrelError("未找到连通两端开口且与外壁分离的内腔。请检查 STEP 是否为贯通的空心管件。")

    progress("正在用管件内壁封闭芯轴两端…")
    problems = []
    for _, inside, pair in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        try:
            solid, caps = build_mandrel(topology, inside, pair)
            return solid, [rim.inner for rim in pair], topology.axis, caps, len(inside)
        except (MandrelError, ValueError, RuntimeError) as error:
            problems.append(str(error))
    raise MandrelError(problems[0])


def write_step(solid) -> bytes:
    location = solid.Location()
    if not location.IsIdentity():
        # XCAF stores a located root as a reference. Bake its pose into the geometry
        # before attaching the layer to the solid's own edges.
        solid = BRepBuilderAPI_Transform(
            solid.Located(TopLoc_Location()), location.Transformation(), True
        ).Shape()
    seams = TopTools_IndexedMapOfShape()
    for shape in subshapes(solid, TopAbs_FACE):
        face = TopoDS.Face_s(shape)
        for shape_edge in subshapes(face, TopAbs_EDGE):
            edge = TopoDS.Edge_s(shape_edge)
            if not BRep_Tool.Degenerated_s(edge) and BRep_Tool.IsClosed_s(edge, face):
                seams.Add(edge)

    stream = io.BytesIO()
    if seams.Extent():
        # STEP presentation layers can hide an edge while keeping its two pcurves in the solid.
        document = TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
        shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
        layer_tool = XCAFDoc_DocumentTool.LayerTool_s(document.Main())
        root = shape_tool.AddShape(solid, False)
        layer = layer_tool.AddLayer(TCollection_ExtendedString("Periodic seams"))
        layer_tool.SetVisibility(layer, False)
        for index in range(1, seams.Extent() + 1):
            edge_label = shape_tool.AddSubShape(root, seams.FindKey(index))
            if edge_label.IsNull():
                raise MandrelError("CAD 内核未能设置芯轴接缝的隐藏图层。")
            layer_tool.SetLayer(edge_label, layer)
        writer = STEPCAFControl_Writer()
        transferred = writer.Transfer(document, STEPControl_ManifoldSolidBrep)
    else:
        writer = STEPControl_Writer()
        transferred = writer.Transfer(solid, STEPControl_ManifoldSolidBrep) == IFSelect_RetDone
    if not transferred or writer.WriteStream(stream) != IFSelect_RetDone:
        raise MandrelError("CAD 内核未能导出芯轴 STEP。")
    return stream.getvalue()


def _mesh_faces_json(faces, kind: str) -> dict[str, Any]:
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
        raise MandrelError("无法从芯轴实体生成三维预览网格。")
    return {"kind": kind, "v": positions, "t": indices, "vn": len(positions) // 3, "fn": len(indices) // 3}


def build_mandrel_preview_payload(solid) -> dict[str, Any]:
    """生成前端 OuterEnvelopeViewer 兼容的 3 面整面芯轴预览载荷。"""
    BRepMesh_IncrementalMesh(solid, 0.12, False, 0.30, True)
    faces = [TopoDS.Face_s(face) for face in subshapes(solid, TopAbs_FACE)]
    parts: list[dict[str, Any]] = []
    if len(faces) == 3:
        ranked = sorted(faces, key=_face_area, reverse=True)
        parts.append(_mesh_faces_json([ranked[0]], "mandrel_wall"))
        parts.append(_mesh_faces_json(ranked[1:], "mandrel_caps"))
    else:
        parts.append(_mesh_faces_json(faces, "mandrel_wall"))
    return {
        "kind": "mandrel",
        "faces": len(faces),
        "bbox": [round(float(v), 3) for v in bounds(solid)],
        "parts": parts,
        "lines": [],
    }


def build_mandrel_solid(
    input_path: str | os.PathLike,
    *,
    coordinates: str = "aligned",
    alignment_trsf: Any = None,
    alignment_info: Optional[dict[str, Any]] = None,
    progress: Optional[Callable[[str], None]] = None,
    include_preview: bool = False,
    pool: Any = None,
    preloaded_tube: Any = None,
    pre_extracted_bore: Optional[dict[str, Any]] = None,
) -> MandrelResult:
    """从原始 STEP 空心管件提取内腔并重建 3 面整面芯轴（默认对齐至外径型腔标准坐标系）。"""
    from .continuous_wall import fit_continuous_wall, verify_fit

    coordinates = str(coordinates or "aligned").strip().lower()
    if coordinates not in ("aligned", "original"):
        raise MandrelError("芯轴坐标模式仅支持 aligned 或 original。")

    path = Path(input_path).resolve()
    if not path.is_file() or path.suffix.lower() not in {".step", ".stp"}:
        raise MandrelError("请选择可读取的 .stp 或 .step 管件文件。")

    emit = lambda msg: _emit(progress, msg)
    try:
        raw_bytes = None
        if pre_extracted_bore is not None:
            bore = pre_extracted_bore["bore_solid"]
            rims = pre_extracted_bore["rims"]
            axis = pre_extracted_bore["axis"]
            cap_types = pre_extracted_bore["cap_types"]
            inner_faces = pre_extracted_bore["inner_faces"]
            pre_submitted = pre_extracted_bore.get("pre_submitted")
        else:
            if preloaded_tube is not None:
                tube = preloaded_tube
            else:
                emit("正在读取管件并识别贯通内腔…")
                raw_bytes = path.read_bytes()
                tube = read_solid(raw_bytes)
            bore, rims, axis, cap_types, inner_faces = extract_bore(tube, emit)
            pre_submitted = None
        fit = None
        solid = bore
        bore_brep_path = pre_submitted.get("bore_brep_path") if isinstance(pre_submitted, dict) else None
        if inner_faces != 1 or len(list(subshapes(bore, TopAbs_FACE))) != 3:
            fit = fit_continuous_wall(
                bore,
                rims,
                axis,
                emit,
                pool=pool,
                pre_submitted_slices=pre_submitted,
            )
            solid = fit[0]

        resolved_alignment = alignment_info
        active_trsf = None
        export_solid = solid
        if coordinates == "aligned":
            if alignment_trsf is None:
                from core.rfm.outer_envelope import compute_tube_alignment

                if raw_bytes is None:
                    raw_bytes = path.read_bytes()
                alignment_trsf, resolved_alignment = compute_tube_alignment(raw_bytes, progress=emit)
            if alignment_trsf is not None:
                active_trsf = alignment_trsf
                aligned_shape = BRepBuilderAPI_Transform(solid, active_trsf, True).Shape()
                aligned_solids = list(subshapes(aligned_shape, TopAbs_SOLID))
                if len(aligned_solids) != 1:
                    raise MandrelError("坐标对齐后芯轴实体数量异常。")
                export_solid = TopoDS.Solid_s(aligned_solids[0])
                if not BRepLib.OrientClosedSolid_s(export_solid) or not BRepCheck_Analyzer(export_solid).IsValid():
                    raise MandrelError("坐标对齐后芯轴未通过闭合实体检查。")

        emit("正在导出并重新读入核对芯轴…")
        data = write_step(export_solid)
        reloaded = read_solid(data)
        face_count = len(list(subshapes(export_solid, TopAbs_FACE)))
        measured_volume = volume(reloaded)
        expected_volume = volume(export_solid)
        if face_count != 3 or len(list(subshapes(reloaded, TopAbs_FACE))) != 3 or measured_volume <= 0:
            raise MandrelError("重新读入的 STEP 与 3 面整面芯轴结构不一致。")
        if abs(measured_volume - expected_volume) > max(.01, expected_volume * 5e-4):
            expected_volume = volume(export_solid, split_spans=True)
            measured_volume = volume(reloaded, split_spans=True)
            if abs(measured_volume - expected_volume) > max(.01, expected_volume * 5e-4):
                raise MandrelError("重新读入的 STEP 未通过体积核对。")

        metrics: dict[str, Any] = {}
        if fit is not None:
            verify_solid = reloaded
            if active_trsf is not None:
                restored_shape = BRepBuilderAPI_Transform(reloaded, active_trsf.Inverted(), True).Shape()
                restored_solids = list(subshapes(restored_shape, TopAbs_SOLID))
                if len(restored_solids) != 1:
                    raise MandrelError("芯轴拟合偏差核对逆变换失败。")
                verify_solid = TopoDS.Solid_s(restored_solids[0])
            metrics = verify_fit(
                verify_solid,
                fit,
                emit,
                pool=pool,
                bore_brep_path=bore_brep_path,
            )

        preview_data = build_mandrel_preview_payload(reloaded) if include_preview else None
        edge_count = len(list(subshapes(reloaded, TopAbs_EDGE)))
        final_bbox = [round(float(v), 3) for v in bounds(reloaded)]
        return MandrelResult(
            shape=reloaded,
            step_bytes=data,
            coordinates=coordinates,
            alignment=resolved_alignment,
            source_inner_faces=inner_faces,
            side_faces=1,
            faces=face_count,
            edges=edge_count,
            cap_types=list(cap_types),
            volume_mm3=measured_volume,
            fit_max_mm=metrics.get("fit_max_mm"),
            fit_max_outward_mm=metrics.get("fit_max_outward_mm"),
            fit_sample_count=int(metrics.get("fit_sample_count") or 0),
            fit_unmatched_rays=int(metrics.get("fit_unmatched_rays") or 0),
            bbox=final_bbox,
            preview_data=preview_data,
        )
    except MandrelError:
        raise
    except (ValueError, RuntimeError, OSError) as exc:
        raise MandrelError(str(exc)) from exc
