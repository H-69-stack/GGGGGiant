"""Algorithm B: measured double-ring sections on fixed planes normal to X."""
from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Callable, Optional

import numpy as np

from .brep_engine import _run_sections, section_record
from .brep_sections import read_shape, section_shape
from .canonical import shape_bounding_box
from .geometry import sparse_indices_by_arc_length
from .measurement_alarms import inspect_b_end_faces
from .section_pool import section_pool
from .station_plan import station_step_mm

logger = logging.getLogger(__name__)

# On an abnormal end face B may proceed with reference-only fixed-X data
# even if the first/last stations are empty, but it still must cover most of
# the X span.  Genuinely unsuitable geometry (e.g. a strongly bent elbow, which
# covers well under 90%) stays a hard rejection.
B_END_FACE_DEGRADED_MIN_COVERAGE = 0.90
B_END_RETRY_INSETS_MM = (0.25, 0.5, 0.8)


def _progress(callback, pct, message):
    if callback is None:
        return
    try:
        callback(int(pct), str(message))
    except Exception:  # noqa: BLE001
        pass


def measure_custom_planes(
    file_path: str,
    shape,
    planes,
    *,
    stations=None,
    use_gpu: Optional[bool] = None,
    compute_backend: Optional[str] = None,
    progress_callback=None,
    progress_lo: float = 12.0,
    progress_hi: float = 88.0,
    label: str = "自定义平面切面",
    on_gpu_dispatch: Optional[Callable[[], None]] = None,
):
    """Cut all requested planes on the resolved compute backend.

    ``local_gpu`` runs through :class:`LocalGpuSectionSession` with per-station
    OCP recovery inside the session; ``cloud_gpu`` uses the HTTP plugin and
    recovers misses locally. Any GPU failure falls back to ``local_ocp`` and
    records a Chinese reason in ``fallback_reason`` (never crosses from
    ``local_gpu`` to ``cloud_gpu``).
    """
    tasks = [(np.asarray(origin, dtype=float), np.asarray(normal, dtype=float)) for origin, normal in planes]
    if stations is not None and len(stations) != len(tasks):
        raise ValueError("stations 数量与 planes 不一致")
    requests = [{
        "index": index,
        "s": float(stations[index]) if stations is not None else float(index),
        "origin": origin.tolist(),
        "normal": normal.tolist(),
        "details": True,
    } for index, (origin, normal) in enumerate(tasks)]
    fallback_reason = None
    gpu_sections = None
    used_gpu = False
    from . import backend_state
    backend, _source = backend_state.resolve_compute_backend(compute_backend, use_gpu)
    if backend == "local_gpu":
        session = None
        try:
            from .local_gpu_engine import LocalGpuError, LocalGpuSectionSession
            session = LocalGpuSectionSession(shape)
            session.open()
            gpu_sections = session.cut_planes(
                tasks, details=True, coarse=False, recover_invalid=True)
            used_gpu = True
            _progress(progress_callback, progress_hi, f"{label}完成")
        except Exception as exc:  # noqa: BLE001
            fallback_reason = f"本地 GPU 自定义切面失败（{exc}），已回退本地多进程 OCP"
            logger.warning(fallback_reason)
            gpu_sections = None
        finally:
            if session is not None:
                session.close()
    elif backend == "cloud_gpu":
        plugin = None
        try:
            from . import _import_gpu_plugin
            plugin = _import_gpu_plugin()
            if plugin is None:
                fallback_reason = "GPU 切管插件未安装，已回退本地多进程 OCP"
            elif not plugin.available():
                if not plugin.fallback_enabled():
                    raise RuntimeError("GPU 切管服务不可用，且已禁用回退")
                fallback_reason = "GPU 自定义切面服务不可用，已回退本地多进程 OCP"
            else:
                if on_gpu_dispatch is not None:
                    try:
                        on_gpu_dispatch()
                    except Exception:  # noqa: BLE001
                        logger.debug("on_gpu_dispatch 回调异常（忽略）", exc_info=True)
                payload = plugin.section_planes_stp(
                    file_path, requests, progress_callback=progress_callback
                )
                gpu_sections = payload["custom_plane_results"]
                used_gpu = True
        except Exception as exc:  # noqa: BLE001
            try:
                fallback_allowed = plugin.fallback_enabled() if plugin is not None else True
            except Exception:  # noqa: BLE001
                fallback_allowed = True
            if not fallback_allowed:
                raise
            fallback_reason = f"GPU 自定义切面失败（{exc}），已回退本地多进程 OCP"
            logger.warning(fallback_reason)

    if gpu_sections is None:
        with section_pool(file_path) as pool:
            gpu_sections = _run_sections(
                pool, shape, tasks, details=True, deflection=0.003,
                progress_callback=progress_callback,
                progress_lo=progress_lo, progress_hi=progress_hi,
                label=label,
            )
    sections = list(gpu_sections)
    recovered = []
    if used_gpu:
        for index, ((origin, normal), section) in enumerate(zip(tasks, sections)):
            if section.get("measurement_source") == "local_ocp_fine_recovery":
                recovered.append(index)
                continue
            if section.get("valid", True):
                continue
            sec = section_shape(shape, origin, normal, details=True, deflection=0.0005)
            if sec.get("valid"):
                sec["measurement_source"] = "local_ocp_fine_recovery"
                sections[index] = sec
                recovered.append(index)
    return sections, fallback_reason, recovered, used_gpu


def _as_local_section(section):
    if "thickness" in section:
        return section
    converted = dict(section)
    converted["center"] = np.asarray(section["position"], dtype=float)
    converted["normal"] = np.asarray(section["normal"], dtype=float)
    converted["basis_u"] = np.asarray(section["basis_u"], dtype=float)
    converted["basis_v"] = np.asarray(section["basis_v"], dtype=float)
    converted["outer_2d"] = np.asarray(section["outer_2d"], dtype=float)
    converted["inner_2d"] = np.asarray(section["inner_2d"], dtype=float)
    converted["outline_3d"] = np.asarray(section["outline_3d"], dtype=float)
    converted["inner_outline_3d"] = np.asarray(section["inner_outline_3d"], dtype=float)
    converted["inner_area"] = float(section.get("inner_area", 0.0))
    converted["outer_area"] = converted["inner_area"] + float(section.get("wall_area", 0.0))
    converted["thickness"] = {
        "median_mm": float(section["wall_thickness"]),
        "min_mm": float(section["wall_thickness_min"]),
        "max_mm": float(section["wall_thickness_max"]),
        "mean_mm": float(section["wall_thickness_mean"]),
        "sample_count": int(section.get("thickness_sample_count", 0)),
    }
    converted.setdefault("contour_repairs", [])
    converted.setdefault("plane_offset_mm", 0.0)
    converted.setdefault("intersection_fuzzy_mm", 0.0)
    return converted


def _fixed_x_grid(bounds, step_mm):
    span = float(bounds[3] - bounds[0])
    if span < 5.2:
        raise ValueError("模型 X 向有效范围不足 5 mm，请改用算法 A 或 C")
    xs = np.arange(float(bounds[3]) - 0.1, float(bounds[0]) + 0.1, -float(step_mm))
    xs = xs[xs > float(bounds[0]) + 0.1 + 1e-9]
    return np.r_[xs, float(bounds[0]) + 0.1]


def _recover_failed_end_stations(shape, xs, results, bbox, step_mm):
    """Retry failed first/last fixed-X stations slightly inward.

    Algorithm B places the two outer stations only 0.1 mm inside the X bounds.
    When an end chamfer or slight tilt causes ``section_shape`` to miss a valid
    two-loop section right on the rim, stepping inward within the first grid
    interval recovers a clean measured station without skipping past its
    neighbor.
    """
    xs_out = np.array(xs, dtype=float, copy=True)
    results_out = list(results)
    recoveries = []
    if len(xs_out) < 3 or len(results_out) != len(xs_out):
        return xs_out, results_out, recoveries
    del step_mm  # bounds check uses actual neighboring station positions
    x_min = float(bbox[0])
    x_max = float(bbox[3])
    normal = np.array([-1.0, 0.0, 0.0])
    min_gap = 0.05
    endpoints = (
        (0, "large"),
        (len(xs_out) - 1, "small"),
    )
    for idx, side in endpoints:
        if results_out[idx].get("valid", True):
            continue
        orig_x = float(xs_out[idx])
        for inset in B_END_RETRY_INSETS_MM:
            if side == "large":
                x_try = x_max - float(inset)
                if not (x_try > float(xs_out[1]) + min_gap):
                    continue
            else:
                x_try = x_min + float(inset)
                if not (x_try < float(xs_out[-2]) - min_gap):
                    continue
            sec = section_shape(
                shape,
                np.array([x_try, 0.0, 0.0]),
                normal,
                details=True,
                deflection=0.0005,
            )
            if sec.get("valid"):
                sec = dict(sec)
                sec["measurement_source"] = "local_ocp_end_inset_recovery"
                sec["plane_offset_mm"] = float(abs(x_try - orig_x))
                xs_out[idx] = float(x_try)
                results_out[idx] = sec
                recoveries.append({
                    "index": int(idx),
                    "original_x": orig_x,
                    "recovered_x": float(x_try),
                    "inset_mm": float(inset),
                })
                logger.info(
                    "算法 B 端站 index=%d 在 x=%.4f 切面失败，已向内退避至 x=%.4f (inset=%.2f mm) 恢复成功",
                    idx, orig_x, x_try, float(inset),
                )
                break
    return xs_out, results_out, recoveries


def validate_fixed_x_coverage(xs, valid_mask, *, allow_end_face_degraded=False):
    valid = np.asarray(valid_mask, dtype=bool)
    count = int(np.count_nonzero(valid))
    coverage = count / max(1, len(valid))
    missing_large = 0.0
    missing_small = 0.0
    if count:
        positions = xs[valid]
        missing_large = abs(float(positions[0]) - float(xs[0]))
        missing_small = abs(float(positions[-1]) - float(xs[-1]))
    if count < 6:
        raise ValueError(f"算法 B 有效双闭环实测截面不足 6 站，请改用算法 A 或 C")
    # When B is deliberately kept running on an abnormal end face (reference
    # data + red alarm), end-of-range empty slices are expected and must not
    # turn the run back into a hard failure.  The true coverage/end-missing
    # numbers are still recorded in the payload.
    if not allow_end_face_degraded and (missing_large > 2.0 or missing_small > 2.0):
        raise ValueError(
            f"算法 B 在 X 跨度单端缺测超过 2.0 mm（大径端 {missing_large:.2f}，"
            f"小径端 {missing_small:.2f}），请改用算法 A 或 C"
        )
    if not allow_end_face_degraded and coverage < 0.95:
        raise ValueError(f"算法 B 全长有效双闭环覆盖率仅 {coverage:.2%}（要求至少 95%），请改用算法 A 或 C")
    if allow_end_face_degraded and coverage < B_END_FACE_DEGRADED_MIN_COVERAGE:
        raise ValueError(
            f"算法 B 全长有效双闭环覆盖率仅 {coverage:.2%}（端面异常时参考测量也要求至少 "
            f"{B_END_FACE_DEGRADED_MIN_COVERAGE:.0%}），几何形态不适合固定X测量，请改用算法 A 或 C"
        )
    return coverage, missing_large, missing_small


def _no_end_treatment():
    return {
        "method": "none",
        "ends": [],
        "extrapolated_station_count": 0,
        "extrapolated_end_lengths_mm": [0.0, 0.0],
    }


def _fixed_x_payload(rows, bbox, volume, *, step_mm, coverage, backend, quality_extra=None):
    rows.sort(key=lambda row: row["cumulative_length"])
    for index, row in enumerate(rows):
        row["index"] = index
    points = np.asarray([row["position"] for row in rows], dtype=float)
    walls = np.asarray([row["wall_thickness"] for row in rows], dtype=float)
    lengths = np.asarray([row["cumulative_length"] for row in rows], dtype=float)
    sparse = []
    for index in sparse_indices_by_arc_length(lengths, step_mm=25.0):
        row = rows[index]
        sparse.append({
            key: row[key] for key in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")
        } | {"outline": row["outline_3d"] + [row["outline_3d"][0]]})
    quality = {
        "engine": "fixed_x_measured_brep_v1",
        "backend": backend,
        "center_definition": "outer_area_centroid_of_planes_normal_to_x",
        "station_axis_definition": "x_first_measured_minus_section_x",
        "station_step_mm": float(step_mm),
        "measurement_station_step_mm": float(step_mm),
        "coverage_ratio": float(coverage),
        "measured_station_count": len(rows),
        "extrapolated_station_count": 0,
        "extrapolated_end_lengths_mm": [0.0, 0.0],
        "end_treatment": _no_end_treatment(),
        "max_normal_deviation_deg": 0.0,
        "p95_normal_deviation_deg": 0.0,
        "max_centroid_residual_mm": 0.0,
        "rejected_sections": [],
        "rejection_counts": dict(Counter()),
        "review_station_count": sum(row["measurement_status"] == "needs_review" for row in rows),
        "warnings": [],
    }
    if quality_extra:
        quality.update(quality_extra)
    quality["requires_review"] = bool(quality["review_station_count"])
    return {
        "algorithm": "B",
        "source_format": "stp",
        "analysis_quality": quality,
        "sections_full": rows,
        "sections": sparse,
        "center_line_points": points.tolist(),
        "center_line_length": float(lengths[-1]),
        "centerline_endpoint_length": float(np.linalg.norm(points[-1] - points[0])),
        "actual_z_length": float(np.linalg.norm(points[-1] - points[0])),
        "bounding_box": list(bbox),
        "volume": float(volume),
        "wall_thickness_stats": {
            "median_mm": float(np.median(walls)),
            "mean_mm": float(walls.mean()),
            "min_mm": float(walls.min()),
            "max_mm": float(walls.max()),
            "count": len(walls),
        },
    }


def analyze_fixed_x_tube(
    file_path: str,
    *,
    sparse_step_mm: float = 25.0,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    use_gpu: Optional[bool] = None,
    compute_backend: Optional[str] = None,
    preloaded_shape=None,
    on_gpu_dispatch: Optional[Callable[[], None]] = None,
) -> dict:
    started = time.monotonic()
    shape = preloaded_shape if preloaded_shape is not None else read_shape(file_path)
    # End-face suitability is no longer a hard precondition: a non-standard
    # or tilted end is measured with fixed-X stations as reference data and
    # reported as a red alarm after the measurement completes.  The diagnostic
    # stores the per-end geometry; the public payload gets structured alarms in
    # the final post-measurement audit (attach_measurement_alarms).
    end_face_diagnostics = inspect_b_end_faces(shape, np.array([1.0, 0.0, 0.0]))
    end_face_has_issue = bool(end_face_diagnostics.get("issues"))
    angles = [
        float(info["angle_to_axis_deg"])
        for info in (end_face_diagnostics.get("ends") or {}).values()
        if info.get("angle_to_axis_deg") is not None
    ]
    bbox = shape_bounding_box(shape)
    step_mm = float(station_step_mm())
    xs = _fixed_x_grid(bbox, step_mm)
    x_max = float(bbox[3])
    planes = [(np.array([x, 0.0, 0.0]), np.array([-1.0, 0.0, 0.0])) for x in xs]
    results, fallback_reason, recovered, used_gpu = measure_custom_planes(
        file_path, shape, planes, stations=(x_max - xs).tolist(), use_gpu=use_gpu,
        compute_backend=compute_backend,
        progress_callback=progress_callback, label="算法B固定X切面",
        on_gpu_dispatch=on_gpu_dispatch,
    )
    from . import backend_state
    resolved_backend, _backend_source = backend_state.resolve_compute_backend(
        compute_backend, use_gpu)
    if used_gpu:
        backend_label = ("local_gpu_custom_planes"
                         if resolved_backend == "local_gpu" else "custom_plane_batch")
    else:
        backend_label = "local_ocp_fixed_x"
    xs, results, end_inset_recoveries = _recover_failed_end_stations(
        shape, xs, results, bbox, step_mm
    )
    if end_inset_recoveries:
        recovered_set = set(recovered)
        for item in end_inset_recoveries:
            idx = int(item["index"])
            if idx not in recovered_set:
                recovered.append(idx)
                recovered_set.add(idx)
    valid_mask = np.array([bool(sec.get("valid", True)) for sec in results], dtype=bool)
    coverage, missing_large, missing_small = validate_fixed_x_coverage(
        xs, valid_mask, allow_end_face_degraded=end_face_has_issue
    )

    rows = []
    rejected = []
    for index, (x, sec) in enumerate(zip(xs, results)):
        if not sec.get("valid", True):
            rejected.append({"index": index, "position": [float(x), 0.0, 0.0],
                             "normal": [-1.0, 0.0, 0.0], "reason": sec.get("reason")})
            continue
        normalized = _as_local_section(sec)
        row = section_record(normalized, np.asarray(normalized["center"], dtype=float))
        row["cumulative_length"] = float(x_max - x)
        row["normal"] = [-1.0, 0.0, 0.0]
        row["normal_deviation_deg"] = 0.0
        row["centroid_residual_mm"] = 0.0
        row["station_source"] = "fixed_x_measured"
        needs_review = row["wall_thickness_min"] < 0.1 * row["wall_thickness"]
        row["measurement_status"] = "needs_review" if needs_review else "measured"
        rows.append(row)

    rows.sort(key=lambda row: row["cumulative_length"])
    first_s = float(rows[0]["cumulative_length"])
    for row in rows:
        row["cumulative_length"] = float(row["cumulative_length"] - first_s)

    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop)
    quality_extra = {
        "rejected_sections": rejected,
        "rejection_counts": dict(Counter(str(item["reason"]) for item in rejected)),
        "recovered_stations": recovered,
        "gpu_fallback_reason": fallback_reason,
        "end_face_normal_deviation_deg": angles,
        "end_face_diagnostics": end_face_diagnostics,
        "end_face_coverage_gate_relaxed": bool(
            end_face_has_issue and (missing_large > 2.0 or missing_small > 2.0 or coverage < 0.95)
        ),
        "end_missing_mm": [missing_large, missing_small],
        "elapsed_seconds": time.monotonic() - started,
    }
    if end_inset_recoveries:
        quality_extra["end_inset_recoveries"] = end_inset_recoveries
    if backend_label == "local_gpu_custom_planes":
        try:
            from .local_gpu_engine import probe_local_gpu
            gpu_info = probe_local_gpu()
            quality_extra["local_gpu"] = {
                "gpu_name": gpu_info.get("gpu_name") or "",
                "vram_mb": gpu_info.get("vram_mb"),
                "compute_cap": gpu_info.get("compute_cap"),
                "driver_version": gpu_info.get("driver_version"),
                "recovered_stations": len(recovered),
            }
        except Exception:  # noqa: BLE001
            pass
    payload = _fixed_x_payload(
        rows, bbox, abs(float(prop.Mass())), step_mm=step_mm,
        coverage=coverage, backend=backend_label,
        quality_extra=quality_extra,
    )
    payload["sections"] = []
    for index in sparse_indices_by_arc_length(
        np.asarray([row["cumulative_length"] for row in rows]), step_mm=sparse_step_mm
    ):
        row = rows[index]
        payload["sections"].append({
            key: row[key] for key in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")
        } | {"outline": row["outline_3d"] + [row["outline_3d"][0]]})
    if fallback_reason:
        payload["analysis_quality"]["warnings"].append(fallback_reason)
    else:
        payload["analysis_quality"].pop("gpu_fallback_reason", None)
    _progress(progress_callback, 100, "算法 B：固定 X 实测完成")
    return payload
