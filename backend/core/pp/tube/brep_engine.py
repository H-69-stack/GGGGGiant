"""STEP tube analysis using native boundary-representation plane intersections."""
from __future__ import annotations

import logging
import time
from collections import Counter

import numpy as np
from scipy.interpolate import CubicSpline
from scipy.signal import savgol_filter

from .brep_sections import read_shape, shape_points, section_shape
from .geometry import pca_long_axis, orthonormal_basis, sparse_indices_by_arc_length

logger = logging.getLogger(__name__)


def _progress(cb, pct, msg):
    if cb:
        cb(int(pct), str(msg))


def _arc(points):
    return np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]


def _fit(points, axis, origin):
    """Smooth only at the local 15-25 mm scale; never flatten either end."""
    t = (points - origin) @ axis
    order = np.argsort(t)
    t, points = t[order], points[order]
    keep = np.r_[True, np.diff(t) > 1e-5]
    t, points = t[keep], points[keep]
    if len(t) < 4:
        raise ValueError("有效闭合截面不足，无法构建中心线")
    w = min(5, len(t) if len(t) % 2 else len(t) - 1)
    smoothed = savgol_filter(points, w, 3, axis=0) if w >= 5 else points
    # Keep the independent axial coordinate unchanged after smoothing.
    smoothed += ((t - (smoothed - origin) @ axis)[:, None]) * axis
    return CubicSpline(t, smoothed), t


def verify_section_normals(sections):
    """Measure normal consistency without feeding dense derivative noise back.

    The centerline is regularized in the coarse spline pass. Repeatedly feeding
    1 mm centroid derivatives into planes is unstable on asymmetric flares.
    Keep measurements unchanged and expose unresolved stations instead.
    """
    pts = np.array([s['position'] for s in sections])
    arc = _arc(pts)
    tangent = np.zeros_like(pts)
    for i in range(len(pts)):
        start = max(0, min(i - 4, len(pts) - 9))
        stop = min(len(pts), start + 9)
        tangent[i] = np.polyfit(arc[start:stop] - arc[i], pts[start:stop], 3)[-2]
    tangent /= np.maximum(np.linalg.norm(tangent, axis=1)[:, None], 1e-12)
    angles = np.degrees(np.arccos(np.clip(np.abs(np.sum(np.array([s['normal'] for s in sections]) * tangent, axis=1)), 0, 1)))
    for s, angle in zip(sections, angles):
        s['normal_deviation_deg'] = float(angle)
    return {'max_normal_deviation_deg': float(max(angles)),
            'p95_normal_deviation_deg': float(np.percentile(angles, 95))}


def _section_needs_review(section):
    return (section.get('normal_deviation_deg', 0) > 2.
            or section['wall_thickness_min'] < .1 * section['wall_thickness']
            or section['centroid_residual_mm'] > .2)


def trim_unreliable_ends(sections):
    """Do not report a cap-clipped/unstable end as a normal tube measurement."""
    removed = []
    for side in (0, -1):
        # Only a local boundary correction; never repeat the old 20% flattening.
        for _ in range(10):
            if len(sections) < 10 or not _section_needs_review(sections[side]):
                break
            removed.append(sections.pop(side))
    for s in sections:
        if _section_needs_review(s):
            s['measurement_status'] = 'needs_review'
    return removed


def finalize_section_quality(sections, rejected, axis):
    """Quality applies to the retained measurement interval after end trimming.

    Failures beyond that interval remain in the diagnostic record, but are not
    internal missing sections. Recompute endpoint derivatives using only the
    retained centers so discarded end geometry cannot taint their normals.
    """
    quality = verify_section_normals(sections)
    for section in sections:
        section['measurement_status'] = 'needs_review' if _section_needs_review(section) else 'measured'
    projection = np.asarray([s['position'] for s in sections]) @ np.asarray(axis)
    low, high = projection.min(), projection.max()
    internal, excluded = [], []
    for failure in rejected:
        t = np.asarray(failure['position']) @ np.asarray(axis)
        (internal if low-1e-6 <= t <= high+1e-6 else excluded).append(failure)
    return quality, internal, excluded


def section_record(sec, predicted):
    thickness = sec["thickness"]
    return {
        "position": sec["center"].tolist(), "normal": sec["normal"].tolist(),
        "basis_u": sec["basis_u"].tolist(), "basis_v": sec["basis_v"].tolist(),
        "perimeter": float(sec["perimeter"]), "inner_perimeter": float(sec["inner_perimeter"]),
        "equivalent_diameter": float(sec["perimeter"] / np.pi),
        "wall_thickness": thickness["median_mm"],
        "wall_thickness_min": thickness["min_mm"], "wall_thickness_max": thickness["max_mm"],
        "wall_thickness_mean": thickness["mean_mm"],
        "wall_area": float(sec["outer_area"] - sec["inner_area"]),
        "centroid_residual_mm": float(np.linalg.norm(sec["center"] - predicted)),
        "measurement_status": "measured", "thickness_sample_count": thickness["sample_count"],
        "contour_repairs": sec["contour_repairs"],
        "plane_offset_mm": sec.get("plane_offset_mm", 0.),
        "intersection_fuzzy_mm": sec.get("intersection_fuzzy_mm", 0.),
        "outer_2d": sec["outer_2d"].tolist(), "inner_2d": sec["inner_2d"].tolist(),
        "outline_3d": sec["outline_3d"].tolist(), "inner_outline_3d": sec["inner_outline_3d"].tolist(),
    }


def recover_missing_sections(shape, sections):
    """Re-cut gaps with finer CAD contours; never interpolate measurements."""
    recovered, failed, rows = 0, [], []
    for i, row in enumerate(sections):
        if i:
            previous = sections[i - 1]
            gap = np.linalg.norm(np.array(row["position"]) - previous["position"])
            if gap > 1.6:
                for ratio in np.linspace(0., 1., int(round(gap)) + 1)[1:-1]:
                    p = (1 - ratio) * np.array(previous["position"]) + ratio * np.array(row["position"])
                    n = (1 - ratio) * np.array(previous["normal"]) + ratio * np.array(row["normal"])
                    sec = section_shape(shape, p, n, deflection=.0005)
                    if sec["valid"]:
                        value = section_record(sec, p)
                        if 'cumulative_length' in previous and 'cumulative_length' in row:
                            value['cumulative_length'] = float((1-ratio)*previous['cumulative_length']+ratio*row['cumulative_length'])
                        value["recovered_station"] = True
                        rows.append(value)
                        recovered += 1
                    else:
                        failed.append({"position": p.tolist(), "normal": n.tolist(), "reason": sec["reason"]})
        rows.append(row)
    return rows, failed, recovered


def analyze_brep_tube(file_path, *, algorithm="A", sparse_step_mm=25., progress_callback=None, end_treatment=None):
    started = time.monotonic()
    _progress(progress_callback, 2, "读取 STP 原生曲面...")
    shape = read_shape(file_path)
    pts = shape_points(shape)
    origin = pts.mean(axis=0)
    axis = pca_long_axis(pts) if algorithm.upper() == "A" else np.array([0., 0., 1.])
    # Deterministic orientation; large-perimeter end is selected after measurement.
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    projection = (pts - origin) @ axis
    lo, hi = float(projection.min()), float(projection.max())
    if hi - lo < 5:
        raise ValueError("模型轴向范围不足 5 mm；B 算法需要模型主轴沿 Z 轴")
    grid = np.linspace(lo + .05, hi - .05, max(8, int(np.ceil((hi - lo) / 5)) + 1))
    seed = []
    for i, t in enumerate(grid):
        sec = section_shape(shape, origin + t * axis, axis, details=False)
        if sec["valid"]:
            seed.append(sec["center"])
        if i % 10 == 0:
            _progress(progress_callback, 5 + 20 * i / len(grid), f"原生截面定位 {i + 1}/{len(grid)}")
    if len(seed) < 4:
        raise ValueError("找不到足够的双闭环截面；请检查管件是否中空、封闭或轴向选择是否正确")
    spline, ts = _fit(np.asarray(seed), axis, origin)
    iteration_shift = []
    for iteration in range(3):
        refined = []
        shifts = []
        # Include the boundary neighbourhood: normal cuts can recover portions
        # missed by the initial global-axis planes at slanted end faces.
        for i, t in enumerate(grid):
            p = spline(t)
            tangent = spline(t, 1)
            sec = section_shape(shape, p, tangent, details=False)
            if sec["valid"]:
                refined.append(sec["center"])
                shifts.append(float(np.linalg.norm(sec["center"] - p)))
            if i % 20 == 0:
                _progress(progress_callback, 25 + iteration * 10 + 10 * i / len(grid),
                          f"中心线法向校正 {iteration + 1}/3：{i + 1}/{len(grid)}")
        spline, ts = _fit(np.asarray(refined), axis, origin)
        iteration_shift.append(float(max(shifts)) if shifts else None)
    # First measure complete rings; the final end-treatment stage explicitly
    # restores missing end stations and labels their values as extrapolated.
    start, end = float(ts[0]), float(ts[-1])
    for side in (-1, 1):
        boundary = start if side < 0 else end
        for t in np.arange(boundary + side * .25, (lo if side < 0 else hi), side * .25):
            if not section_shape(shape, spline(t), spline(t, 1), details=False)["valid"]:
                break
            if side < 0:
                start = float(t)
            else:
                end = float(t)
    dense_t = np.linspace(start, end, max(10, int((end - start) * 4) + 1))
    dense_pts = spline(dense_t)
    arc = _arc(dense_pts)
    stations = np.r_[np.arange(0., arc[-1], 1.), arc[-1]]
    target_t = np.interp(stations, arc, dense_t)
    sections = []
    rejected = []
    for i, t in enumerate(target_t):
        predicted = spline(t)
        normal = spline(t, 1)
        sec = section_shape(shape, predicted, normal)
        if not sec["valid"]:
            rejected.append({"requested_length_mm": float(stations[i]), "reason": sec["reason"],
                             "position": predicted.tolist(), "normal": (normal / np.linalg.norm(normal)).tolist()})
            continue
        entry = section_record(sec, predicted)
        entry['cumulative_length'] = float(stations[i])
        sections.append(entry)
        if i % 20 == 0:
            _progress(progress_callback, 56 + 42 * i / len(target_t), f"精确截面测量 {i + 1}/{len(target_t)}")
    if len(sections) < 4:
        raise ValueError("法向截面测量失败：有效截面不足")
    _progress(progress_callback, 98, "校核局部中心线法向与实际截面...")
    original_rejected = rejected
    sections, rejected, recovered = recover_missing_sections(shape, sections)
    for failure in original_rejected:
        if min(np.linalg.norm(np.array(s['position'])-failure['position']) for s in sections) > .55:
            if not any(np.linalg.norm(np.array(r['position'])-failure['position']) < .55 for r in rejected):
                rejected.append(failure)
    normal_quality = verify_section_normals(sections)
    for section in sections:
        section['measurement_status'] = 'needs_review' if _section_needs_review(section) else 'measured'
    from .end_treatment import complete_ends, planar_end_faces
    planes = planar_end_faces(shape, axis)
    if planes is None:
        planes = [dict(point=(origin+t*axis).tolist(), normal=axis.tolist(), source='axial_support_plane') for t in (lo, hi)]
    if np.mean([s["perimeter"] for s in sections[-10:]]) > np.mean([s["perimeter"] for s in sections[:10]]) + 1e-5:
        reference_last = sections[-1]['cumulative_length']
        sections.reverse()
        planes.reverse()
        for s in sections:
            s['cumulative_length'] = reference_last-s['cumulative_length']
            s["normal"] = (-np.array(s["normal"])).tolist()
            s["basis_v"] = (-np.array(s["basis_v"])).tolist()
            for key in ("outer_2d", "inner_2d"):
                s[key] = [[x, -y] for x, y in s[key]]
    sections, end_info = complete_ends(sections, planes, end_treatment)
    centerline = np.array([s["position"] for s in sections])
    lengths = np.array([s['cumulative_length'] for s in sections])
    measured = [s for s in sections if s['measurement_status'] != 'extrapolated']
    limits = sorted([np.dot(measured[0]['position'], axis), np.dot(measured[-1]['position'], axis)])
    excluded_rejections = [r for r in rejected if not limits[0]-1e-6 <= np.dot(r['position'], axis) <= limits[1]+1e-6]
    rejected = [r for r in rejected if limits[0]-1e-6 <= np.dot(r['position'], axis) <= limits[1]+1e-6]
    normal_quality['max_normal_deviation_deg'] = max(s.get('normal_deviation_deg', 0) for s in measured)
    normal_quality['p95_normal_deviation_deg'] = float(np.percentile([s.get('normal_deviation_deg', 0) for s in measured], 95))
    sparse = []
    for i in sparse_indices_by_arc_length(lengths, step_mm=sparse_step_mm):
        s = sections[i]
        sparse.append({k: s[k] for k in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")}
                      | {"outline": s["outline_3d"] + [s["outline_3d"][0]]})
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop)
    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    wt = np.array([s["wall_thickness"] for s in sections])
    residual = max(s["centroid_residual_mm"] for s in measured)
    excluded = [e['trim_length_mm'] for e in end_info['ends']]
    warnings = [f"两端舍弃并线性外推 {excluded[0]:.2f} / {excluded[1]:.2f} mm，补齐 {end_info['extrapolated_station_count']} 个站位；长度坐标保持完整，外推值已单独标记。"]
    if rejected:
        warnings.append(f"有效范围内 {len(rejected)} 个截面测量失败；保留缺测记录，不填造数值。")
    if residual > .2:
        warnings.append(f"中心线法向迭代最大残差 {residual:.3f} mm，需复核局部造型。")
    review_count = sum(s['measurement_status'] == 'needs_review' for s in sections)
    if review_count:
        warnings.append(f"{review_count} 个截面的法向或最薄壁位置需人工复核，不能直接用于工艺计算。")
    quality = {
        "engine": "native_brep_v1", "center_definition": "outer_area_centroid_of_normal_sections",
        "post_trim_quality_version": 3,
        "end_treatment": end_info,
        "centroid_method": "CAD_intersection_contour_area_at_0.003mm_deflection",
        "thickness_definition": "section_plane_shortest_distance_outer_to_inner",
        "thickness_summary": "median_of_192_uniform_outer_arc_samples",
        "contour_deflection_mm": .003, "station_step_mm": 1.,
        "extrapolated_end_lengths_mm": excluded, "axial_span_mm": hi - lo,
        "coverage_ratio": 1., "rejected_sections": rejected,
        "excluded_end_rejections": excluded_rejections,
        "recovered_stations": recovered,
        "rejection_counts": dict(Counter(s["reason"] for s in rejected)),
        "max_centroid_residual_mm": residual, "iteration_max_shift_mm": iteration_shift,
        "warnings": warnings, "requires_review": bool(review_count or rejected),
        "unreliable_end_stations_removed": 0,
        "extrapolated_station_count": end_info['extrapolated_station_count'],
        "geometric_centerline_length_mm": float(_arc(centerline)[-1]),
        "review_station_count": review_count,
        "elapsed_seconds": time.monotonic() - started,
        **normal_quality,
    }
    _progress(progress_callback, 100, "STP 原生截面分析完成")
    return {"algorithm": algorithm.upper(), "source_format": "stp", "analysis_quality": quality,
            "sections_full": sections, "sections": sparse, "center_line_points": centerline.tolist(),
            "center_line_length": float(lengths[-1]),
            "centerline_endpoint_length": float(np.linalg.norm(centerline[-1] - centerline[0])),
            "actual_z_length": float(np.linalg.norm(centerline[-1] - centerline[0])),
            "bounding_box": list(bbox.Get()), "volume": abs(float(prop.Mass())),
            "wall_thickness_stats": {"median_mm": float(np.median(wt)), "mean_mm": float(wt.mean()),
                                     "min_mm": float(wt.min()), "max_mm": float(wt.max()), "count": len(wt)}}
