"""独立测量算法 A：基于 xOy 交线中较短型线的法向截面测量引擎（仅支持 STEP）。

算法定义：
1. 在规范化坐标系下，用 xOy 平面（``z = 0``，法向 ``[0, 0, 1]``）与管件实体求交，
   从上下两个纵剖闭合环中剔除两端壁厚短端边，分离出外表面的**上型线**（``+Y`` 侧）
   与**下型线**（``-Y`` 侧），分别按「大径端 → 小径端」排列并计算弧长。
2. 比较两条型线的长度，选出较短的一条作为基准型线。
3. 不使用中心线/中心点布站；沿较短基准型线按站距（默认 1 mm）依次取基准点
   ``P_ref(s)``，并以该点处型线切向 ``T_ref(s)`` 为法向切面，调用原生 B-rep
   截面测量提取与 A/B 完全同构的轮廓、周长与壁厚数据。
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Callable, Optional

import numpy as np
from scipy.interpolate import CubicSpline
from scipy.signal import savgol_filter

from .brep_engine import section_record
from .brep_sections import read_shape
from .fixed_x_engine import _as_local_section, measure_custom_planes
from .geometry import sparse_indices_by_arc_length
from .section_pool import measurement_workers
from .station_plan import decimate_rows, expand_rows, station_grid_mm, station_step_mm

logger = logging.getLogger(__name__)

_FINE_DEFLECTION = 0.003
_PROFILE_REFERENCE_MODES = ("shorter", "upper", "lower")


def normalize_profile_reference(value: Optional[str]) -> str:
    """规范化算法 A 基准型线选择参数（默认 ``'shorter'``）。"""
    if value is None:
        return "shorter"
    raw = str(value).strip().lower()
    if not raw or raw in ("shorter", "auto", "default"):
        return "shorter"
    if raw in ("upper", "lower"):
        return raw
    raise ValueError(f"无效的算法 A 基准型线：{value}（可选：shorter / upper / lower）")


def _progress(cb: Optional[Callable[[int, str], None]], pct: int, msg: str) -> None:
    if cb is None:
        return
    try:
        cb(int(pct), str(msg))
    except Exception:  # noqa: BLE001
        pass


def _arc(points: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) < 2:
        return np.zeros(len(pts), dtype=float)
    return np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]


def _edge_points(edge, deflection: float = 0.005) -> np.ndarray:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.TopAbs import TopAbs_REVERSED

    curve = BRepAdaptor_Curve(edge)
    samples = GCPnts_QuasiUniformDeflection(curve, float(deflection))
    if samples.IsDone() and samples.NbPoints() >= 2:
        pts = np.array(
            [samples.Value(i).Coord() for i in range(1, samples.NbPoints() + 1)],
            dtype=float,
        )
    else:
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        pts = np.array([curve.Value(float(u)).Coord() for u in np.linspace(u0, u1, 17)], dtype=float)
    if edge.Orientation() == TopAbs_REVERSED:
        pts = pts[::-1].copy()
    return pts


def _tangent_at_end(pts: np.ndarray, *, at_start: bool) -> np.ndarray:
    if len(pts) < 2:
        return np.array([1.0, 0.0, 0.0], dtype=float)
    if at_start:
        for i in range(1, len(pts)):
            v = pts[i] - pts[0]
            norm = float(np.linalg.norm(v))
            if norm > 1e-7:
                return v / norm
    else:
        for i in range(len(pts) - 2, -1, -1):
            v = pts[-1] - pts[i]
            norm = float(np.linalg.norm(v))
            if norm > 1e-7:
                return v / norm
    return np.array([1.0, 0.0, 0.0], dtype=float)


def _turn_angle_deg(t1: np.ndarray, t2: np.ndarray) -> float:
    dot = float(np.clip(np.dot(t1, t2), -1.0, 1.0))
    return float(np.degrees(np.arccos(dot)))


def _split_closed_wire_into_walls(wire, op, x_min: float, x_max: float, deflection: float) -> tuple[np.ndarray, np.ndarray]:
    """把一条 xOy 纵剖闭合环从两端壁厚短边处断开，返回两条开放长链（外壁/内壁点列）。"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    span = max(x_max - x_min, 1e-6)
    edges_info: list[dict] = []
    wexp = BRepTools_WireExplorer(wire)
    while wexp.More():
        edge = wexp.Current()
        pts = _edge_points(edge, deflection=deflection)
        prop = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, prop)
        length = float(prop.Mass())

        anc_face = TopoDS_Shape()
        is_end_plane = False
        if op is not None and op.HasAncestorFaceOn1(edge, anc_face):
            try:
                surf = BRepAdaptor_Surface(TopoDS.Face_s(anc_face))
                if surf.GetType() == GeomAbs_Plane:
                    fn = np.array(surf.Plane().Axis().Direction().Coord(), dtype=float)
                    # 端面法向大概率沿管件主向 (+X)，与管身平 cheek 区分
                    if abs(float(fn[0])) > 0.45:
                        is_end_plane = True
            except Exception:  # noqa: BLE001
                pass

        mid = pts[len(pts) // 2]
        edges_info.append({
            "pts": pts,
            "length": length,
            "is_end_plane": is_end_plane,
            "mid_x": float(mid[0]),
            "t_start": _tangent_at_end(pts, at_start=True),
            "t_end": _tangent_at_end(pts, at_start=False),
        })
        wexp.Next()

    n = len(edges_info)
    if n < 4:
        raise ValueError(f"xOy 纵剖环边数过少（{n} 条），无法分离内外壁型线")

    total_loop_len = sum(e["length"] for e in edges_info)
    max_cap_len = max(25.0, min(60.0, 0.08 * total_loop_len))

    for i, item in enumerate(edges_info):
        prev_item = edges_info[(i - 1) % n]
        next_item = edges_info[(i + 1) % n]
        a_in = _turn_angle_deg(prev_item["t_end"], item["t_start"])
        a_out = _turn_angle_deg(item["t_end"], next_item["t_start"])
        item["min_corner_deg"] = min(a_in, a_out)
        item["sum_corner_deg"] = a_in + a_out

    # 先按「平面端盖短边」或「两端呈明显折角的壁厚短边」识别两端断点
    def _cap_candidates(near_small: bool) -> list[int]:
        out = []
        for idx, item in enumerate(edges_info):
            if item["length"] > max_cap_len:
                continue
            in_zone = (
                (item["mid_x"] - x_min) <= 0.18 * span
                if near_small
                else (x_max - item["mid_x"]) <= 0.18 * span
            )
            if not in_zone:
                continue
            if item["is_end_plane"] or item["min_corner_deg"] >= 35.0:
                out.append(idx)
        if not out:
            # 宽限：放宽到区域内转角总和最大且长度 < 30 mm 的短边
            for idx, item in enumerate(edges_info):
                if item["length"] > max(30.0, max_cap_len):
                    continue
                in_zone = (
                    (item["mid_x"] - x_min) <= 0.25 * span
                    if near_small
                    else (x_max - item["mid_x"]) <= 0.25 * span
                )
                if in_zone and item["sum_corner_deg"] >= 70.0:
                    out.append(idx)
        return out

    small_cands = _cap_candidates(True)
    large_cands = _cap_candidates(False)
    if not small_cands or not large_cands:
        # 兜底：从全局最小转角 >=35° 且长度 <= max_cap_len 的边中各挑最靠小端/大端者
        corner_cands = [
            i for i, it in enumerate(edges_info)
            if it["length"] <= max_cap_len and it["min_corner_deg"] >= 35.0
        ]
        if len(corner_cands) < 2:
            raise ValueError("未能从 xOy 纵剖环识别出两端壁厚短边，请检查模型是否中空封闭")
        idx_small = min(corner_cands, key=lambda i: edges_info[i]["mid_x"])
        idx_large = max(corner_cands, key=lambda i: edges_info[i]["mid_x"])
    else:
        idx_small = min(small_cands, key=lambda i: (0 if edges_info[i]["is_end_plane"] else 1, edges_info[i]["mid_x"]))
        idx_large = max(large_cands, key=lambda i: (1 if edges_info[i]["is_end_plane"] else 0, edges_info[i]["mid_x"]))

    if idx_small == idx_large:
        raise ValueError("xOy 纵剖环两端断点重合，无法切分内外壁")

    # 成组剔除紧邻端盖的倒角/圆角/分段端盖短边簇，防止端口倒角混入外壁型线造成末端切向拐弯
    primary_cap_len = max(edges_info[idx_small]["length"], edges_info[idx_large]["length"], 1.0)
    chamfer_max_len = min(5.0, max(3.5, 2.2 * primary_cap_len))
    end_zone_x = min(15.0, 0.05 * span)

    def _is_end_cap_cluster_edge(idx: int, near_small: bool) -> bool:
        it = edges_info[idx]
        if it["length"] > chamfer_max_len:
            return False
        in_end = (
            (it["mid_x"] - x_min) <= end_zone_x
            if near_small
            else (x_max - it["mid_x"]) <= end_zone_x
        )
        if not in_end:
            return False
        return bool(it["is_end_plane"] or it["min_corner_deg"] >= 20.0)

    removed_set = {idx_small, idx_large}
    for seed_idx, near_small in ((idx_small, True), (idx_large, False)):
        for direction in (-1, 1):
            cur = (seed_idx + direction) % n
            steps = 0
            while steps < 4 and cur not in removed_set and _is_end_cap_cluster_edge(cur, near_small):
                removed_set.add(cur)
                cur = (cur + direction) % n
                steps += 1

    a, b = sorted((idx_small, idx_large))

    def _collect_chain(indices: list[int]) -> np.ndarray:
        chunks = []
        for k in indices:
            if k in removed_set:
                continue
            pts = edges_info[k]["pts"]
            if not chunks:
                chunks.append(pts)
            else:
                if np.linalg.norm(pts[0] - chunks[-1][-1]) < 1e-3:
                    chunks.append(pts[1:])
                else:
                    chunks.append(pts)
        merged = np.vstack(chunks) if chunks else np.zeros((0, 3), dtype=float)
        if len(merged) >= 2:
            keep = np.r_[True, np.linalg.norm(np.diff(merged, axis=0), axis=1) > 1e-6]
            merged = merged[keep]
        return merged

    chain1_idx = list(range(a + 1, b))
    chain2_idx = list(range(b + 1, n)) + list(range(0, a))
    if not chain1_idx or not chain2_idx:
        raise ValueError("xOy 纵剖环拆分后存在空壁链")

    chain1 = _collect_chain(chain1_idx)
    chain2 = _collect_chain(chain2_idx)
    return chain1, chain2


def _orient_large_to_small(pts: np.ndarray) -> np.ndarray:
    """规范坐标系下小径端在 x≈0、大径端在 +X：统一把点列排成「大径端 → 小径端」。"""
    arr = np.asarray(pts, dtype=float)
    if len(arr) >= 2 and float(arr[0, 0]) < float(arr[-1, 0]):
        arr = arr[::-1].copy()
    # 强制置 z=0（消除 B-rep 求交浮点 1e-15 噪声）
    arr[:, 2] = 0.0
    if len(arr) >= 2:
        keep = np.r_[True, np.linalg.norm(np.diff(arr, axis=0), axis=1) > 1e-6]
        arr = arr[keep]
    return arr


def _pick_outer_chain(chain1: np.ndarray, chain2: np.ndarray, *, pick_upper: bool) -> np.ndarray:
    """在同一纵剖侧的两条长链（外壁/内壁）中，根据共同 X 区间比较 Y 选出外表面型线。"""
    c1 = chain1[np.argsort(chain1[:, 0])]
    c2 = chain2[np.argsort(chain2[:, 0])]
    lo = max(float(c1[0, 0]), float(c2[0, 0]))
    hi = min(float(c1[-1, 0]), float(c2[-1, 0]))
    if hi > lo + 1e-3:
        xs = np.linspace(lo, hi, 31)
        y1 = np.interp(xs, c1[:, 0], c1[:, 1])
        y2 = np.interp(xs, c2[:, 0], c2[:, 1])
        mean1 = float(np.mean(y1))
        mean2 = float(np.mean(y2))
    else:
        mean1 = float(np.mean(c1[:, 1]))
        mean2 = float(np.mean(c2[:, 1]))

    if pick_upper:
        chosen = chain1 if mean1 >= mean2 else chain2
    else:
        chosen = chain1 if mean1 <= mean2 else chain2
    return _orient_large_to_small(chosen)


def _resample_polyline(pts: np.ndarray, step_mm: float = 1.0) -> np.ndarray:
    arr = np.asarray(pts, dtype=float)
    if len(arr) < 2:
        return arr.copy()
    arc = _arc(arr)
    total = float(arc[-1])
    if total <= 1e-6:
        return arr.copy()
    targets = np.r_[np.arange(0.0, total, max(float(step_mm), 0.25)), total]
    if len(targets) >= 2 and abs(targets[-1] - targets[-2]) < 1e-4:
        targets = targets[:-1]
    return np.column_stack([
        np.interp(targets, arc, arr[:, 0]),
        np.interp(targets, arc, arr[:, 1]),
        np.zeros_like(targets),
    ])


def _wire_is_strictly_closed(wire, tol: float) -> tuple[bool, float]:
    """校验 wire 是否严格闭合：除 Closed() 标志外，还校验边数 >= 4 与相邻/首尾最大缺口。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopAbs import TopAbs_REVERSED

    wexp = BRepTools_WireExplorer(wire)
    endpoints: list[tuple[np.ndarray, np.ndarray]] = []
    while wexp.More():
        edge = wexp.Current()
        curve = BRepAdaptor_Curve(edge)
        p0 = np.array(curve.Value(curve.FirstParameter()).Coord(), dtype=float)
        p1 = np.array(curve.Value(curve.LastParameter()).Coord(), dtype=float)
        if edge.Orientation() == TopAbs_REVERSED:
            p0, p1 = p1, p0
        endpoints.append((p0, p1))
        wexp.Next()

    if len(endpoints) < 4:
        return False, float("inf")

    max_gap = float(np.linalg.norm(endpoints[-1][1] - endpoints[0][0]))
    for i in range(len(endpoints) - 1):
        gap = float(np.linalg.norm(endpoints[i][1] - endpoints[i + 1][0]))
        if gap > max_gap:
            max_gap = gap
    return bool(wire.Closed() and max_gap <= float(tol)), max_gap


def _bridge_outer_wall_segments(
    segments: list[np.ndarray],
    *,
    max_gap_mm: float = 30.0,
) -> tuple[Optional[np.ndarray], list[dict]]:
    """把被销孔打断的同侧外壁型线段按 X 排序并用 C1 三次 Hermite 样条跨孔光滑补齐。"""
    if not segments:
        return None, []
    # 按 X 升序整理（单段内也确保 X 升序）
    ordered = []
    for seg in segments:
        arr = np.asarray(seg, dtype=float)
        if len(arr) < 2:
            continue
        arr = arr.copy()
        arr[:, 2] = 0.0
        if float(arr[0, 0]) > float(arr[-1, 0]):
            arr = arr[::-1].copy()
        x_span = float(arr[-1, 0] - arr[0, 0])
        if x_span < 0.8:
            continue
        ordered.append(arr)
    if not ordered:
        return None, []
    ordered.sort(key=lambda a: (float(a[0, 0]), float(a[-1, 0])))

    # 合并重叠/紧贴段（并仅保留最外包段）
    merged_pts: list[np.ndarray] = [ordered[0]]
    bridged_gaps: list[dict] = []
    for nxt in ordered[1:]:
        cur = merged_pts[-1]
        x0 = float(cur[-1, 0])
        x1 = float(nxt[0, 0])
        gap = x1 - x0
        if gap < -1e-3:
            # 重叠段：只取更靠后的那部分避免 X 往返
            mask = nxt[:, 0] > x0 + 1e-3
            if np.any(mask):
                merged_pts.append(nxt[mask])
            continue
        if gap <= 0.25:
            merged_pts.append(nxt)
            continue
        if gap > float(max_gap_mm) + 1e-6:
            return None, []
        # 跨孔 C1 三次 Hermite 补齐
        p0 = cur[-1]
        p1 = nxt[0]
        # 用端点附近约 4~8 个点估算平滑斜率 dy/dx
        def _end_slope(arr: np.ndarray, at_end: bool) -> float:
            sub = arr[-min(len(arr), 8):] if at_end else arr[:min(len(arr), 8)]
            dx = float(sub[-1, 0] - sub[0, 0])
            if abs(dx) < 1e-5:
                return 0.0
            return float((sub[-1, 1] - sub[0, 1]) / dx)

        m0 = _end_slope(cur, at_end=True)
        m1 = _end_slope(nxt, at_end=False)
        n_fill = max(4, int(np.ceil(gap / 1.0)) + 1)
        ts = np.linspace(0.0, 1.0, n_fill)[1:-1]
        h00 = 2.0 * ts**3 - 3.0 * ts**2 + 1.0
        h10 = ts**3 - 2.0 * ts**2 + ts
        h01 = -2.0 * ts**3 + 3.0 * ts**2
        h11 = ts**3 - ts**2
        xs_fill = x0 + ts * gap
        ys_fill = h00 * float(p0[1]) + h10 * gap * m0 + h01 * float(p1[1]) + h11 * gap * m1
        fill_arr = np.column_stack([xs_fill, ys_fill, np.zeros_like(xs_fill)])
        merged_pts.append(fill_arr)
        merged_pts.append(nxt)
        bridged_gaps.append({
            "x_from_mm": round(x0, 3),
            "x_to_mm": round(x1, 3),
            "gap_mm": round(gap, 3),
        })

    out = np.vstack(merged_pts)
    keep = np.r_[True, np.linalg.norm(np.diff(out, axis=0), axis=1) > 1e-6]
    out = out[keep]
    return _orient_large_to_small(out), bridged_gaps


def _extract_hole_bridged_pair(
    edges,
    op,
    *,
    x_min: float,
    x_max: float,
    y_mid: float,
    deflection: float,
    z_offset: float,
    fuzzy: float,
    max_gap_mm: float = 30.0,
) -> Optional[dict]:
    """当管身 z=0 对称线上存在销孔导致纵剖开环时，按上/下外壁分簇并跨孔 C1 补齐型线。"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    span = max(x_max - x_min, 1e-6)
    upper_segs: list[np.ndarray] = []
    lower_segs: list[np.ndarray] = []
    # 只提取非端盖、沿 X 方向延伸的边，按 X-bin 保留最外侧（上侧取 max Y，下侧取 min Y）
    raw_upper_pts: list[np.ndarray] = []
    raw_lower_pts: list[np.ndarray] = []
    for ei in range(1, int(edges.Length()) + 1):
        edge = TopoDS.Edge_s(edges.Value(ei))
        if op is not None:
            anc = TopoDS_Shape()
            if op.HasAncestorFaceOn1(edge, anc):
                try:
                    surf = BRepAdaptor_Surface(TopoDS.Face_s(anc))
                    if surf.GetType() == GeomAbs_Plane:
                        fn = np.array(surf.Plane().Axis().Direction().Coord(), dtype=float)
                        if abs(float(fn[0])) > 0.45:
                            continue
                except Exception:  # noqa: BLE001
                    pass
        pts = _edge_points(edge, deflection=deflection)
        if len(pts) < 2:
            continue
        dx = float(pts[:, 0].max() - pts[:, 0].min())
        dy = float(pts[:, 1].max() - pts[:, 1].min())
        # 剔除垂直于 X 轴的端壁/孔壁短边
        if dx < 0.8 or (dx < 4.0 and dy > 1.5 * dx):
            continue
        mean_y = float(np.mean(pts[:, 1]))
        if mean_y >= y_mid:
            raw_upper_pts.append(pts)
        else:
            raw_lower_pts.append(pts)

    def _densify_seg(seg: np.ndarray, step: float = 2.0) -> np.ndarray:
        """对 Geom_Line 等仅含首尾 2 点的直线边按 <= 2 mm 线性加密，防止 X 分箱缺参考点。"""
        if len(seg) < 2:
            return seg
        arc = _arc(seg)
        total = float(arc[-1])
        if total <= step:
            return seg
        grid = np.r_[np.arange(0.0, total, step), total]
        if len(grid) <= len(seg):
            return seg
        return np.column_stack([
            np.interp(grid, arc, seg[:, 0]),
            np.interp(grid, arc, seg[:, 1]),
            np.zeros_like(grid),
        ])

    def _keep_outer_segments(segs: list[np.ndarray], *, upper: bool) -> list[np.ndarray]:
        if not segs:
            return []
        dense_segs = [_densify_seg(s, step=2.0) for s in segs]
        all_p = np.vstack(dense_segs)
        # 在共同 X 网格上计算外包线，仅保留贴近外包线的边（剔除内壁线）
        xs_all = all_p[:, 0]
        bins = np.linspace(float(xs_all.min()), float(xs_all.max()), max(20, int(span / 4.0)))
        if len(bins) < 3:
            return segs
        outer_ref = {}
        for p in all_p:
            bi = int(np.clip(np.searchsorted(bins, p[0]) - 1, 0, len(bins) - 2))
            val = float(p[1])
            if bi not in outer_ref:
                outer_ref[bi] = val
            else:
                outer_ref[bi] = max(outer_ref[bi], val) if upper else min(outer_ref[bi], val)
        kept = []
        for seg, dseg in zip(segs, dense_segs):
            # 抽样 5 点（来自加密点列）检查是否位于外包线 0.25 mm 内
            sample_idx = np.unique(np.linspace(0, len(dseg) - 1, min(5, len(dseg))).astype(int))
            hits = 0
            for si in sample_idx:
                p = dseg[si]
                bi = int(np.clip(np.searchsorted(bins, p[0]) - 1, 0, len(bins) - 2))
                ref_y = outer_ref.get(bi, float(p[1]))
                if abs(float(p[1]) - ref_y) <= 0.25:
                    hits += 1
            if hits >= max(1, (len(sample_idx) + 1) // 2):
                kept.append(seg)
        return kept

    upper_segs = _keep_outer_segments(raw_upper_pts, upper=True)
    lower_segs = _keep_outer_segments(raw_lower_pts, upper=False)
    if not upper_segs or not lower_segs:
        return None

    upper_pts, up_gaps = _bridge_outer_wall_segments(upper_segs, max_gap_mm=max_gap_mm)
    lower_pts, lo_gaps = _bridge_outer_wall_segments(lower_segs, max_gap_mm=max_gap_mm)
    if upper_pts is None or lower_pts is None:
        return None
    if (not up_gaps) and (not lo_gaps):
        # 没有销孔断口却未能闭合双环，不冒充成功
        return None
    min_x_span = 0.65 * span
    if (float(upper_pts[:, 0].max() - upper_pts[:, 0].min()) < min_x_span
            or float(lower_pts[:, 0].max() - lower_pts[:, 0].min()) < min_x_span):
        return None
    upper_len = float(_arc(upper_pts)[-1]) if len(upper_pts) >= 2 else 0.0
    lower_len = float(_arc(lower_pts)[-1]) if len(lower_pts) >= 2 else 0.0
    if upper_len < 5.0 or lower_len < 5.0:
        return None
    return {
        "upper_pts": upper_pts,
        "lower_pts": lower_pts,
        "upper_len": upper_len,
        "lower_len": lower_len,
        "section_z_offset_mm": float(z_offset),
        "section_fuzzy_mm": float(fuzzy),
        "section_retry_used": True,
        "profile_hole_bridged_gaps": {
            "upper": up_gaps,
            "lower": lo_gaps,
        },
    }


def _extract_xoy_pair_at_z(
    shape,
    z_offset: float,
    *,
    x_min: float,
    x_max: float,
    deflection: float,
    fuzzy: float = 0.0,
    connect_tol: float = 1e-4,
) -> tuple[Optional[dict], dict]:
    """在指定 z_offset 的平行 xOy 平面求交，尝试提取上下 2 个覆盖全长的闭合纵剖环。"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_HSequenceOfShape

    plane = gp_Pln(gp_Pnt(0.0, 0.0, float(z_offset)), gp_Dir(0.0, 0.0, 1.0))
    op = BRepAlgoAPI_Section(shape, plane, False)
    if fuzzy > 0.0:
        op.SetFuzzyValue(float(fuzzy))
    op.Build()
    if not op.IsDone():
        return None, {
            "done": False,
            "edge_count": 0,
            "wire_count": 0,
            "closed_count": 0,
            "z_offset": float(z_offset),
            "fuzzy": float(fuzzy),
            "connect_tol": float(connect_tol),
        }

    edges = TopTools_HSequenceOfShape()
    exp = TopExp_Explorer(op.Shape(), TopAbs_EDGE)
    while exp.More():
        edges.Append(exp.Current())
        exp.Next()
    edge_count = int(edges.Length())
    if edge_count == 0:
        return None, {
            "done": True,
            "edge_count": 0,
            "wire_count": 0,
            "closed_count": 0,
            "z_offset": float(z_offset),
            "fuzzy": float(fuzzy),
            "connect_tol": float(connect_tol),
        }

    wires = TopTools_HSequenceOfShape()
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, float(connect_tol), False, wires)
    wire_count = int(wires.Length())
    close_tol = max(0.05, 5.0 * float(connect_tol))
    min_x_span = 0.65 * max(x_max - x_min, 1e-6)

    closed_count = 0
    wire_infos = []
    for wi in range(1, wire_count + 1):
        w = TopoDS.Wire_s(wires.Value(wi))
        is_closed, _gap = _wire_is_strictly_closed(w, close_tol)
        if not is_closed:
            continue
        closed_count += 1
        try:
            c1, c2 = _split_closed_wire_into_walls(w, op, x_min, x_max, deflection=deflection)
        except Exception:  # noqa: BLE001
            continue
        all_pts = np.vstack([c1, c2])
        x_span = float(all_pts[:, 0].max() - all_pts[:, 0].min())
        if x_span < min_x_span:
            continue
        wire_infos.append({
            "wire": w,
            "c1": c1,
            "c2": c2,
            "mean_y": float(np.mean(all_pts[:, 1])),
            "x_span": x_span,
        })

    diag = {
        "done": True,
        "edge_count": edge_count,
        "wire_count": wire_count,
        "closed_count": closed_count,
        "z_offset": float(z_offset),
        "fuzzy": float(fuzzy),
        "connect_tol": float(connect_tol),
    }
    if len(wire_infos) < 2:
        # 若因管身销孔/腰型孔导致 z=0 纵剖环被断开，尝试跨孔 C1 样条拟合补齐外壁型线
        y_mid_est = 0.0
        try:
            from OCP.BRepAdaptor import BRepAdaptor_Curve
            all_y = []
            for ei in range(1, int(edges.Length()) + 1):
                c = BRepAdaptor_Curve(TopoDS.Edge_s(edges.Value(ei)))
                all_y.append(float(c.Value(0.5 * (c.FirstParameter() + c.LastParameter())).Y()))
            if all_y:
                y_mid_est = 0.5 * (min(all_y) + max(all_y))
        except Exception:  # noqa: BLE001
            y_mid_est = 0.0
        hole_pair = _extract_hole_bridged_pair(
            edges,
            op,
            x_min=x_min,
            x_max=x_max,
            y_mid=y_mid_est,
            deflection=deflection,
            z_offset=z_offset,
            fuzzy=fuzzy,
            max_gap_mm=30.0,
        )
        if hole_pair is not None:
            return hole_pair, diag
        return None, diag

    # 若存在微弱杂环，保留 X 跨度最大的 2 个主纵剖环
    wire_infos.sort(key=lambda it: it["x_span"], reverse=True)
    main_two = wire_infos[:2]
    main_two.sort(key=lambda it: it["mean_y"])
    lower_wire, upper_wire = main_two[0], main_two[1]
    if upper_wire["mean_y"] - lower_wire["mean_y"] <= 1e-3:
        return None, diag

    upper_pts = _pick_outer_chain(upper_wire["c1"], upper_wire["c2"], pick_upper=True)
    lower_pts = _pick_outer_chain(lower_wire["c1"], lower_wire["c2"], pick_upper=False)
    upper_len = float(_arc(upper_pts)[-1]) if len(upper_pts) >= 2 else 0.0
    lower_len = float(_arc(lower_pts)[-1]) if len(lower_pts) >= 2 else 0.0
    if upper_len < 5.0 or lower_len < 5.0:
        return None, diag

    return {
        "upper_pts": upper_pts,
        "lower_pts": lower_pts,
        "upper_len": upper_len,
        "lower_len": lower_len,
        "section_z_offset_mm": float(z_offset),
        "section_fuzzy_mm": float(fuzzy),
        "section_retry_used": bool(abs(z_offset) > 1e-9 or fuzzy > 0.0 or connect_tol > 1e-4),
    }, diag


def extract_xoy_profile_lines(
    shape,
    *,
    deflection: float = 0.005,
    profile_reference: str = "shorter",
) -> dict:
    """在规范坐标系下用 xOy 平面切分管件，提取外表面上/下型线并按基准选择（默认较短）。

    若 z=0 处擦过对称面拼缝导致交线漏边/开环，自动分层执行 fuzzy、微偏移（±0.01~±0.2 mm）
    与实体 Z 中心附近（±1.0 mm 内）探测；全部失败时抛出明确原因诊断与算法 C 建议，不静默回退。
    """
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    bvals = bbox.Get()
    x_min, x_max = float(bvals[0]), float(bvals[3])
    z_min, z_max = float(bvals[2]), float(bvals[5])
    z_mid = 0.5 * (z_min + z_max)

    max_edges = 0
    max_wires = 0
    max_closed = 0
    found: Optional[dict] = None
    tried: set[tuple[float, float, float]] = set()

    def _try(z_off: float, fuzzy: float, tol: float) -> bool:
        nonlocal max_edges, max_wires, max_closed, found
        key = (round(float(z_off), 6), round(float(fuzzy), 7), round(float(tol), 7))
        if key in tried:
            return False
        tried.add(key)
        pair, diag = _extract_xoy_pair_at_z(
            shape,
            z_off,
            x_min=x_min,
            x_max=x_max,
            deflection=deflection,
            fuzzy=fuzzy,
            connect_tol=tol,
        )
        max_edges = max(max_edges, int(diag["edge_count"]))
        max_wires = max(max_wires, int(diag["wire_count"]))
        max_closed = max(max_closed, int(diag["closed_count"]))
        if pair is not None:
            found = pair
            return True
        return False

    # 第 1 层：零偏移精确面
    for fuzzy, tol in ((0.0, 1e-4), (1e-4, 1e-4), (1e-4, 1e-3)):
        if _try(0.0, fuzzy, tol):
            break

    # 第 2 层：对称面拼缝微偏移（±0.01 ~ ±0.2 mm）
    if found is None:
        for z_off in (0.01, -0.01, 0.02, -0.02, 0.05, -0.05, 0.1, -0.1, 0.2, -0.2):
            if not (z_min + 0.2 < z_off < z_max - 0.2):
                continue
            if _try(z_off, 0.0, 1e-4):
                break
            if max_edges > 0 and _try(z_off, 1e-4, 1e-3):
                break

    # 第 3 层：实体 Z 中心附近探测（限 ±1.0 mm 内）
    if found is None:
        z_limit = max(1.0, abs(z_mid) + 1.0)
        z_candidates: list[float] = []
        if abs(z_mid) > 0.005:
            z_candidates.append(z_mid)
        z_candidates.extend([z_mid + 0.05, z_mid - 0.05, 0.5, -0.5, 1.0, -1.0])
        for z_off in z_candidates:
            if abs(z_off) > z_limit + 1e-9:
                continue
            if not (z_min + 0.5 < z_off < z_max - 0.5):
                continue
            if _try(z_off, 0.0, 1e-4):
                break
            if max_edges > 0 and _try(z_off, 1e-4, 1e-3):
                break

    if found is None:
        if max_edges == 0:
            raise ValueError(
                "xOy 平面与管件不相交，请确认模型处于规范坐标系或建议改用算法 C（中心线法向）测量"
            )
        if max_wires == 1 or max_closed == 1:
            raise ValueError(
                f"算法 A 纵剖求交失败：在 z=0、避缝微偏移及 Z 中心附近（±1.0 mm）内仅获得 "
                f"{max_wires} 个纵剖环（闭合 {max_closed} 个），期望上/下 2 个独立闭合纵剖环"
                f"（可能原因：端面封闭/非通孔结构、单侧壁缺失或严重非对称空间弯），"
                f"建议改用算法 C（中心线法向）测量"
            )
        raise ValueError(
            f"算法 A 纵剖求交失败：在 z=0、避缝微偏移及 Z 中心附近（±1.0 mm）内未能获得 "
            f"2 个覆盖全长的闭合纵剖环（最多检测到 {max_wires} 个环、{max_closed} 个闭合，"
            f"实体 Z 范围 [{z_min:.2f}, {z_max:.2f}] mm），请检查模型是否中空封闭或建议改用算法 C（中心线法向）测量"
        )

    upper_pts = found["upper_pts"]
    lower_pts = found["lower_pts"]
    upper_len = found["upper_len"]
    lower_len = found["lower_len"]

    ref_mode = normalize_profile_reference(profile_reference)
    shorter_side = "upper" if upper_len <= lower_len else "lower"
    reference_side = shorter_side if ref_mode == "shorter" else ref_mode
    shorter_len = min(upper_len, lower_len)
    longer_len = max(upper_len, lower_len)
    reference_len = upper_len if reference_side == "upper" else lower_len

    return {
        "upper": {
            "points": upper_pts,
            "preview_points": _resample_polyline(upper_pts, step_mm=2.0).tolist(),
            "length_mm": upper_len,
        },
        "lower": {
            "points": lower_pts,
            "preview_points": _resample_polyline(lower_pts, step_mm=2.0).tolist(),
            "length_mm": lower_len,
        },
        "reference_mode": ref_mode,
        "shorter_side": shorter_side,
        "reference_side": reference_side,
        "reference_length_mm": reference_len,
        "shorter_length_mm": shorter_len,
        "longer_length_mm": longer_len,
        "section_z_offset_mm": float(found["section_z_offset_mm"]),
        "section_fuzzy_mm": float(found["section_fuzzy_mm"]),
        "section_retry_used": bool(found["section_retry_used"]),
        "profile_hole_bridged_gaps": found.get("profile_hole_bridged_gaps"),
    }


def _build_profile_spline(pts: np.ndarray) -> tuple[CubicSpline, np.ndarray]:
    arr = np.asarray(pts, dtype=float)
    arc_raw = _arc(arr)
    total = float(arc_raw[-1])
    if total < 2.0 or len(arr) < 2:
        raise ValueError("基准型线点列不足，无法构建光滑切向")
    step = 0.5
    grid = np.r_[np.arange(0.0, total, step), total]
    if len(grid) >= 2 and abs(grid[-1] - grid[-2]) < 1e-4:
        grid = grid[:-1]
    if len(grid) < 4:
        raise ValueError("基准型线重采样点列不足，无法构建光滑切向")
    res = np.column_stack([
        np.interp(grid, arc_raw, arr[:, 0]),
        np.interp(grid, arc_raw, arr[:, 1]),
        np.zeros_like(grid),
    ])
    w = min(21, len(res) if len(res) % 2 else len(res) - 1)
    if w >= 7:
        smoothed = res.copy()
        smoothed[1:-1] = savgol_filter(res, w, 3, axis=0)[1:-1]
    else:
        smoothed = res
    return CubicSpline(grid, smoothed), grid


def analyze_profile_tube(
    file_path: str,
    *,
    sparse_step_mm: float = 25.0,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    end_treatment: Optional[dict] = None,
    skip_start_end_treatment: bool = False,
    use_gpu: Optional[bool] = None,
    profile_reference: str = "shorter",
    compute_backend: Optional[str] = None,
    preloaded_shape=None,
    on_gpu_dispatch: Optional[Callable[[], None]] = None,
) -> dict:
    """独立算法 A 主入口：沿 xOy 交线中选定基准型线（默认较短，可选上/下）的法向截面测得完整管件数据。"""
    started = time.monotonic()
    timings: dict[str, float] = {}
    clock = {"t": started}

    def mark(name: str) -> None:
        now = time.monotonic()
        timings[name] = round(now - clock["t"], 3)
        clock["t"] = now

    ref_mode = normalize_profile_reference(profile_reference)
    _progress(progress_callback, 3, "算法 A：提取 xOy 交线上/下型线...")
    shape = preloaded_shape if preloaded_shape is not None else read_shape(file_path)
    plines = extract_xoy_profile_lines(shape, profile_reference=ref_mode)
    ref_side = plines["reference_side"]
    ref_pts = np.asarray(plines[ref_side]["points"], dtype=float)
    L_ref = float(plines["reference_length_mm"])
    spline, _ = _build_profile_spline(ref_pts)
    mark("profile_lines")

    step_mm = float(station_step_mm())
    grid_step = float(station_grid_mm())
    stations = np.arange(0.1, L_ref - 0.1, step_mm, dtype=float)
    if len(stations) == 0 or L_ref - 0.1 - float(stations[-1]) > 1e-4:
        stations = np.r_[stations, L_ref - 0.1]

    planes = []
    ref_points = []
    ref_normals = []
    for s_val in stations:
        pos = np.asarray(spline(float(s_val)), dtype=float)
        tang = np.asarray(spline(float(s_val), 1), dtype=float)
        tang[2] = 0.0
        t_norm = float(np.linalg.norm(tang))
        if t_norm < 1e-12:
            tang = np.array([-1.0, 0.0, 0.0], dtype=float)
        else:
            tang = tang / t_norm
        planes.append((pos, tang))
        ref_points.append(pos)
        ref_normals.append(tang)

    _progress(progress_callback, 12, f"算法 A：沿{'上' if ref_side == 'upper' else '下'}型线法向精测（{len(stations)} 站）...")
    logger.info("[算法A] 模式=%s 基准=%s型线 (上=%.2f mm, 下=%.2f mm, 基准=%.2f mm)，站位 %d 个，并行进程 %d",
                ref_mode, ref_side, plines["upper"]["length_mm"], plines["lower"]["length_mm"],
                L_ref, len(stations), measurement_workers())

    secs, gpu_fallback_reason, recovered, used_gpu = measure_custom_planes(
        file_path, shape, planes, stations=stations.tolist(), use_gpu=use_gpu,
        compute_backend=compute_backend,
        progress_callback=progress_callback, progress_lo=12.0, progress_hi=90.0,
        label="算法A截面测量",
        on_gpu_dispatch=on_gpu_dispatch,
    )
    from . import backend_state
    resolved_backend, _backend_source = backend_state.resolve_compute_backend(
        compute_backend, use_gpu)
    if used_gpu:
        backend_label = ("local_gpu_profile_c"
                         if resolved_backend == "local_gpu"
                         else "custom_plane_batch_profile_c")
    else:
        backend_label = "local_ocp_profile_c"
    mark("fine")

    sections: list[dict] = []
    rejected: list[dict] = []
    for idx, (s_val, p_ref, t_ref, sec) in enumerate(zip(stations, ref_points, ref_normals, secs)):
        if not sec.get("valid"):
            rejected.append({
                "requested_length_mm": float(s_val),
                "reason": sec.get("reason"),
                "position": p_ref.tolist(),
                "normal": t_ref.tolist(),
            })
            continue
        normalized = _as_local_section(sec)
        entry = section_record(normalized, np.asarray(normalized["center"], dtype=float))
        entry["cumulative_length"] = float(s_val)
        entry["profile_point"] = p_ref.tolist()
        entry["profile_tangent"] = t_ref.tolist()
        entry["centroid_residual_mm"] = 0.0
        entry["normal_deviation_deg"] = 0.0
        entry["station_source"] = "profile_normal"
        # 保证截面法向严格与基准型线切向 T_ref（大径端 -> 小径端）一致
        n_cur = np.asarray(entry["normal"], dtype=float)
        if float(np.dot(n_cur, t_ref)) < 0.0:
            entry["normal"] = (-n_cur).tolist()
            entry["basis_v"] = (-np.asarray(entry["basis_v"], dtype=float)).tolist()
            entry["outer_2d"] = [[px, -py] for px, py in entry["outer_2d"]]
            entry["inner_2d"] = [[px, -py] for px, py in entry["inner_2d"]]
            entry["outline_3d"] = [
                (np.asarray(entry["position"]) + px * np.asarray(entry["basis_u"])
                 + py * np.asarray(entry["basis_v"])).tolist()
                for px, py in entry["outer_2d"]
            ]
            entry["inner_outline_3d"] = [
                (np.asarray(entry["position"]) + px * np.asarray(entry["basis_u"])
                 + py * np.asarray(entry["basis_v"])).tolist()
                for px, py in entry["inner_2d"]
            ]
        sections.append(entry)

    if len(sections) < 6:
        raise ValueError(f"算法 A 有效法向截面不足（仅 {len(sections)} 站），无法完成测量")

    _progress(progress_callback, 92, "算法 A：整理纯实测站位...")
    for s in sections:
        s["normal_deviation_deg"] = 0.0
        s["centroid_residual_mm"] = 0.0
        s.setdefault("station_source", "profile_normal")
        s["measurement_status"] = (
            "needs_review" if s["wall_thickness_min"] < 0.1 * s["wall_thickness"] else "measured"
        )
    first_measured_s = float(sections[0]["cumulative_length"])
    last_measured_s = float(sections[-1]["cumulative_length"])
    # 按单调基准型线弧长 s 判定端部越界 vs 管身内部缺测（修复斜切端口拿外壁点 x 比形心 x 误报）
    excluded_rejections = [
        r for r in rejected
        if not (first_measured_s - 1e-6 <= float(r["requested_length_mm"]) <= last_measured_s + 1e-6)
    ]
    rejected = [
        r for r in rejected
        if first_measured_s - 1e-6 <= float(r["requested_length_mm"]) <= last_measured_s + 1e-6
    ]
    for index, section in enumerate(sections):
        section["cumulative_length"] = float(section["cumulative_length"] - first_measured_s)
        section["index"] = index
    for r in rejected:
        r["requested_length_mm"] = float(r["requested_length_mm"] - first_measured_s)

    # 管身内部若有偶发失败站，先沿基准型线微偏移重切真实截面；若仍为 <= 30 mm 销孔缺口则平滑补齐
    from .brep_sections import section_shape as _ocp_section_shape
    from .hole_bridge import HOLE_GAP_MAX_MM, bridge_small_hole_gaps
    still_internal_rejected = []
    recovered_internal = 0
    for r in rejected:
        p_ref = np.asarray(r["position"], dtype=float)
        t_ref = np.asarray(r["normal"], dtype=float)
        t_len = float(np.linalg.norm(t_ref))
        t_ref = (t_ref / t_len) if t_len > 1e-12 else np.array([-1.0, 0.0, 0.0])
        got = None
        for off in (0.05, -0.05, 0.15, -0.15):
            cand = _ocp_section_shape(shape, p_ref + off * t_ref, t_ref, details=True, deflection=_FINE_DEFLECTION)
            if cand.get("valid"):
                got = cand
                break
        if got is not None:
            entry = section_record(got, np.asarray(got["center"], dtype=float))
            entry["cumulative_length"] = float(r["requested_length_mm"])
            entry["profile_point"] = p_ref.tolist()
            entry["profile_tangent"] = t_ref.tolist()
            entry["centroid_residual_mm"] = 0.0
            entry["normal_deviation_deg"] = 0.0
            entry["station_source"] = "profile_normal_recovered"
            entry["recovered_station"] = True
            entry["measurement_status"] = (
                "needs_review" if entry["wall_thickness_min"] < 0.1 * entry["wall_thickness"] else "measured"
            )
            sections.append(entry)
            recovered_internal += 1
        else:
            still_internal_rejected.append(r)
    if recovered_internal:
        sections.sort(key=lambda s: float(s["cumulative_length"]))
    sections, hole_bridged_gaps = bridge_small_hole_gaps(
        sections, step_mm=step_mm, max_gap_mm=HOLE_GAP_MAX_MM
    )
    if hole_bridged_gaps:
        # 已被 ≤ 30 mm 销孔补齐覆盖的站位从内部缺测中移出（避免误置 requires_review）
        still_internal_rejected = [
            r for r in still_internal_rejected
            if not any(
                g["from_s_mm"] - 1e-6 <= float(r["requested_length_mm"]) <= g["to_s_mm"] + 1e-6
                for g in hole_bridged_gaps
            )
        ]
    rejected = still_internal_rejected
    for index, section in enumerate(sections):
        section["index"] = index
    end_info = {
        "method": "none", "ends": [], "extrapolated_station_count": 0,
        "extrapolated_end_lengths_mm": [0.0, 0.0],
    }
    mark("ends")

    grid_info = None
    if step_mm > 1.0 + 1e-9 or grid_step > 1.0 + 1e-9:
        dense_rows, grid_info = expand_rows(sections, grid_step=1.0)
        if grid_step > 1.0 + 1e-9:
            dense_rows, archived = decimate_rows(dense_rows, grid_step=grid_step)
            grid_info = dict(
                grid_info,
                archive_step_mm=float(archived.get("archive_step_mm", grid_step)),
                archive_rows=int(len(dense_rows)),
            )
        sections = dense_rows
    dense_sections = sections if grid_step > 1.0 + 1e-9 else None
    mark("grid")

    measured = [
        s for s in sections
        if s.get("measurement_status") != "extrapolated"
        and not s.get("straight_fill")
        and not s.get("hole_interpolated")
    ]

    centerline = np.array([s["position"] for s in sections], dtype=float)
    lengths = np.array([float(s["cumulative_length"]) for s in sections], dtype=float)
    contoured = [s for s in sections if s.get("outline_3d") and not s.get("straight_fill")]
    contoured_lengths = np.array([float(s["cumulative_length"]) for s in contoured], dtype=float)
    sparse = []
    if len(contoured):
        for i in sparse_indices_by_arc_length(contoured_lengths, step_mm=sparse_step_mm):
            s = contoured[i]
            sparse.append(
                {k: s[k] for k in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")}
                | {"outline": s["outline_3d"] + [s["outline_3d"][0]]}
            )

    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop)
    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    bbox_vals = list(bbox.Get())

    wt = np.array([float(s["wall_thickness"]) for s in sections if not s.get("straight_fill")], dtype=float)
    measured_wt = np.array([float(s["wall_thickness"]) for s in measured], dtype=float)
    review_count = sum(s.get("measurement_status") == "needs_review" for s in sections)

    side_cn = "上型线 (+Y 侧)" if ref_side == "upper" else "下型线 (-Y 侧)"
    upper_len = float(plines["upper"]["length_mm"])
    lower_len = float(plines["lower"]["length_mm"])
    if ref_mode == "shorter":
        ref_warning = (
            f"算法 A：xOy 交线中{side_cn}更短（上={upper_len:.2f} mm，下={lower_len:.2f} mm），"
            f"已按默认规则取较短侧（{side_cn}，{L_ref:.2f} mm）为基准按型线法向切面实测 {len(measured)} 站。"
        )
    else:
        ref_warning = (
            f"算法 A：已按手动指定取{side_cn}（{L_ref:.2f} mm；上={upper_len:.2f} mm，下={lower_len:.2f} mm）"
            f"为基准按型线法向切面实测 {len(measured)} 站。"
        )
    warnings = [ref_warning]
    z_off_used = float(plines.get("section_z_offset_mm", 0.0))
    if abs(z_off_used) > 1e-9:
        warnings.append(
            f"算法 A：对称面 z=0 处存在模型拼缝/求交奇异，已自动微偏移至 z={z_off_used:+.2f} mm "
            f"避缝提取上/下型线（几何偏差可忽略）。"
        )
    profile_hole_gaps = plines.get("profile_hole_bridged_gaps")
    if profile_hole_gaps:
        parts = []
        for side_key, side_label in (("upper", "上型线"), ("lower", "下型线")):
            gs = profile_hole_gaps.get(side_key) or []
            if gs:
                parts.append(
                    f"{side_label} " + "、".join(f"x={g['x_from_mm']:.1f}→{g['x_to_mm']:.1f} mm" for g in gs)
                )
        if parts:
            warnings.append(
                f"【销孔型线补齐】检测到 z=0 对称线上存在开孔缺口，已使用 C1 样条跨孔光滑补齐基准型线（{'；'.join(parts)}）。"
            )
    if hole_bridged_gaps:
        desc = "、".join(
            f"s={g['from_s_mm']:.1f}→{g['to_s_mm']:.1f} mm ({g['gap_mm']:.1f} mm)"
            for g in hole_bridged_gaps
        )
        warnings.append(
            f"【销孔/孔洞补齐】已对 ≤ {HOLE_GAP_MAX_MM:g} mm 的内部缺口平滑插值补齐：{desc}（已单独标记）。"
        )
    if gpu_fallback_reason:
        warnings.append(gpu_fallback_reason)
    if rejected:
        warnings.append(f"有效范围内 {len(rejected)} 个截面测量失败；保留缺测记录，不填造数值。")
    if review_count:
        warnings.append(f"{review_count} 个截面的最薄壁位置需人工复核，不能直接用于工艺计算。")

    timings["assemble"] = round(time.monotonic() - clock["t"], 3)
    timings["total_seconds"] = round(time.monotonic() - started, 3)

    profile_summary = {
        "reference_mode": ref_mode,
        "shorter_side": plines["shorter_side"],
        "reference_side": ref_side,
        "reference_length_mm": round(L_ref, 4),
        "upper_length_mm": round(upper_len, 4),
        "lower_length_mm": round(lower_len, 4),
        "shorter_length_mm": round(float(plines["shorter_length_mm"]), 4),
        "longer_length_mm": round(float(plines["longer_length_mm"]), 4),
        "section_z_offset_mm": round(z_off_used, 4),
    }

    axis_prefix = "shorter" if ref_mode == "shorter" else ref_side
    quality = {
        "engine": "profile_normal_brep_v1",
        "backend": backend_label,
        "center_definition": f"{axis_prefix}_xoy_profile_normal_section_outer_centroid",
        "station_axis_definition": f"{axis_prefix}_xoy_outer_profile_arc_length",
        "post_trim_quality_version": 3,
        "end_treatment": end_info,
        "profile_lines": profile_summary,
        "centroid_method": "CAD_intersection_contour_area_at_0.003mm_deflection",
        "thickness_definition": "section_plane_shortest_distance_outer_to_inner",
        "thickness_summary": "median_of_192_uniform_outer_arc_samples",
        "contour_deflection_mm": _FINE_DEFLECTION,
        "station_step_mm": step_mm,
        "measurement_station_step_mm": step_mm,
        "station_grid_step_mm": grid_step,
        "station_grid": grid_info,
        "stage_timings": timings,
        "measured_station_count": int(len(measured)),
        "wall_thickness_stats": {
            "median_mm": float(np.median(measured_wt)),
            "mean_mm": float(measured_wt.mean()),
            "min_mm": float(measured_wt.min()),
            "max_mm": float(measured_wt.max()),
            "count": int(len(measured_wt)),
        },
        "extrapolated_end_lengths_mm": [e["trim_length_mm"] for e in end_info["ends"]],
        "axial_span_mm": float(bbox_vals[3] - bbox_vals[0]),
        "coverage_ratio": float(min(1.0, len(measured) / max(1, len(stations)))),
        "rejected_sections": rejected,
        "excluded_end_rejections": excluded_rejections,
        "recovered_stations": recovered,
        "recovered_internal_count": int(recovered_internal),
        "hole_bridged_gaps": hole_bridged_gaps,
        "profile_hole_bridged_gaps": profile_hole_gaps,
        "gpu_fallback_reason": gpu_fallback_reason,
        "rejection_counts": dict(Counter(s["reason"] for s in rejected)),
        "max_centroid_residual_mm": 0.0,
        "max_normal_deviation_deg": 0.0,
        "p95_normal_deviation_deg": 0.0,
        "warnings": warnings,
        "requires_review": bool(review_count or rejected),
        "extrapolated_station_count": end_info["extrapolated_station_count"],
        "geometric_centerline_length_mm": float(_arc(centerline)[-1]),
        "review_station_count": review_count,
        "elapsed_seconds": time.monotonic() - started,
    }
    if backend_label == "local_gpu_profile_c":
        try:
            from .local_gpu_engine import probe_local_gpu
            gpu_info = probe_local_gpu()
            quality["local_gpu"] = {
                "gpu_name": gpu_info.get("gpu_name") or "",
                "vram_mb": gpu_info.get("vram_mb"),
                "compute_cap": gpu_info.get("compute_cap"),
                "driver_version": gpu_info.get("driver_version"),
                "recovered_stations": len(recovered),
            }
        except Exception:  # noqa: BLE001
            pass

    profile_payload = {
        "upper": {
            "length_mm": round(upper_len, 4),
            "points": plines["upper"]["preview_points"],
        },
        "lower": {
            "length_mm": round(lower_len, 4),
            "points": plines["lower"]["preview_points"],
        },
        "reference_mode": ref_mode,
        "shorter_side": plines["shorter_side"],
        "reference_side": ref_side,
        "reference_length_mm": round(L_ref, 4),
        "shorter_length_mm": round(float(plines["shorter_length_mm"]), 4),
        "longer_length_mm": round(float(plines["longer_length_mm"]), 4),
        "section_z_offset_mm": round(z_off_used, 4),
    }

    _progress(progress_callback, 100, f"算法 A（{side_cn}法向截面）测量完成")
    payload = {
        "algorithm": "A",
        "source_format": "stp",
        "analysis_quality": quality,
        "profile_lines": profile_payload,
        "sections_full": sections,
        "sections": sparse,
        "center_line_points": centerline.tolist(),
        "center_line_length": float(lengths[-1]),
        "centerline_endpoint_length": float(np.linalg.norm(centerline[-1] - centerline[0])),
        "actual_z_length": float(np.linalg.norm(centerline[-1] - centerline[0])),
        "bounding_box": bbox_vals,
        "volume": abs(float(prop.Mass())),
        "wall_thickness_stats": {
            "median_mm": float(np.median(wt)),
            "mean_mm": float(wt.mean()),
            "min_mm": float(wt.min()),
            "max_mm": float(wt.max()),
            "count": int(len(wt)),
        },
    }
    if dense_sections is not None:
        payload["sections_dense"] = dense_sections
    return payload
