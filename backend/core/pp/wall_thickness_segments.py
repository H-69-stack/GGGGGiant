"""Wall-thickness segmentation.

Given the 1 mm-sampled centerline / wall-thickness data produced by the
upload-analysis engine, automatically detect the seven canonical
segments:

    TL1 | TLM1 | TL2 | TLM2 | TL3 | TLM3 | TL4

A "flat" segment (TL*) is a region where wall thickness is approximately
constant; a "transition" segment (TLM*) is a region where the thickness
ramps up or down smoothly. We segment the curve by binarising
|d(thickness)/d(length)| against a threshold derived from the noise
floor of the signal itself, then merge short runs into the surrounding
flat regions.

If the curve has fewer than three flat plateaus we still try to do
something sensible (e.g. a pure tapered tube becomes a single transition,
mapped to TL1+TLM1+TL2).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np


_FLAT_LABEL = "flat"
_TRANS_LABEL = "transition"

# 斜率判据（mm 壁厚 / mm 长度）。原来的下限是固定 0.005，1.4 → 0.94 这种
# 长达 130 mm 的缓坡（约 0.0018）会被整段判成平台，再被平台离群拆分切成
# 两段平台、过渡长度为 0，页面上就是一道竖直台阶。这里改成自适应下限，
# 并额外给一条「单调变化」兜底规则。
_MIN_SLOPE_THRESHOLD = 0.0015
_MIN_MONOTONIC_SLOPE = 0.0008
_MIN_MONOTONIC_SPAN_MM = 15.0
_MIN_MONOTONIC_DELTA_MM = 0.1

# 平台离群拆分：壁厚标准差超过这个值的「离群段」其实是渐变斜坡，不能当平台
_PLATEAU_MAX_STD_MM = 0.02

# 平台离群拆分出的过渡段最短跨度，避免又变成零长度竖直台阶
_TRANSITION_MIN_MM = 3.0


def _smooth(values: np.ndarray, window: int = 11, poly: int = 2) -> np.ndarray:
    if len(values) < 5:
        return values
    try:
        from scipy.signal import savgol_filter
    except Exception:
        kernel = np.ones(window) / window
        return np.convolve(values, kernel, mode="same")

    w = min(window, len(values) if len(values) % 2 == 1 else len(values) - 1)
    if w < poly + 2:
        return values
    if w % 2 == 0:
        w -= 1
    return savgol_filter(values, w, poly)


def _label_flat_or_transition(
    lengths: np.ndarray,
    thickness: np.ndarray,
    slope_threshold: float,
    min_flat_mm: float,
    min_trans_mm: float,
    *,
    monotonic_min_slope: float = _MIN_MONOTONIC_SLOPE,
    monotonic_min_mm: float = _MIN_MONOTONIC_SPAN_MM,
    monotonic_min_delta_mm: float = _MIN_MONOTONIC_DELTA_MM,
) -> np.ndarray:
    """Classify each sample into flat / transition based on local slope.

    Two criteria are combined:

    1. local slope ``|dT/ds| > slope_threshold`` ⇒ transition;
    2. a long monotonic stretch that changes the wall by more than
       ``monotonic_min_delta_mm`` over at least ``monotonic_min_mm`` ⇒
       transition, even when its slope is gentler than the threshold.

    Rule 2 exists because a slow taper (0.0015–0.002 mm/mm, e.g. 1.4 → 0.94
    over 130 mm) looks flat sample by sample but is a real transition. Without
    it the segmenter would emit two plateaus with a zero-length transition,
    which the UI draws as a vertical step.
    """
    n = len(lengths)
    if n < 4:
        return np.full(n, _FLAT_LABEL, dtype=object)

    # First derivative (mm thickness per mm length)
    dt = np.gradient(thickness, lengths)
    is_flat = np.abs(dt) <= slope_threshold

    # Convert to run-length and prune short runs to remove noisy flips
    labels = np.where(is_flat, _FLAT_LABEL, _TRANS_LABEL)
    labels = _promote_monotonic_runs(
        labels,
        lengths,
        thickness,
        dt,
        min_slope=float(monotonic_min_slope),
        min_mm=float(monotonic_min_mm),
        min_delta_mm=float(monotonic_min_delta_mm),
    )

    def _prune(labels: np.ndarray, target_label: str, min_mm: float) -> np.ndarray:
        out = labels.copy()
        i = 0
        while i < n:
            j = i
            while j < n and out[j] == labels[i]:
                j += 1
            run_len = float(lengths[min(j, n - 1)] - lengths[i])
            if labels[i] == target_label and run_len < min_mm and 0 < i and j < n:
                # Reassign this short run to whichever side it borders (prefer flat)
                left = out[i - 1]
                right = out[j]
                replacement = left if left == right else (left if left == _FLAT_LABEL else right)
                out[i:j] = replacement
            i = j
        return out

    labels = _prune(labels, _TRANS_LABEL, min_trans_mm)
    labels = _prune(labels, _FLAT_LABEL, min_flat_mm)
    return labels


def _promote_monotonic_runs(
    labels: np.ndarray,
    lengths: np.ndarray,
    thickness: np.ndarray,
    slopes: np.ndarray,
    *,
    min_slope: float,
    min_mm: float,
    min_delta_mm: float,
) -> np.ndarray:
    """Mark long one-direction stretches as transition even if the slope is small."""
    out = labels.copy()
    n = len(labels)
    if n < 4:
        return out
    index = 0
    while index < n - 1:
        direction = 0
        if abs(slopes[index]) >= min_slope:
            direction = 1 if slopes[index] > 0 else -1
        if direction == 0:
            index += 1
            continue
        cursor = index + 1
        while cursor < n - 1:
            step_direction = 0
            if abs(slopes[cursor]) >= min_slope:
                step_direction = 1 if slopes[cursor] > 0 else -1
            if step_direction != direction:
                break
            cursor += 1
        last = min(cursor, n - 1)
        span = float(lengths[last] - lengths[index])
        delta = abs(float(thickness[last]) - float(thickness[index]))
        if span >= min_mm and delta >= min_delta_mm:
            out[index:last] = _TRANS_LABEL
            index = last
        else:
            index += 1
    return out


def _runs_from_labels(labels: np.ndarray) -> List[Dict[str, int]]:
    runs: List[Dict[str, int]] = []
    if len(labels) == 0:
        return runs
    start = 0
    for i in range(1, len(labels)):
        if labels[i] != labels[start]:
            runs.append({"label": str(labels[start]), "start": start, "end": i - 1})
            start = i
    runs.append({"label": str(labels[start]), "start": start, "end": len(labels) - 1})
    return runs


def _segment_stats(
    lengths: np.ndarray,
    thickness: np.ndarray,
    start: int,
    end: int,
) -> Dict[str, float]:
    seg_t = thickness[start: end + 1]
    return {
        "length_mm": float(lengths[end] - lengths[start]),
        "mean_thickness": float(np.mean(seg_t)),
        "median_thickness": float(np.median(seg_t)),
        "std_thickness": float(np.std(seg_t)),
        "min_thickness": float(np.min(seg_t)),
        "max_thickness": float(np.max(seg_t)),
    }


def _normalise_to_seven(
    runs: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Force the run list into the canonical 7-segment shape.

    The downstream code expects: TL1, TLM1, TL2, TLM2, TL3, TLM3, TL4.
    Real-world curves rarely give us all seven, so we pad/merge:
        - If the first run is a transition, prepend an empty flat (TL1=0).
        - If the last run is a transition, append an empty flat (TL_n=0).
        - Merge consecutive same-label runs.
        - If we end up with more than 7 segments, merge the smallest
          neighbours until we have 7.
        - If fewer, pad the remainder with zero-length empty flats.
    """
    if not runs:
        return []

    # Merge consecutive same-label runs (shouldn't happen but defensive)
    merged: List[Dict[str, Any]] = []
    for r in runs:
        if merged and merged[-1]["label"] == r["label"]:
            merged[-1]["end"] = r["end"]
            merged[-1].update({"length_mm": merged[-1]["length_mm"] + r["length_mm"]})
        else:
            merged.append(dict(r))

    # Pad front/back with empty flats so we always start AND end with a flat
    if merged[0]["label"] == _TRANS_LABEL:
        merged.insert(0, {
            "label": _FLAT_LABEL, "start": merged[0]["start"], "end": merged[0]["start"],
            "length_mm": 0.0, "mean_thickness": merged[0].get("mean_thickness", 0.0),
            "median_thickness": merged[0].get("median_thickness", 0.0),
            "std_thickness": 0.0,
            "min_thickness": merged[0].get("min_thickness", 0.0),
            "max_thickness": merged[0].get("max_thickness", 0.0),
        })
    if merged[-1]["label"] == _TRANS_LABEL:
        last = merged[-1]
        merged.append({
            "label": _FLAT_LABEL, "start": last["end"], "end": last["end"],
            "length_mm": 0.0, "mean_thickness": last.get("mean_thickness", 0.0),
            "median_thickness": last.get("median_thickness", 0.0),
            "std_thickness": 0.0,
            "min_thickness": last.get("min_thickness", 0.0),
            "max_thickness": last.get("max_thickness", 0.0),
        })

    # Truncate to at most 7 (greedy: drop the shortest transition with its
    # neighbours merged together).
    while len(merged) > 7:
        trans_indices = [i for i, r in enumerate(merged) if r["label"] == _TRANS_LABEL]
        if not trans_indices:
            break
        idx = min(trans_indices, key=lambda i: merged[i]["length_mm"])
        if idx == 0 or idx == len(merged) - 1:
            merged.pop(idx)
            continue
        # Merge idx-1, idx, idx+1 into a single flat with averaged thickness
        left = merged[idx - 1]
        right = merged[idx + 1]
        combined_len = left["length_mm"] + merged[idx]["length_mm"] + right["length_mm"]
        if combined_len > 0:
            avg_t = (
                left["length_mm"] * left["mean_thickness"]
                + merged[idx]["length_mm"] * merged[idx]["mean_thickness"]
                + right["length_mm"] * right["mean_thickness"]
            ) / combined_len
        else:
            avg_t = left["mean_thickness"]
        merged[idx - 1: idx + 2] = [{
            "label": _FLAT_LABEL,
            "start": left["start"], "end": right["end"],
            "length_mm": combined_len,
            "mean_thickness": float(avg_t),
            "median_thickness": float(avg_t),
            "std_thickness": 0.0,
            "min_thickness": min(left["min_thickness"], right["min_thickness"]),
            "max_thickness": max(left["max_thickness"], right["max_thickness"]),
        }]

    # Pad to exactly 7 — append zero-length transitions then flats at the tail
    while len(merged) < 7:
        # alternate insertion to maintain F/T/F/T/F/T/F pattern
        target = _TRANS_LABEL if len(merged) % 2 == 1 else _FLAT_LABEL
        last = merged[-1]
        merged.append({
            "label": target,
            "start": last["end"], "end": last["end"],
            "length_mm": 0.0,
            "mean_thickness": last["mean_thickness"],
            "median_thickness": last["median_thickness"],
            "std_thickness": 0.0,
            "min_thickness": last["min_thickness"],
            "max_thickness": last["max_thickness"],
        })

    return merged


def _analysis_rows(
    sections_full: List[Dict[str, Any]],
    *,
    include_straight_fill: bool = False,
) -> List[Dict[str, Any]]:
    """壁厚分段默认只用实测行：等截面填充行是两端实测读数的混合值，不是独立读数。"""
    if include_straight_fill:
        return list(sections_full or [])
    return [s for s in (sections_full or []) if not (s or {}).get("straight_fill")]


def detect_wall_thickness_segments(
    sections_full: List[Dict[str, Any]],
    *,
    smooth_window_mm: float = 11.0,
    slope_threshold: Optional[float] = None,
    min_flat_mm: float = 20.0,
    min_trans_mm: float = 5.0,
    include_straight_fill: bool = False,
) -> Dict[str, Any]:
    """Detect wall-thickness segmentation from analyzed sections.

    Parameters
    ----------
    include_straight_fill:
        默认 ``False`` —— 剔除 ``straight_fill=True``（等截面填充）行，只用实测行
        做壁厚分段；直线段预测量关闭时没有填充行，结果与之前逐位一致。

    Returns dict with keys:
        - 'curve': list of {length, thickness, perimeter} (1mm step)
        - 'segments': normalised 7-segment list
        - 'boundaries_mm': cumulative arc-length positions of segment boundaries
        - 'tl_t_values': dict with TL1..TL4, TLM1..TLM3, T1..T4
    """
    rows = _analysis_rows(sections_full, include_straight_fill=include_straight_fill)
    if not rows:
        return {"error": "无截面数据"}

    lengths: List[float] = []
    thicknesses: List[float] = []
    perimeters: List[float] = []
    for s in rows:
        cum = s.get("cumulative_length")
        wt = s.get("wall_thickness")
        p = s.get("perimeter")
        if cum is None or wt is None:
            continue
        lengths.append(float(cum))
        thicknesses.append(float(wt))
        perimeters.append(float(p) if p is not None else 0.0)

    if len(lengths) < 10:
        return {"error": f"有效采样点太少: {len(lengths)}"}

    lengths_arr = np.array(lengths, dtype=float)
    thickness_arr = np.array(thicknesses, dtype=float)

    # Resample to a strict 1mm grid (defensive: sections_full *should* already be 1mm)
    grid_step = 1.0
    grid_lengths = np.arange(lengths_arr[0], lengths_arr[-1] + 1e-9, grid_step)
    grid_thickness = np.interp(grid_lengths, lengths_arr, thickness_arr)
    grid_perim = np.interp(grid_lengths, lengths_arr, np.array(perimeters))

    # Smooth
    window = max(5, int(round(smooth_window_mm)))
    if window % 2 == 0:
        window += 1
    smoothed = _smooth(grid_thickness, window=window, poly=2)

    if slope_threshold is None:
        # Auto threshold from the noise floor of the smoothed signal.
        baseline = np.abs(np.gradient(smoothed, grid_lengths))
        slope_threshold = float(np.percentile(baseline, 35)) * 2.5
        slope_threshold = max(slope_threshold, 0.005)  # mm/mm — at least 0.5%

    labels = _label_flat_or_transition(
        grid_lengths, smoothed, slope_threshold, min_flat_mm, min_trans_mm
    )
    raw_runs = _runs_from_labels(labels)

    enriched_runs: List[Dict[str, Any]] = []
    for r in raw_runs:
        s, e = r["start"], r["end"]
        stats = _segment_stats(grid_lengths, smoothed, s, e)
        enriched_runs.append({**r, **stats})

    normalised = _normalise_to_seven(enriched_runs)

    # Map to TL/T values. The canonical layout is:
    #   index 0 → TL1 (flat, T1)
    #   index 1 → TLM1 (transition)
    #   index 2 → TL2 (flat, T2)
    #   index 3 → TLM2 (transition)
    #   index 4 → TL3 (flat, T3)
    #   index 5 → TLM3 (transition)
    #   index 6 → TL4 (flat, T4)
    tl_keys = ["TL1", "TLM1", "TL2", "TLM2", "TL3", "TLM3", "TL4"]
    t_keys_per_flat = ["T1", "T2", "T3", "T4"]  # 4 flats interleaved with 3 trans
    tl_t_values: Dict[str, float] = {k: 0.0 for k in tl_keys}
    for k in t_keys_per_flat:
        tl_t_values[k] = 0.0

    flat_idx = 0
    for i, run in enumerate(normalised):
        key = tl_keys[i] if i < len(tl_keys) else f"extra_{i}"
        tl_t_values[key] = round(float(run["length_mm"]), 2)
        if run["label"] == _FLAT_LABEL and flat_idx < len(t_keys_per_flat):
            tl_t_values[t_keys_per_flat[flat_idx]] = round(float(run["mean_thickness"]), 2)
            flat_idx += 1

    # Cumulative boundary positions (arc length, mm)
    boundaries = [float(grid_lengths[0])]
    cum = float(grid_lengths[0])
    for run in normalised:
        cum += float(run["length_mm"])
        boundaries.append(cum)

    curve = [
        {
            "length_mm": float(l),
            "thickness_raw": float(g),
            "thickness_smoothed": float(s),
            "perimeter_mm": float(p),
        }
        for l, g, s, p in zip(grid_lengths, grid_thickness, smoothed, grid_perim)
    ]

    return {
        "success": True,
        "curve": curve,
        "segments": [
            {
                "label": run["label"],
                "length_mm": round(float(run["length_mm"]), 2),
                "mean_thickness": round(float(run["mean_thickness"]), 2),
                "median_thickness": round(float(run["median_thickness"]), 2),
                "std_thickness": round(float(run["std_thickness"]), 2),
                "min_thickness": round(float(run["min_thickness"]), 2),
                "max_thickness": round(float(run["max_thickness"]), 2),
            }
            for run in normalised
        ],
        "boundaries_mm": [round(b, 2) for b in boundaries],
        "tl_t_values": tl_t_values,
        "stats": {
            "total_length_mm": round(float(grid_lengths[-1] - grid_lengths[0]), 2),
            "slope_threshold_used": round(float(slope_threshold), 5),
            "smooth_window_mm": int(window),
        },
    }


_RECOMMEND_LENGTH_KEYS = ("TL1", "TLM1", "TL2", "TLM2", "TL3", "TLM3", "TL4")
_RECOMMEND_THICKNESS_KEYS = {"TL1": "T1", "TL2": "T2", "TL3": "T3", "TL4": "T4"}
_PLATEAU_TOLERANCE_MM = 0.1
_MIN_OUTLIER_PLATEAU_MM = 20.0


def _empty_wall_fields() -> Dict[str, Optional[float]]:
    fields: Dict[str, Optional[float]] = {key: None for key in _RECOMMEND_LENGTH_KEYS}
    for key in _RECOMMEND_THICKNESS_KEYS.values():
        fields[key] = None
    return fields


def _wall_grid(sections_full: List[Dict[str, Any]]):
    lengths: List[float] = []
    thicknesses: List[float] = []
    for section in sections_full or []:
        position = section.get("cumulative_length")
        thickness = section.get("wall_thickness")
        if position is None or thickness is None:
            continue
        try:
            lengths.append(float(position))
            thicknesses.append(float(thickness))
        except (TypeError, ValueError):
            continue
    if len(lengths) < 10:
        return None
    lengths_arr = np.asarray(lengths, dtype=float)
    thickness_arr = np.asarray(thicknesses, dtype=float)
    grid_lengths = np.arange(lengths_arr[0], lengths_arr[-1] + 1e-9, 1.0)
    grid_thickness = np.interp(grid_lengths, lengths_arr, thickness_arr)
    return grid_lengths, grid_thickness


def _plateau_thickness(grid_thickness: np.ndarray, start: int, end: int) -> float:
    return round(float(np.median(grid_thickness[start: end + 1])), 1)


def _split_plateau_outliers(
    runs: List[Dict[str, Any]],
    grid_lengths: np.ndarray,
    grid_thickness: np.ndarray,
) -> List[Dict[str, Any]]:
    """Pull 1.46-type ripples back into a 1.4 plateau, and keep ramps as ramps.

    A sample within 0.1 mm of the plateau's 1-decimal thickness stays on that
    plateau. A longer stretch farther than 0.1 mm is:

    * a new plateau when it is tight (std <= 0.02 mm) and at least 20 mm long;
    * a transition when it keeps changing (std > 0.02 mm) — a gradual ramp such
      as 1.24 -> 0.94 keeps its real span instead of being cut into two
      plateaus joined by a zero-length transition (the vertical step in the UI);
    * absorbed back into the plateau when it is a short tight spike.
    """
    split_runs: List[Dict[str, Any]] = []
    for run in runs:
        if run.get("label") != _FLAT_LABEL or int(run["end"]) <= int(run["start"]):
            split_runs.append(run)
            continue
        start = int(run["start"])
        end = int(run["end"])
        plateau = _plateau_thickness(grid_thickness, start, end)
        deviant = np.abs(grid_thickness[start: end + 1] - plateau) > _PLATEAU_TOLERANCE_MM + 1e-9
        pieces: List[Dict[str, Any]] = []
        cursor = 0
        count = end - start + 1
        while cursor < count:
            nxt = cursor
            while nxt < count and bool(deviant[nxt]) == bool(deviant[cursor]):
                nxt += 1
            piece_start = start + cursor
            piece_end = start + nxt - 1
            is_deviant = bool(deviant[cursor])
            if nxt < count:
                piece_length = float(grid_lengths[start + nxt] - grid_lengths[piece_start])
            else:
                piece_length = float(run["length_mm"]) - sum(item["length_mm"] for item in pieces)
            piece_std = float(np.std(grid_thickness[piece_start: piece_end + 1]))
            if is_deviant and piece_std > _PLATEAU_MAX_STD_MM and piece_length >= _TRANSITION_MIN_MM:
                # 离群段自身还在一直变化（std 大）⇒ 它是斜坡，不是平台。
                # 保留它的真实跨度当作过渡段，不再切成「平台 + 0 mm 过渡」。
                label, kind = _TRANS_LABEL, "ramp"
            elif is_deviant:
                # 偏离原平台、但自身平稳：新平台（短 spike 稍后会并回）
                label, kind = _FLAT_LABEL, "plateau"
            else:
                label, kind = _FLAT_LABEL, "base"
            pieces.append({
                "label": label,
                "kind": kind,
                "start": piece_start,
                "end": piece_end,
                "length_mm": piece_length,
            })
            cursor = nxt
        merged: List[Dict[str, Any]] = []
        for piece in pieces:
            if merged and merged[-1]["kind"] == piece["kind"]:
                merged[-1]["end"] = piece["end"]
                merged[-1]["length_mm"] += piece["length_mm"]
            else:
                merged.append(dict(piece))
        if len(merged) == 1 and merged[0]["kind"] == "base":
            split_runs.append(run)
            continue
        emitted: List[Dict[str, Any]] = []
        for piece in merged:
            stats = _segment_stats(grid_lengths, grid_thickness, piece["start"], piece["end"])
            if (
                emitted
                and emitted[-1]["label"] == _FLAT_LABEL
                and piece["label"] == _FLAT_LABEL
            ):
                # 两个不同壁厚的平台直接相接：插一条零长度过渡占位，
                # 保持 flat/transition 交替（下游按位置映射 TL/TLM），
                # 真正的斜坡段已经在上面被标成 transition 并带真实跨度。
                boundary = int(emitted[-1]["end"])
                emitted.append({
                    "label": _TRANS_LABEL,
                    "start": boundary,
                    "end": boundary,
                    "stats": {
                        "length_mm": 0.0,
                        "mean_thickness": float(np.mean(grid_thickness[boundary: boundary + 1])),
                        "median_thickness": float(np.median(grid_thickness[boundary: boundary + 1])),
                        "std_thickness": 0.0,
                        "min_thickness": float(np.min(grid_thickness[boundary: boundary + 1])),
                        "max_thickness": float(np.max(grid_thickness[boundary: boundary + 1])),
                    },
                })
            emitted.append({
                "label": piece["label"],
                "start": int(piece["start"]),
                "end": int(piece["end"]),
                "stats": stats,
            })
        # 长度按「下一段起点 − 本段起点」重算，保证各段首尾相接
        for index, item in enumerate(emitted):
            if index + 1 < len(emitted):
                item["stats"]["length_mm"] = float(
                    grid_lengths[emitted[index + 1]["start"]] - grid_lengths[item["start"]]
                )
            else:
                item["stats"]["length_mm"] = float(run["length_mm"]) - sum(
                    float(other["stats"]["length_mm"]) for other in emitted[:index]
                )
            split_runs.append({
                "label": item["label"],
                "start": item["start"],
                "end": item["end"],
                **item["stats"],
            })
    return split_runs


def _collapse_same_plateau_gaps(
    runs: List[Dict[str, Any]],
    grid_thickness: np.ndarray,
) -> List[Dict[str, Any]]:
    """Join a bump that leaves a plateau and comes back to the same thickness.

    A 1.46 ripple between two 1.4 plateaus is not a new wall. A 1.60 run is
    separated later, after the surrounding samples are one plateau again.
    """
    current = list(runs)
    changed = True
    while changed:
        changed = False
        merged: List[Dict[str, Any]] = []
        index = 0
        while index < len(current):
            if index + 2 < len(current):
                left, middle, right = current[index: index + 3]
                same_labels = (
                    left.get("label") == _FLAT_LABEL
                    and middle.get("label") == _TRANS_LABEL
                    and right.get("label") == _FLAT_LABEL
                )
                if same_labels and int(left["end"]) >= int(left["start"]) and int(right["end"]) >= int(right["start"]):
                    left_t = _plateau_thickness(grid_thickness, int(left["start"]), int(left["end"]))
                    right_t = _plateau_thickness(grid_thickness, int(right["start"]), int(right["end"]))
                    if left_t == right_t:
                        merged.append({
                            "label": _FLAT_LABEL,
                            "start": int(left["start"]),
                            "end": int(right["end"]),
                            "length_mm": float(left["length_mm"]) + float(middle["length_mm"]) + float(right["length_mm"]),
                            "mean_thickness": left_t,
                            "median_thickness": left_t,
                            "std_thickness": 0.0,
                            "min_thickness": left_t,
                            "max_thickness": left_t,
                        })
                        index += 3
                        changed = True
                        continue
            merged.append(current[index])
            index += 1
        current = merged
    return current


def _segment_uploaded_wall(sections_full: List[Dict[str, Any]]):
    grid = _wall_grid(sections_full)
    if grid is None:
        return None
    grid_lengths, grid_thickness = grid
    smoothed = _smooth(grid_thickness, window=11, poly=2)
    baseline = np.abs(np.gradient(smoothed, grid_lengths))
    # 噪声基线取 35 分位（平台占多数），乘 1.2 得到「明显比噪声陡」的门槛；
    # 下限 0.0015 mm/mm 保证 1.4 → 0.94 这类缓坡能进 transition（原来下限 0.005）。
    slope_threshold = max(float(np.percentile(baseline, 35)) * 1.2, _MIN_SLOPE_THRESHOLD)
    labels = _label_flat_or_transition(grid_lengths, smoothed, slope_threshold, 20.0, 5.0)
    raw_runs = _runs_from_labels(labels)
    enriched: List[Dict[str, Any]] = []
    for index, run in enumerate(raw_runs):
        start, end = int(run["start"]), int(run["end"])
        stats = _segment_stats(grid_lengths, grid_thickness, start, end)
        if index + 1 < len(raw_runs):
            stats["length_mm"] = float(grid_lengths[raw_runs[index + 1]["start"]] - grid_lengths[start])
        enriched.append({**run, **stats})
    collapsed = _collapse_same_plateau_gaps(enriched, grid_thickness)
    split_runs = _split_plateau_outliers(collapsed, grid_lengths, grid_thickness)
    return grid_lengths, grid_thickness, _normalise_to_seven(split_runs)


def _fields_from_runs(
    runs: List[Dict[str, Any]],
    grid_thickness: np.ndarray,
) -> Dict[str, Optional[float]]:
    fields = _empty_wall_fields()
    for index, run in enumerate(runs):
        if index >= len(_RECOMMEND_LENGTH_KEYS):
            break
        length = int(round(float(run["length_mm"])))
        if length <= 0:
            continue
        key = _RECOMMEND_LENGTH_KEYS[index]
        fields[key] = length
        thickness_key = _RECOMMEND_THICKNESS_KEYS.get(key)
        if thickness_key and run.get("label") == _FLAT_LABEL and int(run["end"]) >= int(run["start"]):
            fields[thickness_key] = _plateau_thickness(grid_thickness, int(run["start"]), int(run["end"]))
    return fields


def _rebuild_wall_curve(
    grid_lengths: np.ndarray,
    grid_thickness: np.ndarray,
    runs: List[Dict[str, Any]],
) -> List[Dict[str, float]]:
    """Plateaus become their 1-decimal thickness. Transitions are straight lines."""
    rebuilt = np.array(grid_thickness, dtype=float, copy=True)
    plateau_t: Dict[int, float] = {}
    for index, run in enumerate(runs):
        if run.get("label") != _FLAT_LABEL or float(run["length_mm"]) <= 0:
            continue
        start, end = int(run["start"]), int(run["end"])
        if end < start:
            continue
        plateau_t[index] = _plateau_thickness(grid_thickness, start, end)

    def _neighbor(index: int, step: int) -> Optional[float]:
        cursor = index + step
        while 0 <= cursor < len(runs):
            if cursor in plateau_t:
                return plateau_t[cursor]
            cursor += step
        return None

    for index, run in enumerate(runs):
        if float(run["length_mm"]) <= 0:
            continue
        start, end = int(run["start"]), int(run["end"])
        if end < start:
            continue
        if run.get("label") == _FLAT_LABEL and index in plateau_t:
            rebuilt[start: end + 1] = plateau_t[index]
            continue
        if run.get("label") != _TRANS_LABEL:
            continue
        left = _neighbor(index, -1)
        right = _neighbor(index, 1)
        if left is None and right is None:
            continue
        if left is None:
            left = right
        if right is None:
            right = left
        span = max(end - start, 1)
        for offset, point in enumerate(range(start, end + 1)):
            rebuilt[point] = left + (offset / span) * (right - left)
    return [
        {
            "cumulative_length": round(float(position), 2),
            "wall_thickness": round(float(thickness), 2),
        }
        for position, thickness in zip(grid_lengths, rebuilt)
    ]


def _drawing_keys_for_count(segment_count: int) -> List[str]:
    keys = ["TL1"]
    for idx in range(1, segment_count):
        keys.append(f"TLM{idx}")
        keys.append(f"TL{idx + 1}")
    return keys


def _is_contiguous_valid_fields(
    fields: Dict[str, Optional[float]],
    segment_count: int,
) -> bool:
    if segment_count < 1 or segment_count > 4:
        return False
    for idx in range(1, segment_count + 1):
        t_val = fields.get(f"T{idx}")
        tl_val = fields.get(f"TL{idx}")
        if t_val is None or float(t_val) <= 0:
            return False
        if tl_val is None or float(tl_val) <= 0:
            return False
        if idx > 1:
            tlm_val = fields.get(f"TLM{idx - 1}")
            if tlm_val is not None and float(tlm_val) < 0:
                return False
    for idx in range(segment_count + 1, 5):
        if fields.get(f"T{idx}") is not None or fields.get(f"TL{idx}") is not None:
            return False
        if fields.get(f"TLM{idx - 1}") is not None:
            return False
    return True


def _detect_recommended_segment_count(
    fields: Dict[str, Optional[float]],
    runs: List[Dict[str, Any]],
) -> int:
    contiguous = 0
    for idx in range(1, 5):
        t_val = fields.get(f"T{idx}")
        tl_val = fields.get(f"TL{idx}")
        if t_val is not None and float(t_val) > 0 and tl_val is not None and float(tl_val) > 0:
            contiguous = idx
        else:
            break
    if contiguous >= 1:
        return contiguous
    active_flats = sum(
        1 for run in runs
        if run.get("label") == _FLAT_LABEL and float(run.get("length_mm") or 0) > 0
    )
    return max(1, min(4, active_flats or 1))


def _adjust_integer_lengths_sum(
    fields: Dict[str, Optional[float]],
    target_n: int,
    target_total_int: int,
) -> Dict[str, Optional[float]]:
    out = _empty_wall_fields()
    active_keys = _drawing_keys_for_count(target_n)
    for idx in range(1, target_n + 1):
        t_key = f"T{idx}"
        out[t_key] = round(float(fields[t_key]), 1) if fields.get(t_key) is not None else None
    for key in active_keys:
        raw = fields.get(key)
        if key.startswith("TLM"):
            val = int(round(float(raw))) if raw is not None else 0
            out[key] = val if val > 0 else None
        else:
            val = int(round(float(raw))) if raw is not None else 0
            out[key] = max(1, val)

    target_total = max(target_n, int(target_total_int))
    current_sum = sum(int(out[k]) for k in active_keys if out[k] is not None)
    delta = target_total - current_sum
    if delta > 0:
        tl_keys = [f"TL{i}" for i in range(1, target_n + 1)]
        biggest = max(tl_keys, key=lambda k: int(out[k] or 0))
        out[biggest] = int(out[biggest] or 0) + delta
    elif delta < 0:
        need = -delta
        tl_keys = [f"TL{i}" for i in range(1, target_n + 1)]
        while need > 0:
            reducible = [k for k in tl_keys if int(out[k] or 0) > 1]
            if reducible:
                biggest = max(reducible, key=lambda k: int(out[k] or 0))
                take = min(need, int(out[biggest]) - 1)
                out[biggest] = int(out[biggest]) - take
                need -= take
            else:
                tlm_keys = [f"TLM{i}" for i in range(1, target_n) if out.get(f"TLM{i}") is not None]
                if not tlm_keys:
                    break
                biggest = max(tlm_keys, key=lambda k: int(out[k] or 0))
                take = min(need, int(out[biggest]))
                rem = int(out[biggest]) - take
                out[biggest] = rem if rem > 0 else None
                need -= take
    return out


def _merge_runs_to_count(
    runs: List[Dict[str, Any]],
    grid_lengths: np.ndarray,
    grid_thickness: np.ndarray,
    target_n: int,
) -> Optional[Dict[str, Optional[float]]]:
    work = [dict(r) for r in runs]
    while work and float(work[-1].get("length_mm") or 0) <= 0:
        work.pop()
    while work and float(work[0].get("length_mm") or 0) <= 0:
        work.pop(0)
    if len(work) < 3 or work[0].get("label") != _FLAT_LABEL or work[-1].get("label") != _FLAT_LABEL:
        return None
    for pos, item in enumerate(work):
        expected = _FLAT_LABEL if pos % 2 == 0 else _TRANS_LABEL
        if item.get("label") != expected:
            return None

    while (len(work) + 1) // 2 > target_n:
        if len(work) < 3:
            break
        best_idx = None
        best_cost = float("inf")
        for idx in range(1, len(work) - 1, 2):
            left, trans, right = work[idx - 1], work[idx], work[idx + 1]
            l_start, l_end = int(left["start"]), int(left["end"])
            r_start, r_end = int(right["start"]), int(right["end"])
            t_left = _plateau_thickness(grid_thickness, l_start, max(l_start, l_end))
            t_right = _plateau_thickness(grid_thickness, r_start, max(r_start, r_end))
            cost = (
                abs(t_left - t_right) * min(float(left["length_mm"]), float(right["length_mm"]))
                + 0.01 * float(trans["length_mm"])
            )
            if cost < best_cost:
                best_cost = cost
                best_idx = idx
        if best_idx is None:
            break
        left, trans, right = work[best_idx - 1], work[best_idx], work[best_idx + 1]
        combined_len = float(left["length_mm"]) + float(trans["length_mm"]) + float(right["length_mm"])
        c_start = int(left["start"])
        c_end = max(c_start, int(right["end"]))
        merged_run = {
            "label": _FLAT_LABEL,
            "start": c_start,
            "end": c_end,
            "length_mm": combined_len,
            **_segment_stats(grid_lengths, grid_thickness, c_start, c_end),
        }
        merged_run["length_mm"] = combined_len
        work[best_idx - 1: best_idx + 2] = [merged_run]

    if (len(work) + 1) // 2 != target_n:
        return None

    fields = _empty_wall_fields()
    active_keys = _drawing_keys_for_count(target_n)
    for idx, key in enumerate(active_keys):
        run = work[idx]
        fields[key] = float(run["length_mm"])
        t_key = _RECOMMEND_THICKNESS_KEYS.get(key)
        if t_key and int(run["end"]) >= int(run["start"]):
            fields[t_key] = _plateau_thickness(grid_thickness, int(run["start"]), int(run["end"]))

    total_len_int = max(target_n, int(round(float(grid_lengths[-1] - grid_lengths[0]))))
    adjusted = _adjust_integer_lengths_sum(fields, target_n, total_len_int)
    return adjusted if _is_contiguous_valid_fields(adjusted, target_n) else None


def _dp_segment_boundaries(values: np.ndarray, target_n: int) -> List[tuple]:
    """Partition 1D curve into `target_n` contiguous segments minimizing SSE."""
    n_pts = len(values)
    if target_n <= 1 or n_pts < target_n * 2:
        return [(0, max(0, n_pts - 1))]

    num_bins = min(n_pts, 120)
    bin_edges = np.linspace(0, n_pts, num_bins + 1, dtype=int)
    weights = np.zeros(num_bins + 1, dtype=float)
    sum1 = np.zeros(num_bins + 1, dtype=float)
    sum2 = np.zeros(num_bins + 1, dtype=float)
    for b in range(num_bins):
        seg = values[bin_edges[b]: bin_edges[b + 1]]
        weights[b + 1] = weights[b] + float(len(seg))
        sum1[b + 1] = sum1[b] + float(np.sum(seg))
        sum2[b + 1] = sum2[b] + float(np.sum(seg * seg))

    def _seg_cost(left: int, right: int) -> float:
        w = weights[right] - weights[left]
        if w <= 0:
            return 0.0
        s = sum1[right] - sum1[left]
        return max(0.0, (sum2[right] - sum2[left]) - (s * s) / w)

    min_bins = max(1, num_bins // (target_n * 6))
    if min_bins * target_n > num_bins:
        min_bins = 1

    inf = float("inf")
    dp = np.full((target_n + 1, num_bins + 1), inf, dtype=float)
    back = np.full((target_n + 1, num_bins + 1), -1, dtype=int)
    dp[0, 0] = 0.0
    for k in range(1, target_n + 1):
        low_j = k * min_bins
        high_j = num_bins - (target_n - k) * min_bins
        for j in range(low_j, high_j + 1):
            low_p = (k - 1) * min_bins
            high_p = j - min_bins
            for prev in range(low_p, high_p + 1):
                cand = dp[k - 1, prev] + _seg_cost(prev, j)
                if cand < dp[k, j]:
                    dp[k, j] = cand
                    back[k, j] = prev

    splits = [num_bins]
    cur = num_bins
    for k in range(target_n, 0, -1):
        prev = int(back[k, cur])
        splits.append(prev if prev >= 0 else 0)
        cur = splits[-1]
    splits.reverse()

    intervals = []
    for k in range(target_n):
        start_idx = int(bin_edges[splits[k]])
        end_idx = int(bin_edges[splits[k + 1]]) - 1
        intervals.append((start_idx, max(start_idx, end_idx)))
    return intervals


def _partition_curve_to_count(
    grid_lengths: np.ndarray,
    grid_thickness: np.ndarray,
    target_n: int,
) -> Dict[str, Optional[float]]:
    total_len = float(grid_lengths[-1] - grid_lengths[0])
    total_len_int = max(target_n, int(round(total_len)))
    fields = _empty_wall_fields()

    if target_n <= 1:
        fields["T1"] = round(float(np.median(grid_thickness)), 1)
        fields["TL1"] = total_len_int
        return fields

    if float(np.ptp(grid_thickness)) < 0.05 or len(grid_lengths) < target_n * 3:
        q, rem = divmod(total_len_int, target_n)
        flat_t = round(float(np.median(grid_thickness)), 1)
        for idx in range(target_n):
            fields[f"T{idx + 1}"] = flat_t
            fields[f"TL{idx + 1}"] = q + (1 if idx < rem else 0)
        return fields

    smoothed = _smooth(grid_thickness, window=11, poly=2)
    intervals = _dp_segment_boundaries(smoothed, target_n)
    plateaus = [
        _plateau_thickness(grid_thickness, start_i, end_i)
        for start_i, end_i in intervals
    ]

    # Identify optional transition spans between adjacent segments.
    flat_starts = [s for s, _ in intervals]
    flat_ends = [e for _, e in intervals]
    trans_ranges: List[Optional[tuple]] = [None] * (target_n - 1)
    for k in range(target_n - 1):
        left_t = plateaus[k]
        right_t = plateaus[k + 1]
        if abs(left_t - right_t) < 0.05:
            continue
        lo = min(left_t, right_t) + 0.05
        hi = max(left_t, right_t) - 0.05
        if lo >= hi:
            continue
        left_bound = flat_starts[k] + 1
        right_bound = flat_ends[k + 1] - 1
        t_left = flat_ends[k] + 1
        cursor = flat_ends[k]
        while cursor >= left_bound and lo <= float(smoothed[cursor]) <= hi:
            t_left = cursor
            cursor -= 1
        t_right = flat_starts[k + 1] - 1
        cursor = flat_starts[k + 1]
        while cursor <= right_bound and lo <= float(smoothed[cursor]) <= hi:
            t_right = cursor
            cursor += 1
        if t_right >= t_left:
            # Clamp to ensure adjacent flats retain >= 1 point.
            t_left = max(flat_starts[k] + 1, t_left)
            t_right = min(flat_ends[k + 1] - 1, t_right)
            if t_right >= t_left and float(grid_lengths[t_right] - grid_lengths[t_left]) >= 1.0:
                flat_ends[k] = t_left - 1
                flat_starts[k + 1] = t_right + 1
                trans_ranges[k] = (t_left, t_right)

    # Convert continuous grid boundaries into TL1..TLn and TLM1..TLM(n-1).
    for idx in range(target_n):
        fs = flat_starts[idx]
        fe = flat_ends[idx]
        if fe < fs:
            fs, fe = intervals[idx]
        fields[f"T{idx + 1}"] = _plateau_thickness(grid_thickness, fs, fe)

        seg_start_mm = float(grid_lengths[fs]) if idx > 0 else float(grid_lengths[0])
        if idx < target_n - 1:
            if trans_ranges[idx] is not None:
                seg_end_mm = float(grid_lengths[trans_ranges[idx][0]])
            else:
                seg_end_mm = float(grid_lengths[flat_starts[idx + 1]])
        else:
            seg_end_mm = float(grid_lengths[-1])
        fields[f"TL{idx + 1}"] = max(1.0, seg_end_mm - seg_start_mm)

        if idx < target_n - 1 and trans_ranges[idx] is not None:
            t_start, _ = trans_ranges[idx]
            fields[f"TLM{idx + 1}"] = max(1.0, float(grid_lengths[flat_starts[idx + 1]] - grid_lengths[t_start]))

    return _adjust_integer_lengths_sum(fields, target_n, total_len_int)


def _build_recommendations_by_count(
    grid_lengths: np.ndarray,
    grid_thickness: np.ndarray,
    runs: List[Dict[str, Any]],
    base_fields: Dict[str, Optional[float]],
) -> tuple:
    best_n = _detect_recommended_segment_count(base_fields, runs)
    active_flats = sum(
        1 for run in runs
        if run.get("label") == _FLAT_LABEL and float(run.get("length_mm") or 0) > 0
    )
    by_count: Dict[str, Dict[str, Optional[float]]] = {}
    for target_n in (1, 2, 3, 4):
        if target_n == best_n and _is_contiguous_valid_fields(base_fields, target_n):
            by_count[str(target_n)] = dict(base_fields)
            continue
        if target_n == 1:
            by_count["1"] = _partition_curve_to_count(grid_lengths, grid_thickness, 1)
            continue
        candidate = None
        if active_flats > target_n:
            candidate = _merge_runs_to_count(runs, grid_lengths, grid_thickness, target_n)
        if candidate is None:
            candidate = _partition_curve_to_count(grid_lengths, grid_thickness, target_n)
        by_count[str(target_n)] = candidate
    return best_n, by_count


def analyze_uploaded_wall(sections_full: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Segment the raw wall curve and rebuild the curve shown after upload.

    Segmentation uses the measured thickness, so a 1.46 ripple is not turned
    into 1.5 before the plateau is known. Plateau recommendations are the
    1-decimal median. The rebuilt curve snaps a plateau, including ripples
    within 0.1 mm, to that value, and draws each transition as a straight
    line between the neighbouring plateau thicknesses.
    """
    empty = {
        "fields": _empty_wall_fields(),
        "curve": [],
        "recommended_segments": None,
        "by_segment_count": {},
    }
    segmented = _segment_uploaded_wall(sections_full)
    if segmented is None:
        return empty
    grid_lengths, grid_thickness, runs = segmented
    if not runs:
        return empty
    base_fields = _fields_from_runs(runs, grid_thickness)
    recommended_segments, by_segment_count = _build_recommendations_by_count(
        grid_lengths,
        grid_thickness,
        runs,
        base_fields,
    )
    return {
        "fields": base_fields,
        "curve": _rebuild_wall_curve(grid_lengths, grid_thickness, runs),
        "recommended_segments": recommended_segments,
        "by_segment_count": by_segment_count,
    }


def recommend_wall_fields(sections_full: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Recommend T1–T4, TL1–TL4 and TLM1–TLM3 from the uploaded wall curve."""
    return analyze_uploaded_wall(sections_full)["fields"]


def recommend_wall_fields_for_count(
    sections_full: List[Dict[str, Any]],
    segment_count: int,
) -> Dict[str, Optional[float]]:
    """Recommend wall thicknesses and lengths tailored to `segment_count` (1–4)."""
    n = max(1, min(4, int(segment_count)))
    analyzed = analyze_uploaded_wall(sections_full)
    by_count = analyzed.get("by_segment_count") or {}
    if str(n) in by_count:
        return dict(by_count[str(n)])
    return dict(analyzed.get("fields") or _empty_wall_fields())


def thickness_curve_from_tl_t(
    tl_t_values: Dict[str, float],
    step_mm: float = 1.0,
) -> Dict[str, Any]:
    """Reverse: build a 1 mm wall-thickness curve from canonical TL/T values."""
    TL1 = float(tl_t_values.get("TL1", 0))
    TLM1 = float(tl_t_values.get("TLM1", 0))
    TL2 = float(tl_t_values.get("TL2", 0))
    TLM2 = float(tl_t_values.get("TLM2", 0))
    TL3 = float(tl_t_values.get("TL3", 0))
    TLM3 = float(tl_t_values.get("TLM3", 0))
    TL4 = float(tl_t_values.get("TL4", 0))
    T1 = float(tl_t_values.get("T1", 0))
    T2 = float(tl_t_values.get("T2", 0))
    T3 = float(tl_t_values.get("T3", 0))
    T4 = float(tl_t_values.get("T4", 0))

    total = TL1 + TLM1 + TL2 + TLM2 + TL3 + TLM3 + TL4
    if total <= 0:
        return {"length_mm": [], "thickness_mm": [], "total_length_mm": 0.0}

    grid = np.arange(0.0, total + step_mm * 0.5, step_mm)
    out_t = np.zeros_like(grid)
    for i, x in enumerate(grid):
        if x <= TL1:
            out_t[i] = T1
        elif x <= TL1 + TLM1:
            r = (x - TL1) / TLM1 if TLM1 > 0 else 0.0
            out_t[i] = T1 + r * (T2 - T1)
        elif x <= TL1 + TLM1 + TL2:
            out_t[i] = T2
        elif x <= TL1 + TLM1 + TL2 + TLM2:
            r = (x - (TL1 + TLM1 + TL2)) / TLM2 if TLM2 > 0 else 0.0
            out_t[i] = T2 + r * (T3 - T2)
        elif x <= TL1 + TLM1 + TL2 + TLM2 + TL3:
            out_t[i] = T3
        elif x <= TL1 + TLM1 + TL2 + TLM2 + TL3 + TLM3:
            r = (x - (TL1 + TLM1 + TL2 + TLM2 + TL3)) / TLM3 if TLM3 > 0 else 0.0
            out_t[i] = T3 + r * (T4 - T3)
        else:
            out_t[i] = T4

    return {
        "length_mm": [float(v) for v in grid],
        "thickness_mm": [float(v) for v in out_t],
        "total_length_mm": float(total),
    }
