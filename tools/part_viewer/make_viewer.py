# -*- coding: utf-8 -*-
"""管件测量与站位三维复原离线 WebGL 可视化生成器。

读取 part_viewer_out/_cache/ 下的规范化 STEP 与各算法测量缓存，输出：
  part_viewer_out/viewer/
    index.html
    <part>.html               （页内支持 A / B / C 算法切换 + Three.js 双 3D 视图）
    assets/three_bundle.min.js
    step/<part>_alg<A|B|C>_复原外径型腔.step
    step/<part>_alg<A|B|C>_复原+原管件.step
    open_viewer.py
    open_viewer.cmd

用法：
  python tools/part_viewer/make_viewer.py
  python tools/part_viewer/make_viewer.py H0A3Z2-DT 24TK_2052-2 24TK_1324-1 --algorithms A,B,C
"""
from __future__ import annotations

import argparse
import html
import json
import math
import shutil
import sys
import time
import traceback
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.pp.mesh_converter import shape_to_mesh  # noqa: E402
from core.pp.profile_qa.key_section import xy_from_section_row  # noqa: E402
from core.pp.tube.brep_sections import read_shape  # noqa: E402
from core.rfm.processors import ShapingProcessor  # noqa: E402

CACHE_DIR = ROOT / "part_viewer_out" / "_cache"
OUT_DIR = ROOT / "part_viewer_out" / "viewer"
SRC_DIR = ROOT / "gnt管件"
ASSET_BUNDLE = Path(__file__).with_name("assets") / "three_bundle.min.js"
VIEWER_TEMPLATE = Path(__file__).with_name("viewer_template.html")
INDEX_TEMPLATE = Path(__file__).with_name("index_template.html")

# 各管件未测出的算法及原因（来自 measure_run.log 的适用性校验失败信息）
ALG_FAILURE_REASONS: dict[str, dict[str, str]] = {
    "24TK_1324-1": {
        "B": "算法 B 要求 STEP 两端均有环形平面端面，本件不满足，请改用算法 A 或 C。",
    },
    "24TK_1324-31": {
        "B": "算法 B 要求端面法向与 X 轴夹角不超过 2.0°，本件实测 6.13°，超出容差。",
    },
    "24TK_2052-2": {
        "B": "算法 B 要求端面法向与 X 轴夹角不超过 2.0°，本件实测 30.97°，超出容差。",
    },
}


def r(v, n: int = 3) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(f):
        return 0.0
    return round(f, n)


def classify_station(sec: dict) -> str:
    """精确区分站位所属区段：straight / bridge / extrapolated / measured。"""
    if not isinstance(sec, dict):
        return "measured"
    src = str(sec.get("station_source") or "")
    if sec.get("end_straight_segment") or src == "end_straight_segment":
        return "straight"
    if sec.get("straight_junction_bridge") or src == "straight_junction_bridge":
        return "bridge"
    if str(sec.get("measurement_status") or "") == "extrapolated" or sec.get("overhang") is True:
        return "extrapolated"
    return "measured"


def decimate_2d(pts, n: int = 32) -> list[list[float]]:
    m = len(pts)
    if m <= 0:
        return []
    if m <= n:
        return [[r(p[0], 3), r(p[1], 3)] for p in pts]
    idx = [int(round(i * m / n)) % m for i in range(n)]
    return [[r(pts[i][0], 3), r(pts[i][1], 3)] for i in idx]


def decimate_3d(pts, n: int = 36) -> list[list[float]]:
    m = len(pts)
    if m <= 0:
        return []
    if m <= n:
        return [[r(p[0], 2), r(p[1], 2), r(p[2], 2)] for p in pts]
    idx = [int(round(i * m / n)) % m for i in range(n)]
    return [[r(pts[i][0], 2), r(pts[i][1], 2), r(pts[i][2], 2)] for i in idx]


def _station_world_ring(sec: dict, n: int = 36) -> np.ndarray:
    outline = sec.get("outline_3d")
    if isinstance(outline, list) and len(outline) >= 8:
        arr = np.asarray(outline, dtype=float)
        if len(arr) > n:
            idx = [int(round(i * len(arr) / n)) % len(arr) for i in range(n)]
            arr = arr[idx]
        return arr
    outer_2d = np.asarray(sec["outer_2d"], dtype=float)
    if len(outer_2d) > n:
        idx = [int(round(i * len(outer_2d) / n)) % len(outer_2d) for i in range(n)]
        outer_2d = outer_2d[idx]
    pos = np.asarray(sec["position"], dtype=float)
    bu = np.asarray(sec["basis_u"], dtype=float)
    bv = np.asarray(sec["basis_v"], dtype=float)
    return pos[None, :] + outer_2d[:, :1] * bu[None, :] + outer_2d[:, 1:2] * bv[None, :]


def _build_loft_fallback_mesh(valid_secs: list[dict], ring_pts: int = 48) -> tuple[np.ndarray, np.ndarray]:
    """当 B-rep 放样出现极端异常时，直接从对齐后的站位外轮廓环构建封闭三角网格。"""
    rings = []
    for sec in valid_secs:
        ring = _station_world_ring(sec, n=ring_pts)
        if len(ring) >= 8:
            rings.append((float(sec.get("cumulative_length") or 0.0), ring))
    if len(rings) < 2:
        raise ValueError("有效站位不足 2 个，无法生成放样网格")

    # 均匀抽稀避免三角数过多，保持约 160 个环
    if len(rings) > 160:
        idx = np.linspace(0, len(rings) - 1, 160, dtype=int)
        rings = [rings[i] for i in idx]

    # 对相邻环按最短总距离做旋转配准，避免扭转
    aligned = [rings[0][1]]
    m = len(aligned[0])
    for _s, ring in rings[1:]:
        if len(ring) != m:
            idx = [int(round(i * len(ring) / m)) % len(ring) for i in range(m)]
            ring = ring[idx]
        prev = aligned[-1]
        best_shift = 0
        best_cost = float("inf")
        # 先检测正反向
        for candidate in (ring, ring[::-1]):
            for shift in range(m):
                rolled = np.roll(candidate, -shift, axis=0)
                cost = float(np.sum((rolled - prev) ** 2))
                if cost < best_cost:
                    best_cost = cost
                    best_ring = rolled
        aligned.append(best_ring)

    verts = np.vstack(aligned)
    # 两端端盖中心点
    c0 = aligned[0].mean(axis=0)
    c1 = aligned[-1].mean(axis=0)
    idx_c0 = len(verts)
    idx_c1 = len(verts) + 1
    verts = np.vstack([verts, c0[None, :], c1[None, :]])

    faces = []
    n_rings = len(aligned)
    for r_idx in range(n_rings - 1):
        b0 = r_idx * m
        b1 = (r_idx + 1) * m
        for j in range(m):
            jn = (j + 1) % m
            faces.append([b0 + j, b1 + j, b1 + jn])
            faces.append([b0 + j, b1 + jn, b0 + jn])
    for j in range(m):
        jn = (j + 1) % m
        faces.append([idx_c0, jn, j])
        b_last = (n_rings - 1) * m
        faces.append([idx_c1, b_last + j, b_last + jn])
    return np.asarray(verts, dtype=float), np.asarray(faces, dtype=int)


def compute_signed_deviation(
    orig_ref_trimesh,
    orig_x_bounds: tuple[float, float],
    cav_verts: np.ndarray,
) -> tuple[list[float] | None, dict | None]:
    """计算复原表面顶点到原管件实测外表面的有符号距离。

    符号约定：
      - trimesh ProximityQuery.signed_distance 对实体内部为正、外部为负；
      - 取 dev = -signed_distance，使得：
        + 值 = 复原面偏在原管件外壁外侧（偏大）
        - 值 = 复原面偏在原管件外壁内侧（偏小）
    有效主体掩码按规范坐标系 X 轴过滤（排除两端外推超越端面的点）。
    """
    import trimesh

    if orig_ref_trimesh is None or len(cav_verts) == 0:
        return None, None
    try:
        sd = trimesh.proximity.ProximityQuery(orig_ref_trimesh).signed_distance(
            np.asarray(cav_verts, dtype=float)
        )
        # + 表示在原外壁外侧，- 表示在原外壁内侧
        d = -np.nan_to_num(np.asarray(sd, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
        xc = np.asarray(cav_verts, dtype=float)[:, 0]
        x_cav_min, x_cav_max = float(xc.min()), float(xc.max())
        o0, o1 = float(orig_x_bounds[0]), float(orig_x_bounds[1])
        margin = 1.0
        mask = (xc >= o0 + margin) & (xc <= o1 - margin)
        if int(mask.sum()) < 50:
            mask = np.ones_like(xc, dtype=bool)
        dm = d[mask]
        overhang_x = max(0.0, o0 - x_cav_min) + max(0.0, x_cav_max - o1)
        stat = {
            "min": r(float(d.min()), 4),
            "max": r(float(d.max()), 4),
            "mean": r(float(d.mean()), 4),
            "p50": r(float(np.percentile(np.abs(d), 50)), 4),
            "p95": r(float(np.percentile(np.abs(d), 95)), 4),
            "p99": r(float(np.percentile(np.abs(d), 99)), 4),
            "absmax": r(float(np.abs(d).max()), 4),
            "n": int(d.size),
            "tmin": r(float(dm.min()), 4),
            "tmax": r(float(dm.max()), 4),
            "tmean": r(float(dm.mean()), 4),
            "tp50": r(float(np.percentile(np.abs(dm), 50)), 4),
            "tp95": r(float(np.percentile(np.abs(dm), 95)), 4),
            "tp99": r(float(np.percentile(np.abs(dm), 99)), 4),
            "tabsmax": r(float(np.abs(dm).max()), 4),
            "tn": int(dm.size),
            "overhang": r(overhang_x, 2),
        }
        return [r(float(val), 3) for val in d], stat
    except Exception as exc:  # noqa: BLE001
        print(f"    偏差统计异常：{exc}", flush=True)
        return None, None


def export_step_shapes(path: Path, shapes: list) -> dict:
    """将规范坐标系下的一个或多个 shape 写出到 STEP 文件。"""
    from OCP.BRep import BRep_Builder
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound

    valid = [s for s in shapes if s is not None and not s.IsNull()]
    if not valid:
        return {"error": "没有可导出的有效实体"}

    path.parent.mkdir(parents=True, exist_ok=True)
    if len(valid) == 1:
        target = valid[0]
    else:
        builder = BRep_Builder()
        comp = TopoDS_Compound()
        builder.MakeCompound(comp)
        for shp in valid:
            builder.Add(comp, shp)
        target = comp

    writer = STEPControl_Writer()
    if writer.Transfer(target, STEPControl_AsIs) != IFSelect_RetDone:
        raise RuntimeError(f"STEP Transfer 失败: {path.name}")
    if writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"STEP Write 失败: {path.name}")

    return {
        "file": f"step/{path.name}",
        "name": path.name,
        "abs_path": str(path),
        "kb": int(max(1, path.stat().st_size // 1024)),
        "bodies": len(valid),
    }


def _pack_mesh(verts: np.ndarray, faces: np.ndarray, *, precision: int = 2) -> dict:
    v_round = np.round(np.asarray(verts, dtype=float), precision).reshape(-1).tolist()
    f_flat = np.asarray(faces, dtype=int).reshape(-1).tolist()
    return {
        "v": v_round,
        "t": f_flat,
        "vn": int(len(verts)),
        "fn": int(len(faces)),
    }


def _sort_mesh_for_progressive_loft(
    cav_verts: np.ndarray,
    cav_faces: np.ndarray,
    stations_info: list[dict],
    valid_secs: list[dict],
) -> tuple[np.ndarray, list[int]]:
    """按站位弧长从小到大排序复原网格三角形，并生成每个站位对应的 drawRange 截止索引。"""
    from scipy.spatial import cKDTree

    ring_pts = []
    ring_s = []
    for sec in valid_secs:
        pts = _station_world_ring(sec, n=36)
        s_val = float(sec.get("cumulative_length") or 0.0)
        if len(pts) > 0:
            ring_pts.append(pts)
            ring_s.append(np.full(len(pts), s_val, dtype=float))

    if not ring_pts or len(cav_faces) == 0:
        return cav_faces, [int(len(cav_faces) * 3)] * max(1, len(stations_info))

    cloud = np.vstack(ring_pts)
    cloud_s = np.concatenate(ring_s)
    tree = cKDTree(cloud)
    _, nn_idx = tree.query(cav_verts, k=1)
    v_s = cloud_s[nn_idx]

    tri_s = v_s[cav_faces].max(axis=1)
    order = np.argsort(tri_s, kind="mergesort")
    sorted_faces = cav_faces[order]
    sorted_tri_s = tri_s[order]

    tri_ends: list[int] = []
    total_idx = int(len(sorted_faces) * 3)
    prev_end = 0
    for st in stations_info:
        s_k = float(st["s"])
        cnt = int(np.searchsorted(sorted_tri_s, s_k + 1e-4, side="right")) * 3
        cnt = max(prev_end, min(total_idx, cnt))
        tri_ends.append(cnt)
        prev_end = cnt
    if tri_ends:
        tri_ends[-1] = total_idx
    return sorted_faces, tri_ends


def _select_skeleton_rings(valid_secs: list[dict], target_count: int = 85) -> list[dict]:
    n = len(valid_secs)
    if n == 0:
        return []
    zones = [classify_station(s) for s in valid_secs]
    must_idx = {0, n - 1}
    for i in range(1, n):
        if zones[i] != zones[i - 1]:
            must_idx.add(i - 1)
            must_idx.add(i)
    step = max(1, n // max(10, target_count))
    chosen = sorted(must_idx | set(range(0, n, step)))

    rings = []
    for i in chosen:
        sec = valid_secs[i]
        ring = _station_world_ring(sec, n=36)
        if len(ring) < 8:
            continue
        pos = sec.get("position") or [0.0, 0.0, 0.0]
        nrm = sec.get("normal") or [1.0, 0.0, 0.0]
        rings.append(
            {
                "s": r(sec.get("cumulative_length"), 2),
                "zone": zones[i],
                "pos": [r(v, 2) for v in pos],
                "n": [r(v, 4) for v in nrm],
                "pts": [[r(p[0], 2), r(p[1], 2), r(p[2], 2)] for p in ring],
            }
        )
    return rings


def _build_centerline_segments(secs: list[dict]) -> list[dict]:
    segs: list[dict] = []
    cur_zone = None
    cur_pts: list[list[float]] = []
    for sec in secs:
        pos = sec.get("position")
        if not (isinstance(pos, (list, tuple)) and len(pos) == 3):
            continue
        zone = classify_station(sec)
        pt = [r(pos[0], 2), r(pos[1], 2), r(pos[2], 2)]
        if zone != cur_zone:
            if cur_pts:
                # 衔接点重复保留，避免线段出现视觉缺口
                cur_pts.append(pt)
                segs.append({"zone": cur_zone, "pts": cur_pts})
                cur_pts = [pt]
            else:
                cur_pts = [pt]
            cur_zone = zone
        else:
            cur_pts.append(pt)
    if cur_pts:
        segs.append({"zone": cur_zone or "measured", "pts": cur_pts})
    return segs


def _build_profile_payload(data: dict, valid_secs: list[dict]) -> dict | None:
    pl = data.get("profile_lines")
    if not isinstance(pl, dict):
        return None
    out = {
        "reference_mode": pl.get("reference_mode"),
        "reference_side": pl.get("reference_side"),
        "reference_length_mm": r(pl.get("reference_length_mm"), 2),
        "shorter_side": pl.get("shorter_side"),
        "shorter_length_mm": r(pl.get("shorter_length_mm"), 2),
        "longer_length_mm": r(pl.get("longer_length_mm"), 2),
        "includes_straight_segment_mm": r(pl.get("includes_straight_segment_mm") or 0.0, 2),
        "upper": {
            "length_mm": r(((pl.get("upper") or {}).get("length_mm")), 2),
            "pts": [
                [r(p[0], 2), r(p[1], 2), r(p[2], 2)]
                for p in ((pl.get("upper") or {}).get("points") or [])
            ],
        },
        "lower": {
            "length_mm": r(((pl.get("lower") or {}).get("length_mm")), 2),
            "pts": [
                [r(p[0], 2), r(p[1], 2), r(p[2], 2)]
                for p in ((pl.get("lower") or {}).get("points") or [])
            ],
        },
    }
    # 提取算法 C 沿较短型线的法向切面方向采样向量，直观展示切刀方向
    samples = []
    with_ref = [s for s in valid_secs if isinstance(s.get("profile_point"), (list, tuple)) and len(s["profile_point"]) == 3]
    if with_ref:
        stride = max(1, len(with_ref) // 34)
        for s in with_ref[::stride]:
            samples.append(
                {
                    "s": r(s.get("cumulative_length"), 1),
                    "ref": [r(v, 2) for v in s["profile_point"]],
                    "pos": [r(v, 2) for v in (s.get("position") or s["profile_point"])],
                    "n": [r(v, 4) for v in (s.get("normal") or [1.0, 0.0, 0.0])],
                }
            )
    out["normal_samples"] = samples
    return out


def build_algo_payload(
    part_name: str,
    alg: str,
    data: dict,
    orig_shape,
    orig_ref_trimesh,
    orig_x_bounds: tuple[float, float],
    step_dir: Path,
    *,
    skip_step: bool = False,
) -> dict:
    raw_secs = list(data.get("sections_full") or [])
    valid_secs = [
        s
        for s in raw_secs
        if not s.get("straight_fill")
        and isinstance(s.get("outer_2d"), list)
        and len(s["outer_2d"]) >= 8
        and s.get("basis_u")
        and s.get("basis_v")
    ]
    if len(valid_secs) < 2:
        raise ValueError(f"[{part_name}][{alg}] 有效站位不足 2 个")

    # 曲线与单站详情数据（全量保留<=900站，确保 1mm 站距逐站精度）
    if len(valid_secs) > 900:
        keep_idx = np.linspace(0, len(valid_secs) - 1, 900, dtype=int)
        st_secs = [valid_secs[int(i)] for i in keep_idx]
    else:
        st_secs = valid_secs

    curves_s, curves_p, curves_t, curves_deq, curves_xl, curves_yl, curves_zone = [], [], [], [], [], [], []
    stations = []
    for idx, sec in enumerate(st_secs):
        s_val = float(sec.get("cumulative_length") or 0.0)
        p_val = float(sec.get("perimeter") or 0.0)
        t_val = float(sec.get("wall_thickness") or 0.0)
        zone = classify_station(sec)
        try:
            dims = xy_from_section_row(sec)
            xl = float(dims[0]) if dims else 0.0
            yl = float(dims[1]) if dims else 0.0
        except Exception:  # noqa: BLE001
            xl = yl = 0.0

        curves_s.append(r(s_val, 2))
        curves_p.append(r(p_val, 3))
        curves_t.append(r(t_val, 4))
        curves_deq.append(r(p_val / math.pi, 3))
        curves_xl.append(r(xl, 3))
        curves_yl.append(r(yl, 3))
        curves_zone.append(zone)

        pos = np.asarray(sec.get("position") or [0.0, 0.0, 0.0], dtype=float)
        nrm = np.asarray(sec.get("normal") or [1.0, 0.0, 0.0], dtype=float)
        bu = np.asarray(sec.get("basis_u") or [0.0, 1.0, 0.0], dtype=float)
        bv = np.asarray(sec.get("basis_v") or [0.0, 0.0, 1.0], dtype=float)

        ref_uv = None
        if isinstance(sec.get("profile_point"), (list, tuple)) and len(sec["profile_point"]) == 3:
            delta = np.asarray(sec["profile_point"], dtype=float) - pos
            ref_uv = [r(float(np.dot(delta, bu)), 3), r(float(np.dot(delta, bv)), 3)]

        inner = sec.get("inner_2d") or []
        stations.append(
            {
                "idx": idx,
                "s": r(s_val, 2),
                "p": r(p_val, 3),
                "d": r(p_val / math.pi, 3),
                "t": r(t_val, 4),
                "a": r(xl, 3),
                "b": r(yl, 3),
                "zone": zone,
                "pos": [r(v, 2) for v in pos],
                "n": [r(v, 4) for v in nrm],
                "bu": [r(v, 4) for v in bu],
                "bv": [r(v, 4) for v in bv],
                "o": decimate_2d(sec["outer_2d"], n=32),
                "in": decimate_2d(inner, n=28) if len(inner) >= 8 else [],
                "ref_uv": ref_uv,
            }
        )

    # 重建站位放样外径实体
    cav_shape = None
    fallback_mesh_used = False
    loft_error = None
    selected_count = 0
    try:
        proc = ShapingProcessor()
        proc.set_sections(valid_secs)
        proc.generate_model()
        cav_shape = proc.shape
        selected_count = len(getattr(proc, "selected_station_indices", []) or [])
        m_dict = shape_to_mesh(cav_shape, tolerance=0.25, angular_tolerance=0.30)
        cav_verts = np.asarray(m_dict["vertices"], dtype=float).reshape(-1, 3)
        cav_faces = np.asarray(m_dict["faces"], dtype=int).reshape(-1, 3)
    except Exception as exc:  # noqa: BLE001
        loft_error = str(exc)
        fallback_mesh_used = True
        print(f"  [{part_name}][算法 {alg}] ⚠️ ShapingProcessor 放样失败（启用网格兜底）：{exc}", flush=True)
        cav_verts, cav_faces = _build_loft_fallback_mesh(valid_secs, ring_pts=48)

    sorted_faces, tri_end_by_station = _sort_mesh_for_progressive_loft(
        cav_verts, cav_faces, stations, valid_secs
    )
    cav_d, dev_stat = compute_signed_deviation(orig_ref_trimesh, orig_x_bounds, cav_verts)

    cav_mesh_packed = _pack_mesh(cav_verts, sorted_faces, precision=2)
    cav_mesh_packed["d"] = cav_d or []
    cav_mesh_packed["tri_end"] = tri_end_by_station

    # 导出 STEP 模型（规范坐标系，不重复刚体对齐）
    step_cav = {}
    step_comb = {}
    if not skip_step and cav_shape is not None:
        try:
            step_cav = export_step_shapes(
                step_dir / f"{part_name}_alg{alg}_复原外径型腔.step",
                [cav_shape],
            )
            step_comb = export_step_shapes(
                step_dir / f"{part_name}_alg{alg}_复原+原管件.step",
                [cav_shape, orig_shape],
            )
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            step_cav = {"error": str(exc)}
            step_comb = {"error": str(exc)}

    straight_meta = data.get("end_straight_segments") or {}
    large_end = straight_meta.get("large_end") or {}
    small_end = straight_meta.get("small_end") or {}
    aq = data.get("analysis_quality") or {}
    profile_payload = _build_profile_payload(data, valid_secs)

    # 提取外推/直管段区间标尺（供 2D 曲线底色渲染）
    extrap_spans = []
    cur_start = None
    for s_val, z_val in zip(curves_s, curves_zone):
        if z_val == "extrapolated":
            if cur_start is None:
                cur_start = s_val
            cur_end = s_val
        else:
            if cur_start is not None:
                extrap_spans.append([cur_start, cur_end])
                cur_start = None
    if cur_start is not None:
        extrap_spans.append([cur_start, curves_s[-1]])

    return {
        "alg": alg,
        "length": r(data.get("center_line_length") or curves_s[-1], 2),
        "sections_count": len(raw_secs),
        "measured_count": int(aq.get("measured_station_count") or sum(1 for z in curves_zone if z in ("measured", "straight"))),
        "loft_rings_count": int(selected_count),
        "fallback_mesh": fallback_mesh_used,
        "loft_error": loft_error,
        "d_min": r(min(curves_deq), 3),
        "d_max": r(max(curves_deq), 3),
        "t_min": r(min(curves_t), 4),
        "t_max": r(max(curves_t), 4),
        "t_median": r((data.get("wall_thickness_stats") or {}).get("median_mm") or (np.median(curves_t) if curves_t else 0.0), 4),
        "volume": r(data.get("volume"), 2),
        "bbox": [r(v, 2) for v in (data.get("bounding_box") or [])],
        "coverage_ratio": r(aq.get("coverage_ratio"), 6),
        "extrapolated_count": int((aq.get("end_treatment") or {}).get("extrapolated_station_count") or 0),
        "center_definition": aq.get("center_definition"),
        "station_axis_definition": aq.get("station_axis_definition"),
        "requires_review": bool(aq.get("requires_review")),
        "review_station_count": int(aq.get("review_station_count") or 0),
        "station_step_mm": r(aq.get("station_step_mm"), 3),
        "zones_count": {
            "straight": sum(1 for z in curves_zone if z == "straight"),
            "bridge": sum(1 for z in curves_zone if z == "bridge"),
            "measured": sum(1 for z in curves_zone if z == "measured"),
            "extrapolated": sum(1 for z in curves_zone if z == "extrapolated"),
        },
        "zone_spans": {
            "straight": [0.0, r(large_end.get("length_mm"), 2)] if large_end.get("trimmed") and large_end.get("length_mm") else None,
            "extrapolated": extrap_spans,
        },
        "curves": {
            "s": curves_s,
            "p": curves_p,
            "t": curves_t,
            "d_eq": curves_deq,
            "xl": curves_xl,
            "yl": curves_yl,
            "zone": curves_zone,
        },
        "stations": stations,
        "cav_mesh": cav_mesh_packed,
        "dev_stat": dev_stat,
        "step_cav": step_cav,
        "step_comb": step_comb,
        "skeleton": {
            "rings": _select_skeleton_rings(valid_secs, target_count=85),
            "centerline_segments": _build_centerline_segments(valid_secs),
            "straight_end": straight_meta,
            "profile_lines": profile_payload,
        },
        "warnings": list(aq.get("warnings") or []),
    }


def _discover_parts(cache_dir: Path, requested: list[str]) -> list[str]:
    if requested:
        out = []
        for raw in requested:
            stem = raw[:-4] if raw.lower().endswith(".stp") else (raw[:-5] if raw.lower().endswith(".step") else raw)
            out.append(stem)
        return out
    parts = set()
    for p in cache_dir.glob("*_alg*_measured.json"):
        name = p.name.split("_alg")[0]
        parts.add(name)
    return sorted(parts)


def _resample_on_grid(s, y, grid: np.ndarray) -> np.ndarray:
    s_arr = np.asarray(s, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    if s_arr.size < 2 or y_arr.size != s_arr.size:
        return np.full(grid.shape, np.nan, dtype=float)
    order = np.argsort(s_arr, kind="mergesort")
    s_sorted = s_arr[order]
    y_sorted = y_arr[order]
    keep = np.concatenate(([True], np.diff(s_sorted) > 1e-9))
    s_sorted = s_sorted[keep]
    y_sorted = y_sorted[keep]
    if s_sorted.size < 2:
        return np.full(grid.shape, np.nan, dtype=float)
    return np.interp(grid, s_sorted, y_sorted, left=np.nan, right=np.nan)


def _diff_stat(series: np.ndarray) -> dict | None:
    d = np.asarray(series, dtype=float)
    d = d[np.isfinite(d)]
    if d.size == 0:
        return None
    ad = np.abs(d)
    return {
        "n": int(d.size),
        "p50": r(float(np.percentile(ad, 50)), 4),
        "p95": r(float(np.percentile(ad, 95)), 4),
        "max": r(float(ad.max()), 4),
        "mean_signed": r(float(d.mean()), 4),
        "min_signed": r(float(d.min()), 4),
        "max_signed": r(float(d.max()), 4),
    }


def _build_alg_compare(alg_payloads: dict[str, dict]) -> dict:
    """构建多算法对比数据：基础量差异 + 逐站壁厚曲线差异（双口径对齐）。"""
    algs = [k for k in ("A", "B", "C") if k in alg_payloads]
    if len(algs) < 2:
        return {"pairs": [], "algs": algs, "note": "该管件仅有一种算法测量成功，无需横向对比"}

    basic = {}
    for k in algs:
        p = alg_payloads[k]
        bb = p.get("bbox") or []
        basic[k] = {
            "length": p.get("length"),
            "stations": len(p.get("stations") or []),
            "t_median": p.get("t_median"),
            "t_min": p.get("t_min"),
            "t_max": p.get("t_max"),
            "d_min": p.get("d_min"),
            "d_max": p.get("d_max"),
            "coverage_ratio": p.get("coverage_ratio"),
            "extrapolated_count": p.get("extrapolated_count"),
            "volume": p.get("volume"),
            "bbox": bb,
            "bbox_dim": [
                r(bb[3] - bb[0], 2) if len(bb) == 6 else None,
                r(bb[4] - bb[1], 2) if len(bb) == 6 else None,
                r(bb[5] - bb[2], 2) if len(bb) == 6 else None,
            ],
            "center_definition": p.get("center_definition"),
            "station_axis_definition": p.get("station_axis_definition"),
            "requires_review": p.get("requires_review"),
            "review_station_count": p.get("review_station_count"),
            "loft_rings_count": p.get("loft_rings_count"),
        }

    frac_axis = [round(i / 100.0, 4) for i in range(101)]
    pairs = []
    for i in range(len(algs)):
        for j in range(i + 1, len(algs)):
            ka, kb = algs[i], algs[j]
            pa, pb = alg_payloads[ka], alg_payloads[kb]
            ca, cb = pa.get("curves") or {}, pb.get("curves") or {}
            s_a, s_b = ca.get("s") or [], cb.get("s") or []
            t_a, t_b = ca.get("t") or [], cb.get("t") or []
            d_a, d_b = ca.get("d_eq") or [], cb.get("d_eq") or []
            len_a = float(pa.get("length") or (s_a[-1] if s_a else 0.0))
            len_b = float(pb.get("length") or (s_b[-1] if s_b else 0.0))
            min_len = min(len_a, len_b)
            if min_len <= 0:
                continue

            # 口径 1：相对轴向位置（按各自全长归一化 0~1，解决全长不等）
            g_frac = np.asarray(frac_axis, dtype=float)
            t_frac_a = _resample_on_grid(np.divide(s_a, len_a) if len_a else s_a, t_a, g_frac)
            t_frac_b = _resample_on_grid(np.divide(s_b, len_b) if len_b else s_b, t_b, g_frac)
            d_frac_a = _resample_on_grid(np.divide(s_a, len_a) if len_a else s_a, d_a, g_frac)
            d_frac_b = _resample_on_grid(np.divide(s_b, len_b) if len_b else s_b, d_b, g_frac)
            diff_t_frac = t_frac_b - t_frac_a
            diff_d_frac = d_frac_b - d_frac_a

            # 口径 2：绝对轴向弧长（0 ~ 两者较短全长，1mm 等距）
            n_abs = max(2, int(round(min_len)) + 1)
            g_abs = np.linspace(0.0, min_len, n_abs)
            t_abs_a = _resample_on_grid(s_a, t_a, g_abs)
            t_abs_b = _resample_on_grid(s_b, t_b, g_abs)
            d_abs_a = _resample_on_grid(s_a, d_a, g_abs)
            d_abs_b = _resample_on_grid(s_b, d_b, g_abs)
            diff_t_abs = t_abs_b - t_abs_a
            diff_d_abs = d_abs_b - d_abs_a

            pairs.append(
                {
                    "a": ka,
                    "b": kb,
                    "length_a": r(len_a, 2),
                    "length_b": r(len_b, 2),
                    "length_diff": r(len_b - len_a, 2),
                    "overlap_mm": r(min_len, 2),
                    "frac_axis": frac_axis,
                    "d_eq_a_frac": [r(v, 3) for v in d_frac_a.tolist()],
                    "d_eq_b_frac": [r(v, 3) for v in d_frac_b.tolist()],
                    "t_a_frac": [r(v, 4) for v in t_frac_a.tolist()],
                    "t_b_frac": [r(v, 4) for v in t_frac_b.tolist()],
                    "t_diff_frac": [r(v, 4) for v in diff_t_frac.tolist()],
                    "d_eq_diff_frac": [r(v, 3) for v in diff_d_frac.tolist()],
                    "t_stat_frac": _diff_stat(diff_t_frac),
                    "d_eq_stat_frac": _diff_stat(diff_d_frac),
                    "abs_axis": [r(v, 2) for v in g_abs.tolist()],
                    "t_a_abs": [r(v, 4) for v in t_abs_a.tolist()],
                    "t_b_abs": [r(v, 4) for v in t_abs_b.tolist()],
                    "t_diff_abs": [r(v, 4) for v in diff_t_abs.tolist()],
                    "d_eq_a_abs": [r(v, 3) for v in d_abs_a.tolist()],
                    "d_eq_b_abs": [r(v, 3) for v in d_abs_b.tolist()],
                    "d_eq_diff_abs": [r(v, 3) for v in diff_d_abs.tolist()],
                    "t_stat_abs": _diff_stat(diff_t_abs),
                    "d_eq_stat_abs": _diff_stat(diff_d_abs),
                }
            )

    return {
        "algs": algs,
        "basic": basic,
        "pairs": pairs,
        "excluded_alg": None,
        "notes": [],
    }


def build_part_page(
    part_name: str,
    algorithms: list[str],
    all_part_names: list[str],
    *,
    cache_dir: Path,
    out_dir: Path,
    skip_step: bool = False,
) -> dict | None:
    import trimesh

    canon_stp = cache_dir / f"{part_name}_canonical.stp"
    if not canon_stp.is_file():
        print(f"[{part_name}] 跳过：缺少规范 STEP 缓存 {canon_stp}", flush=True)
        return None

    available_algs: dict[str, Path] = {}
    for alg in algorithms:
        p = cache_dir / f"{part_name}_alg{alg}_measured.json"
        if p.is_file():
            available_algs[alg] = p
    if not available_algs:
        print(f"[{part_name}] 跳过：未找到任何算法测量缓存", flush=True)
        return None

    t0 = time.time()
    print(f"[{part_name}] 载入规范实体并提取基准网格 ...", flush=True)
    orig_shape = read_shape(str(canon_stp))

    # 高精度参考网格用于 signed_distance，展示网格供 Three.js（A/B/C 共用一份）
    ref_raw = shape_to_mesh(orig_shape, tolerance=0.15, angular_tolerance=0.22)
    ref_v = np.asarray(ref_raw["vertices"], dtype=float).reshape(-1, 3)
    ref_f = np.asarray(ref_raw["faces"], dtype=int).reshape(-1, 3)
    orig_ref_trimesh = trimesh.Trimesh(vertices=ref_v, faces=ref_f, process=True)
    orig_x_bounds = (float(ref_v[:, 0].min()), float(ref_v[:, 0].max()))

    disp_raw = shape_to_mesh(orig_shape, tolerance=0.28, angular_tolerance=0.32)
    disp_v = np.asarray(disp_raw["vertices"], dtype=float).reshape(-1, 3)
    disp_f = np.asarray(disp_raw["faces"], dtype=int).reshape(-1, 3)
    orig_mesh_packed = _pack_mesh(disp_v, disp_f, precision=2)
    bbox = [
        r(float(disp_v[:, 0].min()), 2),
        r(float(disp_v[:, 1].min()), 2),
        r(float(disp_v[:, 2].min()), 2),
        r(float(disp_v[:, 0].max()), 2),
        r(float(disp_v[:, 1].max()), 2),
        r(float(disp_v[:, 2].max()), 2),
    ]

    canon_meta = {}
    canon_meta_path = cache_dir / f"{part_name}_canonical_meta.json"
    if canon_meta_path.is_file():
        canon_meta = json.loads(canon_meta_path.read_text(encoding="utf-8"))

    alg_payloads: dict[str, dict] = {}
    step_dir = out_dir / "step"
    source_file = f"{part_name}.stp"
    for alg, json_path in available_algs.items():
        data = json.loads(json_path.read_text(encoding="utf-8"))
        source_file = data.get("source_file") or source_file
        if not canon_meta and isinstance(data.get("canonical_preprocessing"), dict):
            canon_meta = data["canonical_preprocessing"]
        alg_obj = build_algo_payload(
            part_name,
            alg,
            data,
            orig_shape,
            orig_ref_trimesh,
            orig_x_bounds,
            step_dir,
            skip_step=skip_step,
        )
        alg_payloads[alg] = alg_obj
        ds = alg_obj.get("dev_stat") or {}
        print(
            f"  [{part_name}][算法 {alg}] 复原顶点={alg_obj['cav_mesh']['vn']} · "
            f"主体 P50={ds.get('tp50')} / P95={ds.get('tp95')} / P99={ds.get('tp99')} mm",
            flush=True,
        )

    default_alg = "C" if "C" in alg_payloads else ("A" if "A" in alg_payloads else next(iter(alg_payloads)))

    # 多算法对比数据（默认排除 24TK_1324-2 的算法 A，见用户口径）
    compare_src = dict(alg_payloads)
    compare_excluded = None
    if part_name == "24TK_1324-2" and "A" in compare_src:
        compare_excluded = "A"
        compare_src.pop("A", None)
    alg_compare = _build_alg_compare(compare_src)
    if compare_excluded:
        alg_compare["excluded_alg"] = compare_excluded
        alg_compare["notes"].append(
            "24TK_1324-2 的算法 A 按要求不参与对比（其端部外推 24 站、全长 767.63 mm 明显长于 B/C，"
            "与本件其它算法口径不可比），仅对比 B 与 C。"
        )
    for alg_name in ("A", "B", "C"):
        if alg_name not in alg_payloads and alg_name in ALG_FAILURE_REASONS.get(part_name, {}):
            alg_compare["notes"].append(
                f"算法 {alg_name} 该管件未测出：{ALG_FAILURE_REASONS[part_name][alg_name]}"
            )

    payload = {
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "parts": [{"name": n, "href": f"{n}.html", "selected": n == part_name} for n in all_part_names],
        "part": {
            "name": part_name,
            "file": source_file,
            "default_alg": default_alg,
            "available_algs": list(alg_payloads.keys()),
            "canonical": canon_meta,
            "bbox": bbox,
            "orig_mesh": orig_mesh_packed,
            "algorithms": alg_payloads,
            "alg_compare": alg_compare,
        },
    }

    tpl = VIEWER_TEMPLATE.read_text(encoding="utf-8")
    out_html = out_dir / f"{part_name}.html"
    body_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    out_html.write_text(tpl.replace("__DATA__", body_json), encoding="utf-8")
    size_mb = out_html.stat().st_size / 1024 / 1024
    print(f"[{part_name}] 生成页面 {out_html.name} ({size_mb:.2f} MB, 耗时 {time.time() - t0:.1f}s)", flush=True)

    first_alg = alg_payloads[default_alg]
    straight_meta = first_alg["skeleton"].get("straight_end") or {}
    large_len = float((straight_meta.get("large_end") or {}).get("length_mm") or 0.0) if (straight_meta.get("large_end") or {}).get("trimmed") else 0.0
    small_tip = (straight_meta.get("small_end") or {}).get("tip")

    index_algs = {}
    for k, v in alg_payloads.items():
        pl = (v.get("skeleton") or {}).get("profile_lines") or {}
        ref_txt = None
        if pl.get("reference_side"):
            side_cn = "上型线(+Y)" if pl["reference_side"] == "upper" else "下型线(-Y)"
            ref_txt = f"{side_cn} {pl.get('shorter_length_mm')}mm"
        index_algs[k] = {
            "length": v["length"],
            "stations": len(v["stations"]),
            "dev_stat": v["dev_stat"],
            "step_cav": v["step_cav"],
            "step_comb": v["step_comb"],
            "profile_ref": ref_txt,
        }

    return {
        "name": part_name,
        "file": source_file,
        "href": f"{part_name}.html",
        "d_min": min(a["d_min"] for a in alg_payloads.values()),
        "d_max": max(a["d_max"] for a in alg_payloads.values()),
        "t_min": min(a["t_min"] for a in alg_payloads.values()),
        "t_max": max(a["t_max"] for a in alg_payloads.values()),
        "large_straight_mm": large_len,
        "small_straight_tip": small_tip,
        "size_mb": size_mb,
        "algorithms": index_algs,
    }


def write_launcher(out_dir: Path) -> None:
    serve = '''# -*- coding: utf-8 -*-
"""本地 HTTP 静态服务器，支持正常下载规范坐标系复原 STEP 文件。"""
import http.server
import os
import socket
import socketserver
import threading
import webbrowser

os.chdir(os.path.dirname(os.path.abspath(__file__)))

s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


url = f"http://127.0.0.1:{port}/index.html"
print("=" * 64)
print(" 管件测量与站位三维复原可视化 - 本地预览服务")
print(" 访问地址: " + url)
print(" 关闭此窗口即可停止服务。")
print("=" * 64)

threading.Timer(0.6, lambda: webbrowser.open(url)).start()
with socketserver.TCPServer(("127.0.0.1", port), Handler) as httpd:
    httpd.serve_forever()
'''
    cmd = '''@echo off
setlocal
cd /d "%~dp0"
echo 正在启动本地可视化预览服务（关闭此窗口即可退出）...
if exist "__PY__" (
  "__PY__" -u open_viewer.py
) else (
  python -u open_viewer.py
)
pause
'''
    py = sys.executable or "python"
    (out_dir / "open_viewer.py").write_text(serve, encoding="utf-8")
    (out_dir / "open_viewer.cmd").write_text(cmd.replace("__PY__", py), encoding="gbk", newline="\r\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="生成离线 Three.js 管件测量与站位三维复原页面")
    parser.add_argument("parts", nargs="*", help="管件名（如 H0A3Z2-DT）；留空处理所有已缓存管件")
    parser.add_argument("--algorithms", default="A,B,C", help="加载的算法集合，默认 A,B,C")
    parser.add_argument("--cache-dir", default=str(CACHE_DIR), help="测量缓存目录")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="HTML 输出目录")
    parser.add_argument("--skip-step", action="store_true", help="跳过 STEP 导出以加快页面调试重编")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not ASSET_BUNDLE.is_file():
        raise FileNotFoundError(f"缺少本地 Three.js 离线脚本：{ASSET_BUNDLE}")
    assets_out = out_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ASSET_BUNDLE, assets_out / ASSET_BUNDLE.name)

    algorithms = [a.strip().upper() for a in args.algorithms.split(",") if a.strip()]
    part_names = _discover_parts(cache_dir, args.parts)
    if not part_names:
        print(f"在 {cache_dir} 未发现任何测量缓存，请先运行 measure_all.py", file=sys.stderr)
        return 1

    built_items = []
    for name in part_names:
        item = build_part_page(
            name,
            algorithms,
            part_names,
            cache_dir=cache_dir,
            out_dir=out_dir,
            skip_step=args.skip_step,
        )
        if item is not None:
            built_items.append(item)

    idx_payload = json.dumps(
        {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": built_items},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    (out_dir / "index.html").write_text(
        INDEX_TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", idx_payload),
        encoding="utf-8",
    )
    write_launcher(out_dir)
    print(f"\n全部完成：共生成 {len(built_items)} 个管件页面 -> {out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
