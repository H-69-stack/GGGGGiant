"""Convert the service's native measurement JSON to ``analyze_tube`` payload.

The GPU service returns the same object that ``liuyu_slice`` writes to
``measurement_cpp.json``: ``sections_full`` with 3D outlines, perimeters,
wall thickness, centreline, volume and quality.  The Flask application expects
the richer payload built by ``backend/core/pp/tube/brep_engine.py``:
``sections`` (25 mm sparse viewport rows), ``wall_thickness_stats``,
``actual_z_length`` and an ``analysis_quality.end_treatment`` block.

Only the missing presentation fields are derived here.  Measured geometry
(``outer_2d`` / ``outline_3d`` / perimeter / wall) is passed through untouched.
"""
from __future__ import annotations

import bisect
import math
import os
import statistics
from typing import Any, Iterable, Optional, Sequence

_DEFAULT_END_METHOD = "c1"


def _number(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _sparse_sections(sections: Sequence[dict], step_mm: float) -> list[dict]:
    """Mirror ``sparse_indices_by_arc_length`` on the contoured stations.

    Only rows carrying a real 3D outline qualify: interpolated/end rows reuse a
    neighbour's contour and must not masquerade as independent viewport
    samples.
    """
    contoured = [
        s for s in sections
        if isinstance(s, dict) and s.get("outline_3d") and not s.get("straight_fill")
    ]
    if not contoured:
        return []
    step = float(step_mm) if step_mm and float(step_mm) > 0 else 25.0
    lengths = []
    for row in contoured:
        value = _number(row.get("cumulative_length"))
        lengths.append(value if value is not None else 0.0)
    if lengths[-1] <= 0:
        return []
    total = lengths[-1]
    selected = [0]
    target = step
    last = 0
    while target < total:
        index = bisect.bisect_left(lengths, target)
        index = min(index, len(contoured) - 1)
        if index != last:
            selected.append(index)
            last = index
        target += step
    if selected[-1] != len(contoured) - 1:
        selected.append(len(contoured) - 1)

    out: list[dict] = []
    for index in selected:
        row = contoured[index]
        outline = row.get("outline_3d") or []
        closed = [list(point) for point in outline]
        if closed:
            closed.append(list(closed[0]))
        out.append({
            "position": row.get("position"),
            "perimeter": row.get("perimeter"),
            "wall_thickness": row.get("wall_thickness"),
            "cumulative_length": row.get("cumulative_length"),
            "index": row.get("index", index),
            "outline": closed,
        })
    return out


def _polygon_length(points: Sequence[Sequence[float]]) -> float:
    if len(points) < 3:
        return 0.0
    total = 0.0
    prev = points[-1]
    for point in points:
        try:
            total += math.hypot(float(point[0]) - float(prev[0]),
                                float(point[1]) - float(prev[1]))
        except (TypeError, ValueError, IndexError):
            return 0.0
        prev = point
    return total


def _polygon_area(points: Sequence[Sequence[float]]) -> float:
    area = 0.0
    for i, point in enumerate(points):
        nxt = points[(i + 1) % len(points)]
        area += float(point[0]) * float(nxt[1]) - float(nxt[0]) * float(point[1])
    return abs(area) * 0.5


def _cross(o, a, b) -> float:
    return ((a[0] - o[0]) * (b[1] - o[1])
            - (a[1] - o[1]) * (b[0] - o[0]))


def _convex_hull(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    """Andrew monotone chain.  Returns CCW vertices without a closing point."""
    unique = set()
    for point in points:
        try:
            x = float(point[0])
            y = float(point[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            unique.add((round(x, 9), round(y, 9)))
    pts = sorted(unique)
    if len(pts) <= 2:
        return pts
    lower: list[tuple[float, float]] = []
    for point in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], point) <= 0:
            lower.pop()
        lower.append(point)
    upper: list[tuple[float, float]] = []
    for point in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], point) <= 0:
            upper.pop()
        upper.append(point)
    return lower[:-1] + upper[:-1]


def _repair_contour(points, expected: float):
    """Replace an over-long GPU ring by its convex hull when the hull matches.

    The GPU ring assembler inserts planar cap/rim chords at the flared end of
    2052-2 (stations 5-17).  The exact per-face perimeter is still correct, but
    the assembled polygon retraces an inward detour: 126.6 mm vs the true
    98.0 mm.  For these convex tube sections the convex hull reproduces the
    exact perimeter (and OCP's contour), so repairing is safe and auditable.
    A genuinely concave section has a hull length that does not match the
    exact perimeter and is left untouched.
    """
    if not isinstance(points, (list, tuple)) or len(points) < 4:
        return None
    current = _polygon_length(points)
    if current <= expected + max(0.2, expected * 0.005):
        return None
    hull = _convex_hull(points)
    if len(hull) < 3:
        return None
    hull_length = _polygon_length(hull)
    if abs(hull_length - expected) > max(0.15, expected * 0.003):
        return None
    return [[float(x), float(y)] for x, y in hull], current, hull_length


def _outline_from_2d(section: dict, points: Sequence[Sequence[float]]):
    position = section.get("position")
    basis_u = section.get("basis_u")
    basis_v = section.get("basis_v")
    if not (isinstance(position, (list, tuple)) and len(position) == 3
            and isinstance(basis_u, (list, tuple)) and len(basis_u) == 3
            and isinstance(basis_v, (list, tuple)) and len(basis_v) == 3):
        return None
    return [
        [float(position[i]) + float(point[0]) * float(basis_u[i])
         + float(point[1]) * float(basis_v[i]) for i in range(3)]
        for point in points
    ]


def _repair_section(section: dict) -> Optional[dict]:
    repaired = None
    for side in ("outer", "inner"):
        key = f"{side}_2d"
        perimeter_key = "perimeter" if side == "outer" else "inner_perimeter"
        expected = _number(section.get(perimeter_key))
        points = section.get(key)
        if expected is None or expected <= 0 or not points:
            continue
        result = _repair_contour(points, expected)
        if result is None:
            continue
        hull, original_length, hull_length = result
        if repaired is None:
            repaired = dict(section)
        repaired[key] = hull
        outline_key = "outline_3d" if side == "outer" else "inner_outline_3d"
        outline = _outline_from_2d(section, hull)
        if outline is not None:
            repaired[outline_key] = outline
        repairs = dict(repaired.get("gpu_contour_repair") or {})
        repairs[side] = {
            "original_length_mm": round(original_length, 4),
            "hull_length_mm": round(hull_length, 4),
            "perimeter_mm": round(expected, 4),
        }
        repaired["gpu_contour_repair"] = repairs
    if repaired is None:
        return None
    try:
        repaired["wall_area"] = abs(
            _polygon_area(repaired["outer_2d"])
            - _polygon_area(repaired["inner_2d"]))
    except (KeyError, TypeError, ValueError):
        pass
    return repaired


def _wall_stats(sections: Iterable[dict]) -> dict:
    walls = []
    for section in sections:
        value = _number((section or {}).get("wall_thickness"))
        if value is not None and value > 0:
            walls.append(value)
    if not walls:
        return {"median_mm": None, "mean_mm": None, "min_mm": None,
                "max_mm": None, "count": 0}
    return {
        "median_mm": float(statistics.median(walls)),
        "mean_mm": float(statistics.fmean(walls)),
        "min_mm": float(min(walls)),
        "max_mm": float(max(walls)),
        "count": len(walls),
    }


def _end_method(end_treatment: Any) -> str:
    if isinstance(end_treatment, dict):
        method = end_treatment.get("shape_extrapolation")
    elif isinstance(end_treatment, str):
        method = end_treatment
    else:
        method = None
    method = str(method or _DEFAULT_END_METHOD).strip().lower()
    return method if method in ("c1", "v1") else _DEFAULT_END_METHOD


def _end_options(end_treatment: Any) -> dict:
    source = end_treatment if isinstance(end_treatment, dict) else {}
    return {
        "shape_extrapolation": _end_method(end_treatment),
        "start_trim_mm": source.get("start_trim_mm"),
        "end_trim_mm": source.get("end_trim_mm"),
        "fit_window_mm": source.get("fit_window_mm", 10),
    }


def _unsupported_end_options(end_treatment: Any) -> Optional[str]:
    """The C++ engine supports c1/v1 only, with its fixed 10 mm fit window.

    Non-default trim/window values are relatively rare; rather than silently
    ignoring them, make the caller fall back to the native engine.
    """
    if not isinstance(end_treatment, dict):
        return None
    for key in ("start_trim_mm", "end_trim_mm"):
        if end_treatment.get(key) not in (None, ""):
            return key
    try:
        window = float(end_treatment.get("fit_window_mm", 10) or 10)
    except (TypeError, ValueError):
        return "fit_window_mm"
    if abs(window - 10.0) > 1e-6:
        return "fit_window_mm"
    return None


def _extrapolated_meta(sections: Sequence[dict], method: str) -> dict:
    starts: list[float] = []
    ends: list[float] = []
    start_anchor = None
    end_anchor = None
    for section in sections:
        if not isinstance(section, dict):
            continue
        if section.get("measurement_status") != "extrapolated":
            continue
        value = _number(section.get("cumulative_length"))
        if value is None:
            continue
        side = section.get("extrapolation_side")
        anchor = _number(section.get("extrapolation_anchor_mm"))
        if side == "start":
            starts.append(value)
            if anchor is not None:
                start_anchor = anchor if start_anchor is None else max(start_anchor, anchor)
        elif side == "end":
            ends.append(value)
            if anchor is not None:
                end_anchor = anchor if end_anchor is None else min(end_anchor, anchor)
    start_trim = max(0.0, start_anchor - min(starts)) if starts and start_anchor is not None else 0.0
    end_trim = max(0.0, max(ends) - end_anchor) if ends and end_anchor is not None else 0.0
    count = len(starts) + len(ends)
    return {
        "method": ("c1_shape_extrapolation_v1" if method == "c1"
                   else "linear_end_extrapolation_v1"),
        "options": {
            "shape_extrapolation": method,
            "start_trim_mm": None,
            "end_trim_mm": None,
            "fit_window_mm": 10,
        },
        "extrapolated_station_count": count,
        "extrapolated_end_lengths_mm": [round(start_trim, 4), round(end_trim, 4)],
        "service_note": "端部由 GPU 服务内的 C++ 端部处理生成",
    }


def to_analysis_payload(
    raw: dict,
    *,
    sparse_step_mm: float = 25.0,
    end_treatment: Any = None,
    source_path: str = "",
    service_meta: Optional[dict] = None,
) -> dict:
    """Build an ``analyze_tube``-compatible payload from native GPU output."""
    if not isinstance(raw, dict):
        raise ValueError("GPU measurement payload is not an object")
    raw_sections = raw.get("sections_full")
    if not isinstance(raw_sections, list) or not raw_sections:
        raise ValueError("GPU measurement payload has no sections_full")

    # Copy only the sections whose ring contour needs repair; measured
    # perimeter / wall values are never touched.
    sections: list[dict] = []
    repaired_sections = 0
    for section in raw_sections:
        fixed = _repair_section(section) if isinstance(section, dict) else None
        if fixed is None:
            sections.append(section)
        else:
            sections.append(fixed)
            repaired_sections += 1

    # Compact service output omits the 3D outlines; rebuild them exactly from
    # outer_2d/inner_2d + position/basis_u/basis_v.  If the engine already sent
    # them (omit_3d_outlines=false), keep them untouched.
    reconstructed = 0
    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            continue
        updated = None
        for side in ("outer", "inner"):
            outline_key = "outline_3d" if side == "outer" else "inner_outline_3d"
            points = section.get(f"{side}_2d")
            if section.get(outline_key) or not points:
                continue
            outline = _outline_from_2d(section, points)
            if outline is None:
                continue
            if updated is None:
                updated = dict(section)
            updated[outline_key] = outline
        if updated is not None:
            sections[index] = updated
            reconstructed += 1

    method = _end_method(end_treatment)
    quality = dict(raw.get("analysis_quality") or {})
    end_meta = _extrapolated_meta(sections, method)
    quality.update({
        "engine": quality.get("engine") or "native_brep_cpp_v1",
        "backend": "gpu_service",
        "center_definition": "outer_area_centroid_of_normal_sections",
        "centroid_method": "exact_bspline_plane_intersection_on_gpu",
        "thickness_definition": "section_plane_shortest_distance_outer_to_inner",
        "thickness_summary": "measured_per_section_contour",
        "contour_deflection_mm": quality.get("deflection_mm", 0.003),
        "station_step_mm": quality.get("station_step_mm"),
        "measurement_station_step_mm": quality.get("station_step_mm"),
        "coverage_ratio": 1.0,
        "end_treatment": end_meta,
        "extrapolated_station_count": end_meta["extrapolated_station_count"],
        "extrapolated_end_lengths_mm": end_meta["extrapolated_end_lengths_mm"],
        "rejected_sections": quality.get("rejected_sections") or [],
        "review_station_count": 0,
        "max_normal_deviation_deg": None,
        "max_centroid_residual_mm": None,
        "requires_review": False,
        "warnings": list(quality.get("warnings") or []),
    })
    if reconstructed:
        quality["geometry_mode"] = "2d+frame"
        quality["reconstructed_outline_count"] = reconstructed
    if repaired_sections:
        quality["contour_repair_count"] = repaired_sections
        quality["warnings"].append(
            f"{repaired_sections} 个截面的 GPU 拼环轮廓含多余端盖弦段，"
            "已按凸包修复（精确周长/壁厚未改）")
    if not quality.get("elapsed_seconds"):
        quality["elapsed_seconds"] = (service_meta or {}).get("elapsed_s")
    if service_meta:
        quality["gpu_service"] = dict(service_meta)
        if repaired_sections:
            quality["gpu_service"]["contour_repairs"] = repaired_sections

    center_length = _number(raw.get("center_line_length")) or 0.0
    endpoint_length = _number(raw.get("centerline_endpoint_length"))
    if endpoint_length is None:
        endpoint_length = center_length
    bounding_box = raw.get("bounding_box")
    if not isinstance(bounding_box, list) or len(bounding_box) != 6:
        bounding_box = []

    payload = {
        "algorithm": raw.get("algorithm") or "A",
        "source_format": "stp",
        "analysis_quality": quality,
        "sections_full": sections,
        "sections": _sparse_sections(sections, sparse_step_mm),
        "center_line_points": raw.get("center_line_points") or [],
        "center_line_length": center_length,
        "centerline_endpoint_length": endpoint_length,
        "actual_z_length": endpoint_length,
        "bounding_box": bounding_box,
        "volume": _number(raw.get("volume")) or 0.0,
        "wall_thickness_stats": _wall_stats(sections),
        "engine": quality.get("engine"),
        "station_step_mm": quality.get("station_step_mm"),
    }
    if source_path:
        payload["source_step"] = os.path.basename(source_path)
    return payload


def custom_planes_to_analysis_payload(
    raw: dict,
    *,
    planes: Sequence[dict],
    source_path: str = "",
    service_meta: Optional[dict] = None,
) -> dict:
    """Convert custom-plane output and retain a one-to-one request/result table."""
    if not isinstance(raw, dict) or raw.get("mode") != "custom_planes":
        raise ValueError("GPU 响应不是 custom_planes 测量结果")
    rows = raw.get("sections")
    if not isinstance(rows, list) or len(rows) != len(planes):
        raise ValueError("GPU 自定义平面结果数量与请求不一致")
    by_index = {}
    ordered_valid = []
    combined = []
    for index, (request, row) in enumerate(zip(planes, rows)):
        if not isinstance(row, dict) or int(row.get("index", index)) != int(request["index"]):
            raise ValueError("GPU 自定义平面结果 index 与请求不一致")
        item = dict(row)
        item.setdefault("cumulative_length", float(request["s"]))
        item["valid"] = bool(row.get("valid", False))
        if item["valid"]:
            ordered_valid.append(item)
            by_index[int(request["index"])] = item
        combined.append(item)
    native = dict(raw)
    native["sections_full"] = ordered_valid
    native.pop("sections", None)
    payload = to_analysis_payload(
        native,
        sparse_step_mm=25.0,
        end_treatment=None,
        source_path=source_path,
        service_meta=service_meta,
    ) if ordered_valid else {
        "algorithm": raw.get("algorithm") or "CUSTOM",
        "source_format": "stp",
        "analysis_quality": dict(raw.get("analysis_quality") or {}),
        "sections_full": [], "sections": [], "center_line_points": [],
        "center_line_length": 0.0, "centerline_endpoint_length": 0.0,
        "actual_z_length": 0.0, "bounding_box": raw.get("bounding_box") or [],
        "volume": _number(raw.get("volume")) or 0.0,
        "wall_thickness_stats": _wall_stats([]),
    }
    quality = payload["analysis_quality"]
    quality.update({
        "mode": "custom_planes",
        "backend": "gpu_service",
        "requested_station_count": len(planes),
        "valid_station_count": len(ordered_valid),
        "coverage_ratio": len(ordered_valid) / max(1, len(planes)),
        "extrapolated_station_count": 0,
        "extrapolated_end_lengths_mm": [0.0, 0.0],
        "end_treatment": {
            "method": "none", "ends": [], "extrapolated_station_count": 0,
            "extrapolated_end_lengths_mm": [0.0, 0.0],
        },
    })
    converted_by_index = {}
    for row in payload["sections_full"]:
        converted_by_index[int(row["index"])] = row
    result_rows = []
    for request, original in zip(planes, combined):
        request_index = int(request["index"])
        if request_index in converted_by_index:
            result_rows.append(converted_by_index[request_index])
        else:
            result_rows.append({
                "index": request_index,
                "cumulative_length": float(request["s"]),
                "valid": False,
                "reason": original.get("reason") or "no_valid_two_loop_section",
                "position": list(request["origin"]),
                "normal": list(request["normal"]),
            })
    payload["custom_plane_results"] = result_rows
    return payload
