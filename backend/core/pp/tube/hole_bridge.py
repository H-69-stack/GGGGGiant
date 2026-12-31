"""云端 GPU 算法 C 缺口本地 OCP 补切与管身销孔/腰型孔缺口（≤ 30 mm）平滑补齐。

职责边界：
1. 云端 GPU 返回算法 C 结果后，若 `sections_full` 中存在站距跳空（`> max(1.6, 1.6 * step_mm)`），
   优先使用本地原生 OCP 对缺失区间逐站补切真实双闭环截面（可完整救回 Siemens NX 跨周期
   BSpline 曲面被云端 GPU 截断丢失的区间，如 5329911 的 57 个站位）。
2. 本地 OCP 仍切不出双闭环的有界内部缺口（如管身销孔 / 水壶架孔 / 腰型走线孔）：
   - 缺口跨度 `<= HOLE_GAP_MAX_MM`（30.0 mm）时，沿两侧最近真实实测站做局部基对齐与
     等弧长轮廓混合平滑插值，标注 `station_source="hole_interpolated"`、
     `measurement_status="interpolated"`、`hole_interpolated=True`，并在 `warnings` 中提示；
   - 缺口跨度 `> HOLE_GAP_MAX_MM`（30.0 mm）时，绝不插值掩盖，保留真实缺测记录与报警。
"""
from __future__ import annotations

import logging
from typing import Optional

import numpy as np

from .brep_engine import _filled_section, section_record
from .brep_sections import read_shape, section_shape
from .geometry import sparse_indices_by_arc_length

logger = logging.getLogger(__name__)

HOLE_GAP_MAX_MM = 30.0


def _refresh_sparse_and_centerline(payload: dict, sections: list[dict], *, sparse_step_mm: float = 25.0) -> None:
    sections.sort(key=lambda r: float(r.get("cumulative_length", 0.0)))
    for idx, row in enumerate(sections):
        row["index"] = idx
    centerline = np.array([r["position"] for r in sections], dtype=float)
    lengths = np.array([float(r.get("cumulative_length", 0.0)) for r in sections], dtype=float)
    contoured = [
        r for r in sections
        if r.get("outline_3d") and not r.get("straight_fill")
    ]
    sparse = []
    if contoured:
        cl = np.array([float(r.get("cumulative_length", 0.0)) for r in contoured], dtype=float)
        if cl[-1] > 0:
            for i in sparse_indices_by_arc_length(cl, step_mm=sparse_step_mm):
                s = contoured[i]
                sparse.append(
                    {k: s[k] for k in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")}
                    | {"outline": s["outline_3d"] + [s["outline_3d"][0]]}
                )
    payload["sections_full"] = sections
    payload["sections"] = sparse
    payload["center_line_points"] = centerline.tolist()
    if len(lengths):
        payload["center_line_length"] = float(lengths[-1] - lengths[0])
    if len(centerline) >= 2:
        dist = float(np.linalg.norm(centerline[-1] - centerline[0]))
        payload["centerline_endpoint_length"] = dist
        payload["actual_z_length"] = dist

    wt_vals = [
        float(r["wall_thickness"]) for r in sections
        if not r.get("straight_fill") and not r.get("hole_interpolated")
        and r.get("wall_thickness") is not None
    ]
    if wt_vals:
        arr = np.asarray(wt_vals, dtype=float)
        payload["wall_thickness_stats"] = {
            "median_mm": float(np.median(arr)),
            "mean_mm": float(arr.mean()),
            "min_mm": float(arr.min()),
            "max_mm": float(arr.max()),
            "count": int(len(arr)),
        }


def _make_hole_filled_row(row_a: dict, row_b: dict, ratio: float, *, s_val: float, gap_mm: float) -> dict:
    pa = np.asarray(row_a["position"], dtype=float)
    pb = np.asarray(row_b["position"], dtype=float)
    na = np.asarray(row_a["normal"], dtype=float)
    nb = np.asarray(row_b["normal"], dtype=float)
    pos = (1.0 - ratio) * pa + ratio * pb
    nrm = (1.0 - ratio) * na + ratio * nb
    nrm_len = float(np.linalg.norm(nrm))
    nrm = (nrm / nrm_len) if nrm_len > 1e-12 else na
    row = _filled_section(
        row_a,
        row_b,
        ratio,
        cumulative_length=float(s_val),
        position=pos,
        normal=nrm,
    )
    row["straight_fill"] = False
    row["hole_interpolated"] = True
    row["station_source"] = "hole_interpolated"
    row["measurement_status"] = "interpolated"
    row["hole_gap_mm"] = round(float(gap_mm), 3)
    return row


def bridge_small_hole_gaps(
    sections: list[dict],
    *,
    step_mm: float = 1.0,
    max_gap_mm: float = HOLE_GAP_MAX_MM,
) -> tuple[list[dict], list[dict]]:
    """对内部 `<= max_gap_mm` 的销孔/腰型孔缺口按两侧真实截面平滑插值补齐。

    返回 ``(补齐后 sections, 缺口汇总列表)``；超过 ``max_gap_mm`` 的缺口一律保留原状。
    """
    if len(sections) < 2:
        return list(sections), []
    step = max(float(step_mm), 0.5)
    min_gap = max(1.6, 1.6 * step)
    ordered = sorted(sections, key=lambda r: float(r.get("cumulative_length", 0.0)))
    out: list[dict] = []
    bridged_gaps: list[dict] = []

    for i, row in enumerate(ordered):
        if i > 0:
            prev = ordered[i - 1]
            s0 = float(prev.get("cumulative_length", 0.0))
            s1 = float(row.get("cumulative_length", 0.0))
            gap = s1 - s0
            can_bridge = (
                min_gap < gap <= float(max_gap_mm) + 1e-6
                and prev.get("outer_2d") and row.get("outer_2d")
                and prev.get("inner_2d") and row.get("inner_2d")
                and prev.get("measurement_status") in ("measured", "needs_review")
                and row.get("measurement_status") in ("measured", "needs_review")
            )
            if can_bridge:
                count = max(2, int(np.ceil(gap / step)) + 1)
                inserted = 0
                for ratio in np.linspace(0.0, 1.0, count)[1:-1]:
                    s_mid = s0 + float(ratio) * gap
                    try:
                        out.append(_make_hole_filled_row(prev, row, float(ratio), s_val=s_mid, gap_mm=gap))
                        inserted += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("销孔缺口插值失败（s=%.2f）：%s", s_mid, exc)
                if inserted:
                    bridged_gaps.append({
                        "from_s_mm": round(s0, 3),
                        "to_s_mm": round(s1, 3),
                        "gap_mm": round(gap, 3),
                        "filled_stations": inserted,
                    })
        out.append(row)
    return out, bridged_gaps


def recover_cloud_gpu_gaps(
    payload: dict,
    file_path: str,
    *,
    shape=None,
    sparse_step_mm: float = 25.0,
    max_hole_gap_mm: float = HOLE_GAP_MAX_MM,
) -> dict:
    """对云端 GPU 返回的算法 C 结果执行缺口本地 OCP 补切 + ≤ 30 mm 销孔平滑补齐。"""
    if not isinstance(payload, dict) or payload.get("error"):
        return payload
    sections = list(payload.get("sections_full") or [])
    if len(sections) < 2:
        return payload

    quality = payload.setdefault("analysis_quality", {})
    step_raw = quality.get("station_step_mm") or quality.get("measurement_station_step_mm") or 1.0
    try:
        step = max(float(step_raw), 0.5)
    except (TypeError, ValueError):
        step = 1.0
    threshold = max(1.6, 1.6 * step)

    ordered = sorted(sections, key=lambda r: float(r.get("cumulative_length", 0.0)))
    gap_indices = [
        i for i in range(1, len(ordered))
        if float(ordered[i].get("cumulative_length", 0.0)) - float(ordered[i - 1].get("cumulative_length", 0.0)) > threshold
    ]
    if not gap_indices:
        return payload

    # 先用本地原生 OCP 逐站补切真实截面
    local_shape = shape
    if local_shape is None:
        try:
            local_shape = read_shape(file_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[云端GPU缺口补切] 本地读取 STEP 失败，跳过补切：%s", exc)
            local_shape = None

    recovered_count = 0
    still_failed: list[dict] = []
    if local_shape is not None:
        rebuilt: list[dict] = []
        for i, row in enumerate(ordered):
            if i in gap_indices:
                prev = ordered[i - 1]
                s0 = float(prev["cumulative_length"])
                s1 = float(row["cumulative_length"])
                gap = s1 - s0
                p0 = np.asarray(prev["position"], dtype=float)
                p1 = np.asarray(row["position"], dtype=float)
                n0 = np.asarray(prev["normal"], dtype=float)
                n1 = np.asarray(row["normal"], dtype=float)
                count = max(2, int(np.ceil(gap / step)) + 1)
                for ratio in np.linspace(0.0, 1.0, count)[1:-1]:
                    r = float(ratio)
                    p = (1.0 - r) * p0 + r * p1
                    n = (1.0 - r) * n0 + r * n1
                    n_norm = float(np.linalg.norm(n))
                    n = (n / n_norm) if n_norm > 1e-12 else n0
                    s_val = s0 + r * gap
                    sec = section_shape(local_shape, p, n, details=True, deflection=0.003)
                    if not sec.get("valid"):
                        # 尝试极小轴向避缝重切
                        for off in (0.05, -0.05, 0.15, -0.15):
                            retry = section_shape(local_shape, p + off * n, n, details=True, deflection=0.003)
                            if retry.get("valid"):
                                sec = retry
                                break
                    if sec.get("valid"):
                        entry = section_record(sec, p)
                        entry["cumulative_length"] = float(s_val)
                        # 与相邻云端站法向保持同向
                        n_cur = np.asarray(entry["normal"], dtype=float)
                        if float(np.dot(n_cur, n)) < 0.0:
                            entry["normal"] = (-n_cur).tolist()
                            entry["basis_v"] = (-np.asarray(entry["basis_v"], dtype=float)).tolist()
                            entry["outer_2d"] = [[px, -py] for px, py in entry["outer_2d"]]
                            entry["inner_2d"] = [[px, -py] for px, py in entry["inner_2d"]]
                            pos_arr = np.asarray(entry["position"], dtype=float)
                            bu = np.asarray(entry["basis_u"], dtype=float)
                            bv = np.asarray(entry["basis_v"], dtype=float)
                            entry["outline_3d"] = (pos_arr + np.asarray(entry["outer_2d"]) @ np.vstack([bu, bv])).tolist()
                            entry["inner_outline_3d"] = (pos_arr + np.asarray(entry["inner_2d"]) @ np.vstack([bu, bv])).tolist()
                        entry["station_source"] = "local_ocp_gap_recovery"
                        entry["recovered_station"] = True
                        entry["measurement_status"] = (
                            "needs_review" if entry["wall_thickness_min"] < 0.1 * entry["wall_thickness"] else "measured"
                        )
                        rebuilt.append(entry)
                        recovered_count += 1
                    else:
                        still_failed.append({
                            "requested_length_mm": round(float(s_val), 3),
                            "position": p.tolist(),
                            "normal": n.tolist(),
                            "reason": sec.get("reason") or "section_failed",
                        })
            rebuilt.append(row)
        ordered = rebuilt

    # 补切后若仍有 <= 30 mm 内部销孔/腰型孔缺口，执行平滑插值补齐
    ordered, bridged_gaps = bridge_small_hole_gaps(
        ordered, step_mm=step, max_gap_mm=max_hole_gap_mm
    )

    if recovered_count or bridged_gaps:
        _refresh_sparse_and_centerline(payload, ordered, sparse_step_mm=sparse_step_mm)
        warnings = list(quality.get("warnings") or [])
        if recovered_count:
            quality["cloud_gpu_local_ocp_recovered_count"] = int(recovered_count)
            msg = (
                f"云端 GPU 返回结果存在 {len(gap_indices)} 处站距缺口，已由本地原生 OCP "
                f"自动补切恢复 {recovered_count} 个真实截面。"
            )
            if msg not in warnings:
                warnings.append(msg)
        if bridged_gaps:
            quality["hole_bridged_gaps"] = bridged_gaps
            desc = "、".join(
                f"s={g['from_s_mm']:.1f}→{g['to_s_mm']:.1f} mm ({g['gap_mm']:.1f} mm)"
                for g in bridged_gaps
            )
            msg = f"【销孔/孔洞补齐】已对 ≤ {max_hole_gap_mm:g} mm 的内部缺口平滑插值补齐：{desc}（已单独标记）。"
            if msg not in warnings:
                warnings.append(msg)
        quality["warnings"] = warnings
        if still_failed and not bridged_gaps:
            quality["rejected_sections"] = list(quality.get("rejected_sections") or []) + still_failed
        quality["measured_station_count"] = sum(
            1 for r in ordered
            if r.get("measurement_status") in ("measured", "needs_review") and not r.get("straight_fill")
        )
    return payload


__all__ = [
    "HOLE_GAP_MAX_MM",
    "bridge_small_hole_gaps",
    "recover_cloud_gpu_gaps",
]
