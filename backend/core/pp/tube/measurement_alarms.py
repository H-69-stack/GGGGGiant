"""Post-measurement quality alarms.

Two alarm families are produced from measurement results (never before the
measurement completes):

* ``WALL_THICKNESS_ABRUPT_JUMP`` — an adjacent measured-station wall change
  reaches :data:`WALL_JUMP_THRESHOLD_MM`.  This check applies to every
  algorithm and every section list produced by the tube engines.
* Algorithm-B end-face alarms — B uses fixed-X stations, so its applicability
  depends on both ends being a single annular planar CAD face perpendicular to
  X.  When that premise is broken, B still completes its measurement (the
  output is reference data only) and the result carries an explicit alarm
  naming the end and the geometric reason.  Algorithms A/C do not emit these
  alarms.

The public dictionaries are deliberately JSON-serialisable: they are stored in
``analysis_quality.alarms`` inside the measurement payload and are safe to
persist in the tube database.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

import math
import numpy as np


WALL_JUMP_THRESHOLD_MM = 0.05
B_END_FACE_TILT_LIMIT_DEG = 2.0

CODE_WALL_JUMP = "WALL_THICKNESS_ABRUPT_JUMP"
CODE_B_END_FACE_NONSTANDARD = "B_END_FACE_NOT_DOUBLE_RING_PLANAR"
CODE_B_END_FACE_TILT = "B_END_FACE_TILT_OVER_LIMIT"

_SIDE_LABEL = {"small": "小径端", "large": "大径端"}
_EXCLUDED_STATUSES = {"extrapolated", "interpolated", "missing", "rejected", "failed", "empty"}
_EXCLUDED_SOURCES = {"interpolated", "straight_fill", "extrapolated", "hole_interpolated"}
HOLE_GAP_MAX_MM = 30.0


def _r(value: Any, digits: int = 6) -> float:
    return round(float(value), digits)


def _station_is_valid_measurement(row: dict) -> bool:
    """True for a real measured station (including flagged ``needs_review``).

    Extrapolated / interpolated / straight-fill rows are not independent
    readings and must not create or hide an abrupt wall jump.
    """
    if not isinstance(row, dict) or row.get("straight_fill"):
        return False
    status = str(row.get("measurement_status") or "").strip().lower()
    if status and status not in ("measured", "needs_review"):
        return False
    if status in _EXCLUDED_STATUSES:
        return False
    source = str(row.get("station_source") or "").strip().lower()
    if source in _EXCLUDED_SOURCES:
        return False
    try:
        wall = float(row.get("wall_thickness"))
    except (TypeError, ValueError):
        return False
    return math.isfinite(wall)


def detect_wall_thickness_jumps(
    sections: Optional[Iterable[dict]],
    *,
    threshold_mm: float = WALL_JUMP_THRESHOLD_MM,
) -> list[dict]:
    """Return one structured alarm per abrupt adjacent measured-station jump."""
    if not sections:
        return []
    measured: list[tuple[float, int, float, str, str]] = []
    for index, row in enumerate(sections):
        if not _station_is_valid_measurement(row):
            continue
        try:
            s = float(row.get("cumulative_length"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(s):
            continue
        wall = float(row.get("wall_thickness"))
        status = str(row.get("measurement_status") or "measured")
        source = str(row.get("station_source") or "")
        measured.append((s, index, wall, status, source))
    measured.sort(key=lambda item: (item[0], item[1]))

    # 收集被 hole_interpolated 桥接覆盖的轴向区间：用户已确认 ≤ 30 mm 销孔/腰型孔自动平滑补齐，
    # 跳过插值点后不得直接拿孔两侧实测站做单站跳变对比而误报壁厚突变。
    hole_s_values: list[float] = []
    for row in sections:
        if isinstance(row, dict) and (
            row.get("hole_interpolated")
            or str(row.get("station_source") or "").strip().lower() == "hole_interpolated"
        ):
            try:
                sv = float(row.get("cumulative_length"))
                if math.isfinite(sv):
                    hole_s_values.append(sv)
            except (TypeError, ValueError):
                pass

    alarms: list[dict] = []
    for left, right in zip(measured, measured[1:]):
        s0, i0, t0, st0, src0 = left
        s1, i1, t1, st1, src1 = right
        gap_mm = s1 - s0
        if gap_mm <= HOLE_GAP_MAX_MM + 1e-6 and any(s0 - 1e-6 < hs < s1 + 1e-6 for hs in hole_s_values):
            continue
        delta = t1 - t0
        if abs(delta) + 1e-12 < float(threshold_mm):
            continue
        relative_pct = (delta / t0 * 100.0) if abs(t0) > 1e-12 else None
        rel_text = f"（{relative_pct:+.2f}%）" if relative_pct is not None else ""
        reason = (
            f"实测壁厚在轴向 s={s0:.2f}→{s1:.2f} mm 的相邻有效实测站之间由 "
            f"{t0:.4f} mm 变为 {t1:.4f} mm，单站变化 {delta:+.4f} mm{rel_text}，"
            f"绝对变化量超过阈值 {float(threshold_mm):.2f} mm，判定为中途突变（疑似测量异常），"
            f"请复核这两个站位附近的原始截面/轮廓数据。"
        )
        alarms.append({
            "code": CODE_WALL_JUMP,
            "category": "wall_thickness",
            "level": "danger",
            "requires_review": True,
            "title": "实测壁厚中途突变（需复核）",
            "reason": reason,
            "evidence": {
                "threshold_mm": _r(threshold_mm, 4),
                "from_index": int(i0),
                "to_index": int(i1),
                "from_s_mm": _r(s0, 4),
                "to_s_mm": _r(s1, 4),
                "station_gap_mm": _r(s1 - s0, 4),
                "from_wall_mm": _r(t0, 6),
                "to_wall_mm": _r(t1, 6),
                "delta_mm": _r(delta, 6),
                "abs_delta_mm": _r(abs(delta), 6),
                "relative_change_pct": None if relative_pct is None else _r(relative_pct, 3),
                "from_status": st0,
                "to_status": st1,
                "from_station_source": src0,
                "to_station_source": src1,
            },
        })
    return alarms


def _wall_alarm_suffix(alarm: dict) -> str:
    return str(alarm.get("reason") or alarm.get("title") or "").strip()


def _face_patch_evidence(face_info: dict) -> dict:
    return {
        "axial_mm": _r(face_info["axial_mm"], 4),
        "wires": int(face_info["wires"]),
        "area_mm2": _r(face_info["area_mm2"], 4),
        "normal": [_r(v, 6) for v in face_info["normal"]],
    }


def _end_face_alarm(code: str, side: str, title: str, reason: str, evidence: dict) -> dict:
    return {
        "code": code,
        "category": "end_face",
        "algorithm": "B",
        "level": "danger",
        "requires_review": True,
        "side": side,
        "side_label": _SIDE_LABEL[side],
        "title": title,
        "reason": reason,
        "evidence": evidence,
    }


def inspect_b_end_faces(shape, axis=(1.0, 0.0, 0.0)) -> dict:
    """Inspect both axial ends of a canonical STEP solid for algorithm B.

    Returns a JSON-serialisable diagnostic.  It mirrors the candidate filter
    of :func:`end_treatment.planar_end_faces` (planar, at least two wires,
    ``|normal·axis| > 0.35``) while also recording *why* an end is unsuitable.
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from .canonical import shape_bounding_box

    axis_arr = np.asarray(axis, dtype=float)
    axis_arr = axis_arr / float(np.linalg.norm(axis_arr))
    bbox = shape_bounding_box(shape)
    # Project the axis-aligned bounding box corners onto the measurement axis.
    corners = np.array([
        [x, y, z]
        for x in (bbox[0], bbox[3])
        for y in (bbox[1], bbox[4])
        for z in (bbox[2], bbox[5])
    ], dtype=float)
    projections = corners @ axis_arr
    lo, hi = float(projections.min()), float(projections.max())
    span = max(hi - lo, 1e-9)
    mid = (lo + hi) / 2.0
    end_tol = max(2.0, min(10.0, 0.01 * span))

    planar_faces: list[dict] = []
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    face_index = 0
    while ex.More():
        face_index += 1
        face = TopoDS.Face_s(ex.Current())
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            normal = np.asarray(plane.Axis().Direction().Coord(), dtype=float)
            normal = normal / max(float(np.linalg.norm(normal)), 1e-15)
            wires = 0
            wires_ex = TopExp_Explorer(face, TopAbs_WIRE)
            while wires_ex.More():
                wires += 1
                wires_ex.Next()
            prop = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, prop)
            centroid = np.asarray(prop.CentreOfMass().Coord(), dtype=float)
            axial = float(centroid @ axis_arr)
            axial_dot = abs(float(normal @ axis_arr))
            angle_deg = math.degrees(math.acos(min(1.0, max(0.0, axial_dot))))
            planar_faces.append({
                "face_index": face_index,
                "axial_mm": axial,
                "centroid": centroid,
                "wires": int(wires),
                "area_mm2": float(prop.Mass()),
                "normal": normal.tolist(),
                "angle_to_axis_deg": float(angle_deg),
                "axial_normal": bool(axial_dot > 0.35),
            })
        ex.Next()

    # 兼容对称拼合生成的左右共面半环端面（两个 wires==1 共面合并后等效为双环平面端面）
    from .end_treatment import _group_coplanar_end_patches
    patch_dicts_for_merge = [
        {
            "point": f["centroid"].tolist(),
            "normal": f["normal"],
            "area_mm2": f["area_mm2"],
            "wires": f["wires"],
            "axial_mm": f["axial_mm"],
        }
        for f in planar_faces
        if f["axial_normal"] and (f["wires"] >= 2 or f["area_mm2"] > 0.5)
    ]
    merged_end_groups = _group_coplanar_end_patches(patch_dicts_for_merge)
    candidates = []
    for g in merged_end_groups:
        gn = np.asarray(g["normal"], dtype=float)
        axial_dot = abs(float(gn @ axis_arr))
        angle_deg = math.degrees(math.acos(min(1.0, max(0.0, axial_dot))))
        gc = np.asarray(g["point"], dtype=float)
        candidates.append({
            "axial_mm": float(gc @ axis_arr),
            "wires": int(g["wires"]),
            "area_mm2": float(g["area_mm2"]),
            "normal": gn.tolist(),
            "angle_to_axis_deg": float(angle_deg),
            "axial_normal": True,
            "merged_patch_count": int(g.get("merged_patch_count", 1)),
            "split_ring_merged": bool(g.get("split_ring_merged", False)),
        })
    # B uses the lowest and highest axial candidate as its two annular ends
    # (same ordering as end_treatment.planar_end_faces).
    candidates.sort(key=lambda f: f["axial_mm"])

    def nearest_patches(side: str) -> list[dict]:
        if side == "small":
            hits = [f for f in planar_faces if f["axial_normal"] and f["axial_mm"] <= lo + end_tol]
        else:
            hits = [f for f in planar_faces if f["axial_normal"] and f["axial_mm"] >= hi - end_tol]
        return sorted(hits, key=lambda f: f["axial_mm"])

    def standard_face(side: str) -> Optional[dict]:
        if not candidates:
            return None
        if side == "small":
            eligible = [f for f in candidates if f["axial_mm"] <= mid]
            return min(eligible, key=lambda f: f["axial_mm"]) if eligible else None
        eligible = [f for f in candidates if f["axial_mm"] > mid]
        return max(eligible, key=lambda f: f["axial_mm"]) if eligible else None

    ends: dict[str, dict] = {}
    alarms: list[dict] = []
    for side in ("small", "large"):
        label = _SIDE_LABEL[side]
        std = standard_face(side)
        patches = nearest_patches(side)
        end_info: dict[str, Any] = {
            "side": side,
            "label": label,
            "standard_face": None,
            "angle_to_axis_deg": None,
            "planar_patches_near_end": [_face_patch_evidence(p) for p in patches],
            "planar_patch_count": len(patches),
            "single_wire_patch_count": sum(1 for p in patches if p["wires"] == 1),
            "issue_code": None,
        }
        if std is not None:
            angle = float(std["angle_to_axis_deg"])
            end_info["standard_face"] = _face_patch_evidence(std)
            end_info["angle_to_axis_deg"] = _r(angle, 4)
            if angle > B_END_FACE_TILT_LIMIT_DEG + 1e-12:
                end_info["issue_code"] = CODE_B_END_FACE_TILT
                reason = (
                    f"{label}虽有CAD单张双环平面端面（wire数{std['wires']}、面积{std['area_mm2']:.2f} mm²），"
                    f"但端面法向与X轴实测夹角为 {angle:.3f}°（允许不超过 {B_END_FACE_TILT_LIMIT_DEG:.1f}°），"
                    f"端面倾斜，不符合算法B对端面垂直于固定X轴的要求；算法B仍按固定X站位继续测完，"
                    f"但端部站位结果需人工复核。"
                )
                alarms.append(_end_face_alarm(
                    CODE_B_END_FACE_TILT, side,
                    f"算法B端面倾斜：{label}与X轴夹角 {angle:.2f}°（需复核）",
                    reason,
                    {
                        "tilt_limit_deg": B_END_FACE_TILT_LIMIT_DEG,
                        "angle_to_axis_deg": _r(angle, 4),
                        "standard_face": _face_patch_evidence(std),
                    },
                ))
        else:
            end_info["issue_code"] = CODE_B_END_FACE_NONSTANDARD
            patch_text = ""
            if patches:
                wire_list = "、".join(str(p["wires"]) for p in patches)
                areas = "、".join(f"{p['area_mm2']:.2f}" for p in patches)
                patch_text = (
                    f"端部轴向范围内仅检出 {len(patches)} 个平面面片（wire数 {wire_list}；面积 {areas} mm²），"
                    f"其中单wire面片 {sum(1 for p in patches if p['wires'] == 1)} 个、无双wire环形平面；"
                    f"该端不是CAD单张双环平面端面，而是由共面/翻边/过渡面片拼接或非平面过渡收尾。"
                )
            else:
                patch_text = "端部轴向范围内未检出轴向平面面片，端面为非平面/曲面过渡，不是CAD单张双环平面端面。"
            reason = (
                f"算法B要求端口为CAD单张双环平面端面；实测{label}不符合：{patch_text}"
                f"算法B仍按固定X站位继续测完，但该端基准不成立，结果需人工复核。"
            )
            alarms.append(_end_face_alarm(
                CODE_B_END_FACE_NONSTANDARD, side,
                f"算法B端面异常：{label}不是单张双环平面端面（需复核）",
                reason,
                {
                    "end_axial_extreme_mm": _r(lo if side == "small" else hi, 4),
                    "end_region_tolerance_mm": _r(end_tol, 4),
                    "planar_patch_count": len(patches),
                    "single_wire_patch_count": sum(1 for p in patches if p["wires"] == 1),
                    "planar_patches_near_end": [_face_patch_evidence(p) for p in patches],
                },
            ))
        ends[side] = end_info

    return {
        "axis": axis_arr.tolist(),
        "axial_range_mm": [_r(lo, 4), _r(hi, 4)],
        "tilt_limit_deg": B_END_FACE_TILT_LIMIT_DEG,
        "cad_candidate_count": len(candidates),
        "cad_candidates": [_face_patch_evidence(c) | {"angle_to_axis_deg": _r(c["angle_to_axis_deg"], 4)} for c in candidates],
        "ends": ends,
        "issues": [
            {"side": a["side"], "side_label": a["side_label"], "code": a["code"]}
            for a in alarms
        ],
    }


def alarms_from_end_face_diagnostics(diagnostics: Optional[dict]) -> list[dict]:
    """Rebuild structured B end-face alarms from the stored diagnostic."""
    if not isinstance(diagnostics, dict):
        return []
    alarms: list[dict] = []
    ends = diagnostics.get("ends") or {}
    for side in ("small", "large"):
        info = ends.get(side) or {}
        issue = info.get("issue_code")
        if not issue:
            continue
        label = _SIDE_LABEL[side]
        std = info.get("standard_face")
        patches = info.get("planar_patches_near_end") or []
        if issue == CODE_B_END_FACE_TILT and isinstance(std, dict):
            angle = float(info.get("angle_to_axis_deg") or std.get("angle_to_axis_deg") or 0.0)
            # angle_to_axis_deg is not part of _face_patch_evidence; recover it
            # from the diagnostic candidates if the end summary omitted it.
            if angle <= 0:
                for cand in diagnostics.get("cad_candidates") or []:
                    if int(cand.get("wires", 0)) == int(std.get("wires", -1)) and cand.get("axial_mm") == std.get("axial_mm"):
                        angle = float(cand.get("angle_to_axis_deg") or 0.0)
                        break
            reason = (
                f"{label}虽有CAD单张双环平面端面（wire数{std.get('wires')}、面积{float(std.get('area_mm2', 0.0)):.2f} mm²），"
                f"但端面法向与X轴实测夹角为 {angle:.3f}°（允许不超过 {float(diagnostics.get('tilt_limit_deg', B_END_FACE_TILT_LIMIT_DEG)):.1f}°），"
                f"端面倾斜，不符合算法B对端面垂直于固定X轴的要求；算法B仍按固定X站位继续测完，"
                f"但端部站位结果需人工复核。"
            )
            alarms.append(_end_face_alarm(
                CODE_B_END_FACE_TILT, side,
                f"算法B端面倾斜：{label}与X轴夹角 {angle:.2f}°（需复核）",
                reason,
                {
                    "tilt_limit_deg": float(diagnostics.get("tilt_limit_deg", B_END_FACE_TILT_LIMIT_DEG)),
                    "angle_to_axis_deg": _r(angle, 4),
                    "standard_face": std,
                },
            ))
        elif issue == CODE_B_END_FACE_NONSTANDARD:
            patch_text = ""
            if patches:
                wire_list = "、".join(str(p.get("wires")) for p in patches)
                areas = "、".join(f"{float(p.get('area_mm2', 0.0)):.2f}" for p in patches)
                single = sum(1 for p in patches if int(p.get("wires", 0)) == 1)
                patch_text = (
                    f"端部轴向范围内仅检出 {len(patches)} 个平面面片（wire数 {wire_list}；面积 {areas} mm²），"
                    f"其中单wire面片 {single} 个、无双wire环形平面；"
                    f"该端不是CAD单张双环平面端面，而是由共面/翻边/过渡面片拼接或非平面过渡收尾。"
                )
            else:
                patch_text = "端部轴向范围内未检出轴向平面面片，端面为非平面/曲面过渡，不是CAD单张双环平面端面。"
            reason = (
                f"算法B要求端口为CAD单张双环平面端面；实测{label}不符合：{patch_text}"
                f"算法B仍按固定X站位继续测完，但该端基准不成立，结果需人工复核。"
            )
            alarms.append(_end_face_alarm(
                CODE_B_END_FACE_NONSTANDARD, side,
                f"算法B端面异常：{label}不是单张双环平面端面（需复核）",
                reason,
                {
                    "planar_patch_count": len(patches),
                    "single_wire_patch_count": sum(1 for p in patches if int(p.get("wires", 0)) == 1),
                    "planar_patches_near_end": patches,
                } | ({"end_axial_extreme_mm": info.get("end_axial_extreme_mm")} if info.get("end_axial_extreme_mm") is not None else {}),
            ))
    return alarms


def attach_measurement_alarms(result: Any) -> Any:
    """Attach ``alarms`` / warning text / review flag to a finished payload.

    Safe to call more than once: existing alarms are preserved and the same
    code+reason pair is never appended twice.
    """
    if not isinstance(result, dict) or result.get("error"):
        return result
    quality = result.get("analysis_quality")
    if not isinstance(quality, dict):
        return result

    alarms: list[dict] = list(quality.get("alarms") or [])
    seen = {(a.get("code"), a.get("side"), a.get("reason")) for a in alarms if isinstance(a, dict)}

    def add(alarm: dict) -> None:
        key = (alarm.get("code"), alarm.get("side"), alarm.get("reason"))
        if key not in seen:
            seen.add(key)
            alarms.append(alarm)

    if str(result.get("algorithm") or "").upper() == "B":
        # Diagnostics come from fixed_x_engine; if an old/other B path has no
        # diagnostics there is nothing geometric to report.
        for alarm in alarms_from_end_face_diagnostics(quality.get("end_face_diagnostics")):
            add(alarm)

    for alarm in detect_wall_thickness_jumps(result.get("sections_full")):
        add(alarm)

    quality["alarms"] = alarms
    if alarms:
        quality["requires_review"] = True
    warnings = list(quality.get("warnings") or [])
    for alarm in alarms:
        text = f"【{alarm.get('title') or '测量报警'}】{alarm.get('reason') or ''}".strip()
        if text and text not in warnings:
            warnings.append(text)
    quality["warnings"] = warnings
    return result


def has_manual_wall_confirmation(result: Any) -> bool:
    """Return True when the operator has already confirmed wall thickness.

    Supports both the current QA workflow (``qa.wall_thickness``) and legacy
    saved tubes that persisted ``manual_segments`` or the explicit resolution
    flag before this rule existed.
    """
    if not isinstance(result, dict):
        return False
    quality = result.get("analysis_quality")
    if isinstance(quality, dict) and quality.get("wall_jump_resolved_by_manual_confirm"):
        return True
    qa = result.get("qa")
    if isinstance(qa, dict):
        wt = qa.get("wall_thickness")
        if isinstance(wt, dict) and (
            wt.get("confirmed_at")
            or wt.get("values")
            or wt.get("parsed")
            or wt.get("terms")
        ):
            return True
    manual_segments = result.get("manual_segments")
    if isinstance(manual_segments, dict) and bool(manual_segments):
        return True
    return False


def clear_wall_jump_alarms(
    result: Any,
    *,
    reason: str = "manual_wall_confirmed",
) -> bool:
    """Remove ``WALL_THICKNESS_ABRUPT_JUMP`` alarms and matching warnings.

    Non-wall alarms (such as algorithm-B end-face diagnostics) are preserved.
    Returns True if at least one wall-jump alarm or warning was removed.
    """
    if not isinstance(result, dict):
        return False
    quality = result.get("analysis_quality")
    if not isinstance(quality, dict):
        return False

    old_alarms = list(quality.get("alarms") or [])
    removed_texts: set[str] = set()
    kept_alarms: list[dict] = []
    removed_any = False

    for alarm in old_alarms:
        if isinstance(alarm, dict) and alarm.get("code") == CODE_WALL_JUMP:
            removed_any = True
            text = f"【{alarm.get('title') or '测量报警'}】{alarm.get('reason') or ''}".strip()
            if text:
                removed_texts.add(text)
            continue
        kept_alarms.append(alarm)

    old_warnings = list(quality.get("warnings") or [])
    kept_warnings: list[str] = []
    for item in old_warnings:
        text = str(item or "").strip()
        if text in removed_texts or "实测壁厚中途突变" in text:
            removed_any = True
            continue
        kept_warnings.append(item)

    quality["alarms"] = kept_alarms
    quality["warnings"] = kept_warnings
    quality["wall_jump_resolved_by_manual_confirm"] = True
    if reason:
        quality["wall_jump_resolved_reason"] = str(reason)

    has_other_review = bool(kept_alarms)
    if not has_other_review:
        try:
            review_stations = int(quality.get("review_station_count") or 0)
        except (TypeError, ValueError):
            review_stations = 0
        if review_stations > 0:
            has_other_review = True
        elif str(quality.get("review_required_reason") or "").strip():
            has_other_review = True
    quality["requires_review"] = has_other_review
    return removed_any


def sync_wall_jump_alarms_with_manual_confirmation(result: Any) -> Any:
    """Clear abrupt wall-jump alarms once manual wall confirmation exists."""
    if has_manual_wall_confirmation(result):
        clear_wall_jump_alarms(result)
    return result


__all__ = [
    "WALL_JUMP_THRESHOLD_MM",
    "B_END_FACE_TILT_LIMIT_DEG",
    "CODE_WALL_JUMP",
    "CODE_B_END_FACE_NONSTANDARD",
    "CODE_B_END_FACE_TILT",
    "detect_wall_thickness_jumps",
    "inspect_b_end_faces",
    "alarms_from_end_face_diagnostics",
    "attach_measurement_alarms",
    "has_manual_wall_confirmation",
    "clear_wall_jump_alarms",
    "sync_wall_jump_alarms_with_manual_confirmation",
]
