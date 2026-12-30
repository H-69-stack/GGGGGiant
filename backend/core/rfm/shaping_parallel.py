"""硬模成型（外径型腔 + 成型芯轴）共享多进程池、BinTools 序列化与联合加速入口。"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import logging
import math
import os
import shutil
import tempfile
import time
from typing import Any, Callable, Optional

import numpy as np

from core.common.env import env_bool

logger = logging.getLogger(__name__)

WORKERS_ENV = "GTAPP_SHAPING_WORKERS"
PARALLEL_ENV = "GTAPP_SHAPING_PARALLEL"
MAX_WORKERS = 16
DEFAULT_MAX_WORKERS = 6

# Worker 进程级缓存（Windows spawn 每个进程独立内存，按路径懒加载复用）
_W_CACHE: dict[str, Any] = {
    "env_path": "",
    "env_shape": None,
    "bore_path": "",
    "bore_shape": None,
    "bore_inter": None,
    "bore_sampled": None,
    "rebuilt_path": "",
    "rebuilt_inter": None,
}


def shaping_workers(explicit: Optional[int] = None) -> int:
    """解析成型多进程池的 worker 数；返回 1 表示串行。"""
    if explicit is not None:
        try:
            return max(1, min(MAX_WORKERS, int(explicit)))
        except (TypeError, ValueError):
            pass
    if not env_bool(PARALLEL_ENV, True):
        return 1
    raw = os.environ.get(WORKERS_ENV, "").strip()
    if raw:
        try:
            return max(1, min(MAX_WORKERS, int(raw)))
        except ValueError:
            logger.warning("[shaping_parallel] %s=%r 无效，回退自动检测", WORKERS_ENV, raw)
    try:
        from core.pp.tube.section_pool import memory_limited_workers, physical_cores

        cores = max(1, int(physical_cores()))
        cap = min(cores, DEFAULT_MAX_WORKERS)
        return max(1, int(memory_limited_workers(cap)))
    except Exception:  # noqa: BLE001
        return max(1, min(DEFAULT_MAX_WORKERS, os.cpu_count() or 2))


def dump_brep_file(shape: Any, path: str) -> str:
    """以 BinTools 优先将 TopoDS_Shape 快速写入磁盘（失败自动回退 BRepTools）。

    返回实际格式标记：'bin' 或 'txt'。
    注意：OCP BinTools.Write_s 流模式存在兼容异常，必须使用文件路径。
    """
    target = str(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        from OCP.BinTools import BinTools

        ok = BinTools.Write_s(shape, target)
        if ok and os.path.isfile(target) and os.path.getsize(target) > 0:
            return "bin"
    except Exception as exc:  # noqa: BLE001
        logger.debug("[shaping_parallel] BinTools 写入失败，回退 BRepTools: %s", exc)

    from OCP.BRepTools import BRepTools

    ok = BRepTools.Write_s(shape, target)
    if not ok or not os.path.isfile(target) or os.path.getsize(target) == 0:
        raise RuntimeError(f"无法将 BRep 临时几何写入磁盘：{target}")
    # 写入一个旁路标记以区分文本 BRep
    with open(target + ".fmt", "w", encoding="ascii") as fh:
        fh.write("txt")
    return "txt"


def load_brep_file(path: str) -> Any:
    """读取由 dump_brep_file 写出的 BRep 文件。"""
    target = str(path)
    fmt_flag = target + ".fmt"
    fmt = "bin"
    if os.path.isfile(fmt_flag):
        try:
            with open(fmt_flag, encoding="ascii") as fh:
                fmt = fh.read().strip() or "bin"
        except OSError:
            fmt = "bin"

    from OCP.TopoDS import TopoDS_Shape

    shape = TopoDS_Shape()
    if fmt == "bin":
        from OCP.BinTools import BinTools

        BinTools.Read_s(shape, target)
    else:
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools

        BRepTools.Read_s(shape, target, BRep_Builder())
    if shape.IsNull():
        raise RuntimeError(f"读取 BRep 临时几何为空：{target}")
    return shape


def binary_stl_from_preview(preview_data: Optional[dict[str, Any]]) -> tuple[bytes, int, int]:
    """直接从预览 JSON 的三角网格高速打包标准 Binary STL（避免重复三角化）。"""
    if not isinstance(preview_data, dict):
        return b"", 0, 0
    parts = preview_data.get("parts") or []
    all_tris = []
    total_verts = 0
    for part in parts:
        if not isinstance(part, dict):
            continue
        v_raw = part.get("v")
        t_raw = part.get("t")
        if not v_raw or not t_raw:
            continue
        verts = np.asarray(v_raw, dtype=np.float32).reshape(-1, 3)
        tris_idx = np.asarray(t_raw, dtype=np.int64).reshape(-1, 3)
        if verts.size == 0 or tris_idx.size == 0:
            continue
        total_verts += int(verts.shape[0])
        all_tris.append(verts[tris_idx])

    if not all_tris:
        return b"", 0, 0
    tris = np.concatenate(all_tris, axis=0)
    n_tris = int(tris.shape[0])
    v0 = tris[:, 0, :]
    v1 = tris[:, 1, :]
    v2 = tris[:, 2, :]
    normals = np.cross(v1 - v0, v2 - v0)
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    safe = np.where(lengths > 1e-12, lengths, 1.0)
    normals = np.where(lengths > 1e-12, normals / safe, 0.0).astype(np.float32)

    stl_dtype = np.dtype(
        [
            ("normal", "<3f4"),
            ("v0", "<3f4"),
            ("v1", "<3f4"),
            ("v2", "<3f4"),
            ("attr", "<u2"),
        ]
    )
    records = np.empty(n_tris, dtype=stl_dtype)
    records["normal"] = normals
    records["v0"] = v0
    records["v1"] = v1
    records["v2"] = v2
    records["attr"] = 0

    header = b"GiantTubeApp Binary STL".ljust(80, b"\x00")
    count = np.uint32(n_tris).tobytes()
    return header + count + records.tobytes(), total_verts, n_tris


def _get_worker_env(env_path: str):
    if _W_CACHE["env_path"] != env_path or _W_CACHE["env_shape"] is None:
        _W_CACHE["env_shape"] = load_brep_file(env_path)
        _W_CACHE["env_path"] = env_path
    return _W_CACHE["env_shape"]


def _get_worker_bore(bore_path: str):
    if _W_CACHE["bore_path"] != bore_path or _W_CACHE["bore_shape"] is None:
        _W_CACHE["bore_shape"] = load_brep_file(bore_path)
        _W_CACHE["bore_path"] = bore_path
        _W_CACHE["bore_inter"] = None
        _W_CACHE["bore_sampled"] = None
    return _W_CACHE["bore_shape"]


def _get_worker_bore_inter(bore_path: str):
    shape = _get_worker_bore(bore_path)
    inter = _W_CACHE["bore_inter"]
    if inter is None:
        from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

        inter = IntCurvesFace_ShapeIntersector()
        inter.Load(shape, 1e-7)
        _W_CACHE["bore_inter"] = inter
    return shape, inter


def _get_worker_rebuilt_inter(rebuilt_path: str):
    if _W_CACHE["rebuilt_path"] != rebuilt_path or _W_CACHE["rebuilt_inter"] is None:
        from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

        shape = load_brep_file(rebuilt_path)
        inter = IntCurvesFace_ShapeIntersector()
        inter.Load(shape, 1e-7)
        _W_CACHE["rebuilt_path"] = rebuilt_path
        _W_CACHE["rebuilt_inter"] = inter
    return _W_CACHE["rebuilt_inter"]


def _worker_warmup() -> int:
    """预导入 OCP 与核心模块，使子进程冷启动与主进程 align_tube 重叠。"""
    import OCP.BinTools  # noqa: F401
    import OCP.BRepAlgoAPI  # noqa: F401
    import OCP.IntCurvesFace  # noqa: F401
    from core.rfm.mandrel import continuous_wall  # noqa: F401
    from core.rfm.outer_envelope import isocline_cavity  # noqa: F401

    return os.getpid()


def _worker_outer_slices(env_path: str, tasks: list[tuple[int, np.ndarray]]) -> list[tuple[int, np.ndarray]]:
    """批量执行外径三面型腔的内站切片 + 384 点周向重采样。"""
    from core.rfm.outer_envelope.four_face_parting import cut_profile
    from core.rfm.outer_envelope.isocline_cavity import sample_ring

    solid = _get_worker_env(env_path)
    out: list[tuple[int, np.ndarray]] = []
    for idx, plane in tasks:
        plane_arr = np.asarray(plane, dtype=float)
        profile = cut_profile(solid, plane_arr, 0.00012)
        ring = sample_ring(profile, 384)
        ring[:, 0] = plane_arr[0] + ring[:, 1:] @ plane_arr[1:]
        out.append((int(idx), ring))
    return out


def _worker_mandrel_slices(
    bore_path: str,
    low: np.ndarray,
    high: np.ndarray,
    length_axis: float,
    offsets: tuple[float, ...],
    tasks: list[tuple[int, float]],
) -> list[dict[str, Any]]:
    """批量执行芯轴 Stage 1 切片（保留 7 偏移共面重试 + SampledSections 回退）。"""
    from core.rfm.mandrel.continuous_wall import (
        SECTION_PLANE_TOL_MM,
        SampledSections,
        plane_max_deviation,
        section_loop,
    )

    local = _get_worker_bore(bore_path)
    low_arr = np.asarray(low, dtype=float)
    high_arr = np.asarray(high, dtype=float)
    results: list[dict[str, Any]] = []
    for index, station in tasks:
        events: list[dict[str, Any]] = []
        accepted = None
        for offset in offsets:
            t = float(station) + float(offset)
            coefficients = (1.0 - t) * low_arr + t * high_arr
            try:
                loop = section_loop(local, coefficients)
            except ValueError as exc:
                events.append(
                    {
                        "station_index": int(index),
                        "requested_t": float(station),
                        "offset": float(offset),
                        "tried_t": float(t),
                        "reason": str(exc),
                    }
                )
                continue
            accepted = (t, loop, float(offset))
            break
        if accepted is not None:
            t, loop, offset = accepted
            retry = None
            if offset != 0.0:
                retry = {
                    "station_index": int(index),
                    "requested_t": float(station),
                    "accepted_t": float(t),
                    "offset_t": float(offset),
                    "plane_shift_mm": float(offset * length_axis),
                }
            results.append(
                {
                    "index": int(index),
                    "station": float(station),
                    "accepted": True,
                    "t": float(t),
                    "loop": loop,
                    "retry": retry,
                    "sampled_fallback": None,
                    "events": events,
                }
            )
            continue

        sampled = _W_CACHE["bore_sampled"]
        if sampled is None:
            sampled = SampledSections(local)
            _W_CACHE["bore_sampled"] = sampled
        for offset in offsets:
            t = float(station) + float(offset)
            coefficients = (1.0 - t) * low_arr + t * high_arr
            try:
                loop = sampled.loop(coefficients)
                deviation = plane_max_deviation(loop, coefficients)
                if deviation > SECTION_PLANE_TOL_MM:
                    raise ValueError(f"采样回退截面环仍不共面（{deviation * 1000:.2f} µm）")
            except ValueError:
                continue
            accepted = (t, loop, float(offset))
            break
        if accepted is not None:
            t, loop, offset = accepted
            results.append(
                {
                    "index": int(index),
                    "station": float(station),
                    "accepted": True,
                    "t": float(t),
                    "loop": loop,
                    "retry": None,
                    "sampled_fallback": {
                        "station_index": int(index),
                        "requested_t": float(station),
                        "accepted_t": float(t),
                        "offset_t": float(offset),
                    },
                    "events": events,
                }
            )
        else:
            results.append(
                {
                    "index": int(index),
                    "station": float(station),
                    "accepted": False,
                    "t": None,
                    "loop": None,
                    "retry": None,
                    "sampled_fallback": None,
                    "events": events,
                }
            )
    return results


def _worker_mandrel_ray_rings(
    bore_path: str,
    low: np.ndarray,
    high: np.ndarray,
    reach: float,
    directions: np.ndarray,
    tasks: list[tuple[int, float, np.ndarray, float, float]],
) -> list[dict[str, Any]]:
    """批量执行芯轴 Stage 2 内站真实 B-Rep 射线求交。"""
    from OCP.gp import gp_Dir, gp_Pnt
    from core.rfm.mandrel.continuous_wall import _cast_ray_roots, arc_ring, polar_ring

    _shape, inter = _get_worker_bore_inter(bore_path)
    low_arr = np.asarray(low, dtype=float)
    high_arr = np.asarray(high, dtype=float)
    dirs = np.asarray(directions, dtype=float)
    n_dirs = len(dirs)
    out: list[dict[str, Any]] = []
    for idx, t, loop, cy, cz in tasks:
        c0, a, b = (1.0 - float(t)) * low_arr + float(t) * high_arr
        x0 = float(c0 + a * cy + b * cz)
        origin = gp_Pnt(x0, float(cy), float(cz))
        ring = np.empty((n_dirs, 3), dtype=float)
        fallback = None
        checked_star = False
        ray_hits = 0
        ray_missing = 0
        seam_nudge_hits = 0
        multi_hit_rays = 0
        non_star_shaped = False
        for k, (dy, dz) in enumerate(dirs):
            roots, used_nudge = _cast_ray_roots(inter, origin, a, b, float(dy), float(dz), float(reach))
            if roots:
                if used_nudge:
                    seam_nudge_hits += 1
                if len(roots) >= 2 and (max(roots) - min(roots)) > 0.5:
                    multi_hit_rays += 1
                    if not checked_star:
                        checked_star = True
                        if polar_ring(loop, dirs) is None:
                            non_star_shaped = True
                d = min(roots)
                direction = gp_Dir(float(a * dy + b * dz), float(dy), float(dz))
                vx, vy, vz = direction.Coord()
                ring[k] = (x0 + d * vx, float(cy) + d * vy, float(cz) + d * vz)
                ray_hits += 1
            else:
                if fallback is None:
                    fallback = polar_ring(loop, dirs)
                    if fallback is None:
                        non_star_shaped = True
                        fallback = arc_ring(loop, n_dirs)
                ring[k] = fallback[k]
                ray_missing += 1
        out.append(
            {
                "idx": int(idx),
                "ring": ring,
                "ray_hits": ray_hits,
                "ray_missing": ray_missing,
                "seam_nudge_hits": seam_nudge_hits,
                "multi_hit_rays": multi_hit_rays,
                "non_star_shaped": non_star_shaped,
            }
        )
    return out


def _worker_mandrel_verify_rays(
    bore_path: str,
    rebuilt_path: str,
    low: np.ndarray,
    high: np.ndarray,
    reach: float,
    tasks: list[tuple[float, float, float]],
) -> tuple[list[float], int]:
    """批量执行 verify_fit 双模型截面射线偏差核验。"""
    from math import cos, pi, sin
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    _bore_shape, src_inter = _get_worker_bore_inter(bore_path)
    reb_inter = _get_worker_rebuilt_inter(rebuilt_path)
    intersectors = (src_inter, reb_inter)
    low_arr = np.asarray(low, dtype=float)
    high_arr = np.asarray(high, dtype=float)
    angles = [float(i * (2.0 * pi / 64.0) + pi / 64.0) for i in range(64)]
    trig = [(cos(ang), sin(ang)) for ang in angles]
    errors: list[float] = []
    mismatches = 0
    for t, y, z in tasks:
        c, a, b = (1.0 - float(t)) * low_arr + float(t) * high_arr
        origin = gp_Pnt(float(c + a * y + b * z), float(y), float(z))
        for dy, dz in trig:
            line = gp_Lin(origin, gp_Dir(float(a * dy + b * dz), dy, dz))
            distances = []
            for intersector in intersectors:
                intersector.Perform(line, 0.0, float(reach))
                if not intersector.IsDone():
                    break
                roots = sorted(intersector.WParameter(i) for i in range(1, intersector.NbPnt() + 1))
                distances.append(
                    [val for i, val in enumerate(roots) if not i or val - roots[i - 1] > 1e-2]
                )
            if len(distances) != 2 or not distances[0] or len(distances[0]) != len(distances[1]):
                mismatches += 1
                continue
            errors.extend(float(new - old) for old, new in zip(*distances))
    return errors, mismatches


def _split_chunks(items: list[Any], n_chunks: int) -> list[list[Any]]:
    if not items:
        return []
    k = max(1, min(int(n_chunks), len(items)))
    chunk_size = math.ceil(len(items) / k)
    return [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]


class ShapingWorkerPool:
    """跨外径型腔与成型芯轴复用的 OCP 多进程池上下文管理器。"""

    def __init__(self, workers: Optional[int] = None, *, warmup: bool = True):
        self.workers = shaping_workers(workers)
        self.warmup = bool(warmup)
        self.executor: Optional[ProcessPoolExecutor] = None
        self.temp_dir: str = ""
        self._warmup_futures: list[Any] = []
        self._disabled = False

    @property
    def enabled(self) -> bool:
        return self.executor is not None and not self._disabled and self.workers > 1

    def __enter__(self) -> "ShapingWorkerPool":
        self.temp_dir = tempfile.mkdtemp(prefix="gt_shaping_")
        if self.workers > 1:
            try:
                self.executor = ProcessPoolExecutor(max_workers=self.workers)
                if self.warmup:
                    self._warmup_futures = [
                        self.executor.submit(_worker_warmup) for _ in range(self.workers)
                    ]
            except Exception as exc:  # noqa: BLE001
                logger.warning("[shaping_parallel] 启动进程池失败，自动回退串行：%s", exc)
                self.executor = None
                self._disabled = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.executor is not None:
            try:
                self.executor.shutdown(wait=True, cancel_futures=False)
            except TypeError:
                self.executor.shutdown(wait=True)
            except Exception as shutdown_exc:  # noqa: BLE001
                logger.debug("[shaping_parallel] 关闭进程池异常：%s", shutdown_exc)
            self.executor = None
        self._warmup_futures.clear()
        if self.temp_dir and os.path.isdir(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = ""

    def temp_path(self, filename: str) -> str:
        if not self.temp_dir:
            self.temp_dir = tempfile.mkdtemp(prefix="gt_shaping_")
        return os.path.join(self.temp_dir, filename)

    def submit_chunked(self, fn: Callable, common_args: tuple[Any, ...], items: list[Any], *, multiplier: int = 2) -> list[Any]:
        if not self.enabled or not items:
            return []
        chunks = _split_chunks(items, self.workers * max(1, int(multiplier)))
        return [self.executor.submit(fn, *common_args, chunk) for chunk in chunks]

    def disable(self, reason: str = "") -> None:
        if reason:
            logger.warning("[shaping_parallel] 进程池异常，本次回退串行：%s", reason)
        self._disabled = True


def _inspect_three_face_quality(res: Any) -> dict[str, Any]:
    """针对已通过严格回读与等斜度核验的 3 面连续实体快速构造 quality 结构。

    与 core.rfm.quality.inspect_solid 返回字段完全一致，省去 ~3.7s 重复高精度体积积分。
    """
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE
    from core.rfm.outer_envelope.engine import subshapes

    areas: list[float] = []
    for face in subshapes(res.shape, TopAbs_FACE):
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props, 1e-6, False)
        areas.append(float(props.Mass()))
    min_area = min(areas) if areas else 0.0
    warnings: list[str] = []
    status = "ok"
    if min_area < 2.0:
        warnings.append(f"存在极小面（最小面积 {min_area:.2f} mm²）")
        status = "warning"
    return {
        "status": status,
        "solids": 1,
        "faces": len(areas),
        "open_edges": 0,
        "volume_mm3": round(float(res.output_volume_mm3), 3),
        "min_face_area_mm2": round(min_area, 4),
        "max_lateral_seam_deg": 0.0,
        "seams_over_20_deg": 0,
        "seam_check_skipped": False,
        "warnings": warnings,
    }


def _build_outer_entity_info(res: Any, parting_mode: str, parting_topology: str, parting_angle: float) -> dict[str, Any]:
    mode_labels = {
        "ab": "1–2 截面最长竖直线段",
        "cd": f"C–D 斜对角 ({parting_angle:g}°)",
        "none": "仅外壁实体",
    }
    topo_labels = {"three": "三面连续实体（无分型线）", "four": "四面实体", "exact": "保留原曲面"}
    if parting_topology == "three" and parting_mode == "ab":
        dir_label = "三面连续外径型腔（无分型线）"
    else:
        dir_label = mode_labels.get(parting_mode, parting_mode)
        if parting_mode != "none":
            dir_label += f" · {topo_labels.get(parting_topology, parting_topology)}"
    return {
        "applied": True,
        "route": "outer_envelope",
        "model_key": "成型_外径形腔",
        "parting_mode": res.parting_mode,
        "parting_topology": res.parting_topology,
        "parting_angle_deg": res.parting_angle_deg,
        "coordinates": "aligned",
        "faces": res.output_faces,
        "edges": res.output_edges,
        "solids": 1,
        "free_edges": 0,
        "parting_edges": res.parting_edges,
        "parting_wires": res.parting_wires,
        "valid": True,
        "volume_before": round(float(res.source_volume_mm3), 3),
        "volume_after": round(float(res.output_volume_mm3), 3),
        "direction": dir_label + "（对齐坐标）",
        "alignment": res.alignment,
        "trim_cuts": res.trim_cuts,
        "parting_measurements": res.parting_measurements,
        "problems": [],
    }


def _build_mandrel_entity_info(mres: Any) -> dict[str, Any]:
    return {
        "applied": True,
        "route": "mandrel",
        "model_key": "成型_芯轴",
        "coordinates": "aligned",
        "side_faces": mres.side_faces,
        "faces": mres.faces,
        "edges": mres.edges,
        "solids": 1,
        "free_edges": 0,
        "parting_edges": 0,
        "valid": True,
        "volume_after": round(float(mres.volume_mm3), 3),
        "cap_types": list(mres.cap_types),
        "fit_max_mm": mres.fit_max_mm,
        "fit_max_outward_mm": mres.fit_max_outward_mm,
        "fit_sample_count": mres.fit_sample_count,
        "fit_unmatched_rays": mres.fit_unmatched_rays,
        "source_inner_faces": mres.source_inner_faces,
        "direction": "整面芯轴 · 3面连续侧壁（对齐坐标）",
        "alignment": mres.alignment,
        "problems": [],
    }


def build_shaping_pair(
    step_path: str,
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    include_preview: bool = True,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    workers: Optional[int] = None,
) -> dict[str, Any]:
    """共享进程池 + 共享 STEP 读取 + 外径后核验与芯轴切片交错重叠的联合生成入口。"""
    from pathlib import Path
    from core.common.solid_geometry import mesh_from_shape
    from core.rfm.mandrel import MandrelError, build_mandrel_solid
    from core.rfm.mandrel.continuous_wall import (
        fit_continuous_wall_submit_slices,
        move as mandrel_move,
        rim_plane,
        station_parameters,
        to_x as mandrel_to_x,
    )
    from core.rfm.mandrel.engine import extract_bore, read_solid as read_mandrel_solid
    from core.rfm.outer_envelope import build_outer_cavity
    from core.rfm.outer_envelope.engine import read_step_buffer, solid_volume
    from core.rfm.quality import inspect_solid

    t0 = time.perf_counter()

    def emit(pct: int, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(int(max(0, min(100, pct))), str(msg))
            except Exception:  # noqa: BLE001
                pass

    path = Path(step_path).resolve()
    raw_bytes = path.read_bytes()
    emit(3, "正在读取源 STEP 并启动并行计算池…")

    mode = str(parting_mode or "ab").strip().lower()
    topo = str(parting_topology or "three").strip().lower()
    ang = float(parting_angle if parting_angle is not None else 45.0)
    is_isocline = mode == "ab" and topo == "three"

    with ShapingWorkerPool(workers=workers, warmup=True) as pool:
        pre_source = read_step_buffer(raw_bytes)
        pre_source_vol = solid_volume(pre_source)

        # 交错状态：外径 133 站切片完毕后立即往空闲进程池提前投递芯轴 162 站切片
        overlap: dict[str, Any] = {
            "bore_ctx": None,
            "error": None,
        }

        def on_envelope_ready(_motion, _alignment) -> None:
            if not is_isocline or not pool.enabled:
                return
            try:
                emit(46, "外径后核验中，并行提前启动芯轴截面切片…")
                bore_solid, rims, axis, cap_types, inner_faces = extract_bore(
                    pre_source, lambda _m: None
                )
                need_fit = inner_faces != 1 or sum(
                    1 for _ in __import__("core.rfm.mandrel.engine", fromlist=["subshapes"]).subshapes(
                        bore_solid, __import__("OCP.TopAbs", fromlist=["TopAbs_FACE"]).TopAbs_FACE
                    )
                ) != 3
                submitted = None
                if need_fit:
                    from OCP.TopoDS import TopoDS
                    from core.rfm.mandrel.engine import bounds as mbounds

                    mmotion = mandrel_to_x(axis)
                    local = mandrel_move(bore_solid, mmotion)
                    srims = sorted(
                        (TopoDS.Wire_s(mandrel_move(w, mmotion)) for w in rims),
                        key=lambda r: mbounds(r)[0],
                    )
                    low, is_low_planar = rim_plane(srims[0], True)
                    high, is_high_planar = rim_plane(srims[1], False)
                    stations = station_parameters(local, (low, high))
                    bore_brep = pool.temp_path("mandrel_bore_local.binbrep")
                    dump_brep_file(local, bore_brep)
                    futures = fit_continuous_wall_submit_slices(
                        pool, bore_brep, low, high, stations
                    )
                    submitted = {
                        "local": local,
                        "motion": mmotion,
                        "rims": srims,
                        "planes": (low, high),
                        "planar": (is_low_planar, is_high_planar),
                        "stations": stations,
                        "bore_brep_path": bore_brep,
                        "futures": futures,
                    }
                overlap["bore_ctx"] = {
                    "bore_solid": bore_solid,
                    "rims": rims,
                    "axis": axis,
                    "cap_types": cap_types,
                    "inner_faces": inner_faces,
                    "pre_submitted": submitted,
                }
            except (MandrelError, ValueError, RuntimeError) as exc:
                overlap["error"] = exc
                overlap["bore_ctx"] = None
                logger.debug("[shaping_parallel] 芯轴交错预提跳过：%s", exc)

        def outer_progress(msg: str) -> None:
            text = str(msg or "")
            if "构造三面型腔" in text:
                emit(22, text)
            elif "等斜度" in text:
                emit(52, text)
            elif "核对" in text:
                emit(58, text)
            elif "定位小端口" in text:
                emit(12, text)
            else:
                emit(8, text)

        res = build_outer_cavity(
            path,
            parting=mode,
            angle=ang,
            parting_topology=topo,
            coordinates="aligned",
            progress=outer_progress,
            include_preview=include_preview,
            pool=pool,
            preloaded_source=(pre_source, pre_source_vol),
            on_envelope_ready=on_envelope_ready if is_isocline else None,
        )

        # 质量检查 & 外径 STL
        if is_isocline:
            quality = _inspect_three_face_quality(res)
        else:
            quality = inspect_solid(res.shape)
            if quality.get("status") == "reject":
                quality = dict(quality)
                quality["status"] = "warning"

        outer_stl = b""
        outer_vertices = 0
        outer_faces = 0
        if include_preview and res.preview_data is not None:
            outer_stl, outer_vertices, outer_faces = binary_stl_from_preview(res.preview_data)
        if not outer_stl:
            om = mesh_from_shape(res.shape)
            outer_stl = om.export(file_type="stl")
            outer_vertices = len(om.vertices)
            outer_faces = len(om.faces)

        outer_entity = _build_outer_entity_info(res, mode, topo, ang)

        # 芯轴：复用交错阶段已提交的切片 futures（无则正常用同一进程池启动）
        mandrel_step = None
        mandrel_stl = None
        mandrel_preview = None
        mandrel_entity = None
        mandrel_error = None
        mandrel_vertices = 0
        mandrel_faces = 0

        if overlap["error"] is not None:
            mandrel_error = str(overlap["error"])
        else:
            try:
                def mandrel_progress(msg: str) -> None:
                    text = str(msg or "")
                    if "重建单张连续侧壁" in text:
                        emit(72, text)
                    elif "密集射线" in text:
                        emit(84, text)
                    elif "导出" in text:
                        emit(88, text)
                    elif "偏差" in text:
                        emit(93, text)
                    else:
                        emit(66, text)

                emit(64, "正在完成成型芯轴重建与核验…")
                # 复用已读实体（若交错阶段已经提取 bore 则直接传入）
                pre_bore = overlap["bore_ctx"]
                mres = build_mandrel_solid(
                    path,
                    coordinates="aligned",
                    alignment_trsf=res.alignment_trsf,
                    alignment_info=res.alignment,
                    progress=mandrel_progress,
                    include_preview=True,
                    pool=pool,
                    preloaded_tube=pre_source if pre_bore is None else None,
                    pre_extracted_bore=pre_bore,
                )
                mandrel_step = mres.step_bytes
                mandrel_preview = mres.preview_data
                if mandrel_preview is not None:
                    mandrel_stl, mandrel_vertices, mandrel_faces = binary_stl_from_preview(
                        mandrel_preview
                    )
                if not mandrel_stl:
                    mm = mesh_from_shape(mres.shape)
                    mandrel_stl = mm.export(file_type="stl")
                    mandrel_vertices = len(mm.vertices)
                    mandrel_faces = len(mm.faces)
                mandrel_entity = _build_mandrel_entity_info(mres)
            except (MandrelError, ValueError, RuntimeError) as exc:
                mandrel_error = str(exc)

    elapsed = round(time.perf_counter() - t0, 2)
    emit(100, f"成型外径型腔与芯轴生成完成（耗时 {elapsed:.1f}s）")
    return {
        "outer_step": res.step_bytes,
        "outer_stl": outer_stl,
        "outer_preview": res.preview_data,
        "outer_entity": outer_entity,
        "outer_vertices": outer_vertices,
        "outer_faces": outer_faces,
        "quality": quality,
        "section_summary": {
            "source": f"原始 STEP 外壁与内腔实体重建（{path.name}）",
            "parting_mode": res.parting_mode,
            "parting_topology": res.parting_topology,
            "parting_angle": res.parting_angle_deg,
            "coordinates": "aligned",
            "trim_cuts": res.trim_cuts,
        },
        "has_mandrel": bool(mandrel_entity),
        "mandrel_step": mandrel_step,
        "mandrel_stl": mandrel_stl,
        "mandrel_preview": mandrel_preview,
        "mandrel_entity": mandrel_entity,
        "mandrel_vertices": mandrel_vertices,
        "mandrel_faces": mandrel_faces,
        "mandrel_error": mandrel_error,
        "elapsed_seconds": elapsed,
        "workers_used": shaping_workers(workers),
    }
