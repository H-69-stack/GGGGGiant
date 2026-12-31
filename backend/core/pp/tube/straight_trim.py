"""端直管段智能识别、大径端分离切分、独立实测与合并模块。

工作流程（位于导入坐标系预处理之后、主体正式测量之前）：
1. 基于预处理后的规范化 STEP 实体（小径端在 x≈0、大径端在 x≈L、弯管位于 xOy），
   识别大小径两端的平面端面及其向管内的真实轴向（可能倾斜于 X 轴，如 24TK_2052-2）。
2. 分别从两端沿端面内法向向管内做等距粗扫描，依据周长、外轮廓面积及截面形心
   相对端轴线的横向漂移量判定是否属于等截面直管段，并通过二分法精确锁定边界。
3. 小径端直管段：仅记录长度并输出提示，不切除；
   大径端直管段：用布尔切割将其从主体分离，沿直管段自身轴线单独做 1 mm 精测，
   主体则从切分处继续测量并跳过大径端 C1 外推；最后将 0 ~ L_straight mm 的直管段
   实测站位与主体站位按里程连续拼接（必要时桥接斜切过渡），保证全长无缝对齐。
"""
from __future__ import annotations

import copy
import logging
from typing import Callable, Optional

import numpy as np

from .brep_sections import contour_thickness, section_shape
from .geometry import orthonormal_basis, sparse_indices_by_arc_length
from .station_plan import station_step_mm

logger = logging.getLogger(__name__)


def _progress(cb: Optional[Callable[[int, str], None]], pct: int, msg: str) -> None:
    if cb is None:
        return
    try:
        cb(int(pct), str(msg))
    except Exception:  # noqa: BLE001
        pass


def _find_end_planar_faces(shape) -> tuple[Optional[dict], Optional[dict], float, float]:
    """在规范化实体中定位小径端（x 小）与大径端（x 大）的环形平面端面。"""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    vals = bbox.Get()
    x_min, x_max = float(vals[0]), float(vals[3])
    span = max(x_max - x_min, 1e-6)

    from .end_treatment import _group_coplanar_end_patches

    patches = []
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            normal = np.array(plane.Axis().Direction().Coord(), dtype=float)
            wires_ex = TopExp_Explorer(face, TopAbs_WIRE)
            wire_count = 0
            while wires_ex.More():
                wire_count += 1
                wires_ex.Next()
            # 环形端面为单张双环（wires>=2）或对称拼合的共面半环组（wires==1）
            if wire_count >= 1 and abs(float(normal[0])) > 0.25:
                prop = GProp_GProps()
                BRepGProp.SurfaceProperties_s(face, prop)
                point = np.array(prop.CentreOfMass().Coord(), dtype=float)
                area = float(prop.Mass())
                if wire_count >= 2 or area > 0.5:
                    patches.append({
                        "point": point.tolist(),
                        "normal": normal.tolist(),
                        "area_mm2": area,
                        "wires": int(wire_count),
                        "source": "cad_planar_end_face",
                    })
        ex.Next()

    candidates = _group_coplanar_end_patches(patches)
    if not candidates:
        return None, None, x_min, x_max

    small_cands = [c for c in candidates if (c["point"][0] - x_min) <= 0.25 * span]
    large_cands = [c for c in candidates if (x_max - c["point"][0]) <= 0.25 * span]
    small_plane = min(small_cands, key=lambda c: c["point"][0]) if small_cands else None
    large_plane = max(large_cands, key=lambda c: c["point"][0]) if large_cands else None
    if small_plane is not None and large_plane is not None and small_plane is large_plane:
        large_plane = None
    return small_plane, large_plane, x_min, x_max


def _is_straight_match(sec: dict, d: float, P_ref: float, A_ref: float, C_ref: np.ndarray, inward_n: np.ndarray) -> bool:
    if not sec or not sec.get("valid"):
        return False
    dp = abs(float(sec["perimeter"]) - P_ref)
    if dp > max(0.05, 0.001 * P_ref):
        return False
    da = abs(float(sec["outer_area"]) - A_ref) / max(A_ref, 1e-6)
    if da > 0.003:
        return False
    rel = np.asarray(sec["center"], dtype=float) - C_ref
    lat = float(np.linalg.norm(rel - float(np.dot(rel, inward_n)) * inward_n))
    if lat > max(0.03, 0.001 * abs(float(d))):
        return False
    return True


def _detect_one_end(
    shape,
    plane: Optional[dict],
    *,
    inward_sign: float,
    span: float,
    max_length_mm: float,
    max_ratio: float,
    min_length_mm: float,
    require_boundary: bool,
) -> dict:
    if plane is None:
        return {"detected": False, "trimmed": False, "length_mm": 0.0}

    pt = np.asarray(plane["point"], dtype=float)
    n = np.asarray(plane["normal"], dtype=float)
    n_norm = float(np.linalg.norm(n))
    if n_norm < 1e-12:
        return {"detected": False, "trimmed": False, "length_mm": 0.0}
    n = n / n_norm
    if n[0] * inward_sign < 0.0:
        n = -n

    # 避开端面本身重合奇异：先从 0.5 mm（或 1.0 mm）采集参考截面
    d_ref = None
    sec_ref = None
    for cand_d in (0.5, 1.0):
        sec = section_shape(shape, pt + cand_d * n, n, details=False, deflection=0.01)
        if sec.get("valid"):
            d_ref = cand_d
            sec_ref = sec
            break
    if sec_ref is None:
        return {"detected": False, "trimmed": False, "length_mm": 0.0}

    P_ref = float(sec_ref["perimeter"])
    A_ref = float(sec_ref["outer_area"])
    C_ref = np.asarray(sec_ref["center"], dtype=float)

    scan_limit = min(float(max_length_mm), float(max_ratio) * float(span))
    if scan_limit < float(min_length_mm):
        return {"detected": False, "trimmed": False, "length_mm": 0.0}

    # 指数倍增探测：极大减少长直管段的布尔切面次数，随后二分精确锁界
    probes: list[float] = []
    cur = 2.0
    while cur < scan_limit - 1e-6:
        if cur > float(d_ref) + 1e-6:
            probes.append(float(cur))
        cur *= 2.0
    if scan_limit > float(d_ref) + 1e-6 and (not probes or abs(probes[-1] - scan_limit) > 1e-4):
        probes.append(float(scan_limit))

    d_ok = float(d_ref)
    d_fail: Optional[float] = None
    for cursor in probes:
        sec = section_shape(shape, pt + cursor * n, n, details=False, deflection=0.01)
        if _is_straight_match(sec, cursor, P_ref, A_ref, C_ref, n):
            d_ok = float(cursor)
        else:
            d_fail = float(cursor)
            break

    # 若直到扫描上限都未偏离，核验远端是否整管全直等径（如直圆管不得误判切分）
    at_scan_limit = False
    if d_fail is None:
        body_deviated = False
        for frac in (0.55, 0.70, 0.85):
            d_check = frac * float(span)
            if d_check <= d_ok + 1.0:
                continue
            sec = section_shape(shape, pt + d_check * n, n, details=False, deflection=0.01)
            if not _is_straight_match(sec, d_check, P_ref, A_ref, C_ref, n):
                body_deviated = True
                break
        if not body_deviated:
            # 整管全直等径，无需切分也不报端直段
            return {"detected": False, "trimmed": False, "length_mm": 0.0}
        if require_boundary:
            # 大径端未在扫描上限内遇到明确变化边界，稳妥起见不切除
            return {"detected": False, "trimmed": False, "length_mm": 0.0}
        at_scan_limit = True
        length_mm = round(float(d_ok), 2)
    else:
        # 二分精准锁定分界距离（大径端 7 次，精度 <= 0.25 mm；小径端仅提示，5 次）
        lo_d, hi_d = d_ok, d_fail
        iters = 7 if require_boundary else 5
        for _ in range(iters):
            mid = 0.5 * (lo_d + hi_d)
            sec = section_shape(shape, pt + mid * n, n, details=False, deflection=0.01)
            if _is_straight_match(sec, mid, P_ref, A_ref, C_ref, n):
                lo_d = mid
            else:
                hi_d = mid
        length_mm = round(float(lo_d), 3)

    if length_mm < float(min_length_mm):
        return {"detected": False, "trimmed": False, "length_mm": 0.0}

    cut_pt = pt + float(length_mm) * n
    return {
        "detected": True,
        "trimmed": False,
        "at_scan_limit": bool(at_scan_limit),
        "length_mm": float(length_mm),
        "axis": [float(v) for v in n],
        "end_point": [float(v) for v in pt],
        "cut_point": [float(v) for v in cut_pt],
        "cut_plane": {
            "point": [float(v) for v in cut_pt],
            "normal": [float(v) for v in (-n)],
            "source": "straight_cut_plane",
        },
        "perimeter_mm": round(P_ref, 4),
        "area_mm2": round(A_ref, 4),
    }


def detect_end_straight_segments(
    shape,
    *,
    max_length_mm: float = 100.0,
    max_ratio: float = 0.40,
    min_length_mm: float = 3.0,
) -> dict:
    """在预处理后的规范实体上智能识别大径端与小径端直管段。

    返回值中大径端带 ``cut_plane``（供后续切除与单独测量），小径端仅携带识别长度与提示。
    """
    small_plane, large_plane, x_min, x_max = _find_end_planar_faces(shape)
    span = max(x_max - x_min, 1e-6)

    large_info = _detect_one_end(
        shape,
        large_plane,
        inward_sign=-1.0,
        span=span,
        max_length_mm=max_length_mm,
        max_ratio=max_ratio,
        min_length_mm=min_length_mm,
        require_boundary=True,
    )
    small_info_raw = _detect_one_end(
        shape,
        small_plane,
        inward_sign=1.0,
        span=span,
        max_length_mm=max_length_mm,
        max_ratio=max_ratio,
        min_length_mm=min_length_mm,
        require_boundary=False,
    )

    tip = None
    if small_info_raw.get("detected"):
        if small_info_raw.get("at_scan_limit"):
            tip = (
                f"小径端检测到至少 {small_info_raw['length_mm']:.2f} mm 的等截面直管段"
                f"（已达扫描上限），按约定保留在主体中不切除。"
            )
        else:
            tip = (
                f"小径端检测到约 {small_info_raw['length_mm']:.2f} mm 的直管段"
                f"，按约定保留在主体中不切除。"
            )

    small_info = {
        "detected": bool(small_info_raw.get("detected")),
        "trimmed": False,
        "at_scan_limit": bool(small_info_raw.get("at_scan_limit", False)),
        "length_mm": float(small_info_raw.get("length_mm", 0.0)),
        "axis": small_info_raw.get("axis"),
        "tip": tip,
    }

    return {
        "enabled": True,
        "large_end": large_info,
        "small_end": small_info,
    }


def _solid_count_and_volume(shape) -> tuple[int, float]:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    count = 0
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        count += 1
        ex.Next()
    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop)
    return count, abs(float(prop.Mass()))


def _cut_solid_with_halfspace_box(shape, cut_pt: np.ndarray, inward_n: np.ndarray, diag: float):
    """用位于 cut_pt 朝 -inward_n 一侧（覆盖被切直管段）的大长方体做布尔减。"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    size = max(200.0, 2.5 * float(diag))
    # 局部坐标系 Z 轴指向 -inward_n（即朝管端外部），Box 覆盖 [-size/2, size/2]^2 × [0, size]
    out_dir = -np.asarray(inward_n, dtype=float)
    out_dir /= max(float(np.linalg.norm(out_dir)), 1e-12)
    _, u_vec, _ = orthonormal_basis(out_dir)

    ax = gp_Ax2(
        gp_Pnt(float(cut_pt[0]), float(cut_pt[1]), float(cut_pt[2])),
        gp_Dir(float(out_dir[0]), float(out_dir[1]), float(out_dir[2])),
        gp_Dir(float(u_vec[0]), float(u_vec[1]), float(u_vec[2])),
    )
    # 先在原点建 Box 再借助 gp_Ax2 对齐：gp_Ax2 上用 MakeBox(ax, dx, dy, dz) 的原点在角点，
    # 因此把原点向 -u/-v 各移 size/2，确保在垂直于轴的整个横截面上完全包住管件
    v_vec = np.cross(out_dir, u_vec)
    corner = cut_pt - 0.5 * size * u_vec - 0.5 * size * v_vec
    ax_corner = gp_Ax2(
        gp_Pnt(float(corner[0]), float(corner[1]), float(corner[2])),
        gp_Dir(float(out_dir[0]), float(out_dir[1]), float(out_dir[2])),
        gp_Dir(float(u_vec[0]), float(u_vec[1]), float(u_vec[2])),
    )
    cutter = BRepPrimAPI_MakeBox(ax_corner, size, size, size).Shape()
    cut_op = BRepAlgoAPI_Cut(shape, cutter)
    cut_op.Build()
    if not cut_op.IsDone():
        raise RuntimeError("布尔切除失败")
    res = cut_op.Shape()
    if res.IsNull():
        raise RuntimeError("布尔切除返回空几何")
    return res


def cut_large_end_straight(shape, large_info: dict):
    """切除大径端直管段，返回主体 ``TopoDS_Shape`` 并就地同步精确切割长度/平面。"""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    if not large_info or not large_info.get("detected"):
        raise ValueError("未检测到可切除的大径端直管段")

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    vals = bbox.Get()
    diag = float(np.linalg.norm([vals[3] - vals[0], vals[4] - vals[1], vals[5] - vals[2]]))

    orig_count, orig_vol = _solid_count_and_volume(shape)
    if orig_count != 1:
        raise ValueError(f"期望单一封闭实体，当前包含 {orig_count} 个实体")

    pt = np.asarray(large_info["end_point"], dtype=float)
    n = np.asarray(large_info["axis"], dtype=float)
    n = n / max(float(np.linalg.norm(n)), 1e-12)
    base_len = float(large_info["length_mm"])

    last_err = None
    for offset in (0.0, -0.05, 0.05, -0.10, 0.10, -0.25, 0.25):
        cand_len = base_len + offset
        if cand_len < 2.0:
            continue
        cut_pt = pt + cand_len * n
        try:
            body = _cut_solid_with_halfspace_box(shape, cut_pt, n, diag)
            cnt, vol = _solid_count_and_volume(body)
            if cnt == 1 and 0.05 * orig_vol < vol < orig_vol - 1.0:
                if abs(offset) > 1e-9:
                    large_info["length_mm"] = round(float(cand_len), 3)
                    large_info["cut_point"] = [float(v) for v in cut_pt]
                    large_info["cut_plane"] = {
                        "point": [float(v) for v in cut_pt],
                        "normal": [float(v) for v in (-n)],
                        "source": "straight_cut_plane",
                    }
                return body
            last_err = RuntimeError(f"切除结果实体数={cnt}, 体积={vol:.2f}/{orig_vol:.2f}")
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    raise RuntimeError(f"大径端直管段布尔切除失败：{last_err}")


def measure_straight_segment(shape, large_info: dict, *, step_mm: float = 1.0) -> list[dict]:
    """沿大径端直管段自身轴线单独做 1 mm（或 step_mm）精密截面测量，返回 0..L_straight 站位列表。"""
    from .brep_engine import section_record

    if not large_info or not large_info.get("detected"):
        return []

    L_straight = float(large_info["length_mm"])
    if L_straight <= 0.0:
        return []

    pt = np.asarray(large_info["end_point"], dtype=float)
    n = np.asarray(large_info["axis"], dtype=float)
    n = n / max(float(np.linalg.norm(n)), 1e-12)

    step = float(step_mm) if step_mm and float(step_mm) > 0 else float(station_step_mm())
    ds = np.arange(0.0, L_straight, step, dtype=float)
    if len(ds) == 0 or abs(L_straight - float(ds[-1])) > 1e-4:
        ds = np.r_[ds, L_straight]

    rows: list[dict] = []
    # 避开端面本身（d=0）与切缝边界：实际切在 [0.25, L_straight-0.25] 并精确平移轮廓坐标到 d
    safe_lo = min(0.25, 0.25 * L_straight)
    safe_hi = max(safe_lo, L_straight - safe_lo)

    cached_sec = None
    for idx, d in enumerate(ds):
        d_val = float(d)
        d_cut = min(max(d_val, safe_lo), safe_hi)
        target_origin = pt + d_cut * n
        sec = section_shape(shape, target_origin, n, details=True, deflection=0.003)
        if not sec.get("valid"):
            # 若贴近交界处切片偶发失效，回用直管段内部稳定截面平移
            if cached_sec is None:
                mid_d = 0.5 * L_straight
                mid_sec = section_shape(shape, pt + mid_d * n, n, details=True, deflection=0.003)
                if not mid_sec.get("valid"):
                    raise RuntimeError(f"大径端直管段截面测量失败（d={d_val:.2f} mm）：{sec.get('reason')}")
                sec = mid_sec
                d_cut = mid_d
            else:
                sec = cached_sec
                d_cut = float(cached_sec["_d_cut"])
        else:
            cached_sec = dict(sec)
            cached_sec["_d_cut"] = d_cut

        delta_shift = (d_val - d_cut) * n
        row = section_record(sec, np.asarray(sec["center"], dtype=float) + delta_shift)
        if abs(d_val - d_cut) > 1e-9:
            pos = np.asarray(sec["center"], dtype=float) + delta_shift
            row["position"] = pos.tolist()
            row["outline_3d"] = (np.asarray(sec["outline_3d"], dtype=float) + delta_shift).tolist()
            row["inner_outline_3d"] = (np.asarray(sec["inner_outline_3d"], dtype=float) + delta_shift).tolist()
            row["centroid_residual_mm"] = 0.0
        row["cumulative_length"] = float(d_val)
        row["normal"] = n.tolist()
        row["measurement_status"] = "measured"
        row["normal_deviation_deg"] = 0.0
        row["station_source"] = "end_straight_segment"
        row["end_straight_segment"] = True
        row["index"] = idx
        rows.append(row)

    # 统一局部基方向连续性，消除相邻站微弱数值翻转
    for i in range(1, len(rows)):
        prev_u = np.asarray(rows[i - 1]["basis_u"], dtype=float)
        cur_u = np.asarray(rows[i]["basis_u"], dtype=float)
        if float(np.dot(prev_u, cur_u)) < 0.0:
            rows[i]["basis_u"] = (-cur_u).tolist()
            rows[i]["basis_v"] = (-np.asarray(rows[i]["basis_v"], dtype=float)).tolist()
            rows[i]["outer_2d"] = [[-p[0], -p[1]] for p in rows[i]["outer_2d"]]
            rows[i]["inner_2d"] = [[-p[0], -p[1]] for p in rows[i]["inner_2d"]]
    return rows


def _bridge_junction_rows(row_a: dict, row_b: dict, *, step_mm: float = 1.0) -> list[dict]:
    """当直管段末站与主体首站存在大于 ~1.2*step 的斜切过渡间隙时，线性插值桥接。"""
    sa = float(row_a["cumulative_length"])
    sb = float(row_b["cumulative_length"])
    gap = sb - sa
    if gap <= max(1.2, 1.2 * float(step_mm)):
        return []

    n_steps = max(2, int(round(gap / max(float(step_mm), 0.5))))
    targets = np.linspace(sa, sb, n_steps + 1)[1:-1]
    if len(targets) == 0:
        return []

    pa = np.asarray(row_a["position"], dtype=float)
    pb = np.asarray(row_b["position"], dtype=float)
    na = np.asarray(row_a["normal"], dtype=float)
    nb = np.asarray(row_b["normal"], dtype=float)
    ua = np.asarray(row_a["basis_u"], dtype=float)
    outer_a = np.asarray(row_a["outer_2d"], dtype=float)
    inner_a = np.asarray(row_a["inner_2d"], dtype=float)

    # 若首尾面积差异明显，计算外环缩放目标
    from shapely.geometry import Polygon

    orig_len = max(float(Polygon(outer_a).length), 1e-9)
    bridge_rows: list[dict] = []
    for s_val in targets:
        w = (float(s_val) - sa) / gap
        pos = (1.0 - w) * pa + w * pb
        n = (1.0 - w) * na + w * nb
        n_norm = float(np.linalg.norm(n))
        n = (n / n_norm) if n_norm > 1e-12 else na.copy()
        u = ua - float(np.dot(ua, n)) * n
        u_norm = float(np.linalg.norm(u))
        if u_norm < 1e-9:
            _, u, v = orthonormal_basis(n)
        else:
            u = u / u_norm
            v = np.cross(n, u)

        perim = (1.0 - w) * float(row_a["perimeter"]) + w * float(row_b["perimeter"])
        inner_perim = (1.0 - w) * float(row_a.get("inner_perimeter") or row_a["perimeter"]) + w * float(
            row_b.get("inner_perimeter") or row_b["perimeter"]
        )
        wall = (1.0 - w) * float(row_a["wall_thickness"]) + w * float(row_b["wall_thickness"])
        scale = perim / orig_len
        outer = outer_a * scale
        inner = inner_a * scale
        stats = contour_thickness(outer, inner)
        area = float(abs(Polygon(outer).area) - abs(Polygon(inner).area))

        row = copy.deepcopy(row_a)
        row.update({
            "position": pos.tolist(),
            "normal": n.tolist(),
            "basis_u": u.tolist(),
            "basis_v": v.tolist(),
            "cumulative_length": float(s_val),
            "perimeter": float(perim),
            "inner_perimeter": float(inner_perim),
            "equivalent_diameter": float(perim / np.pi),
            "wall_thickness": float(wall),
            "wall_thickness_min": float(stats["min_mm"]),
            "wall_thickness_max": float(stats["max_mm"]),
            "wall_thickness_mean": float(stats["mean_mm"]),
            "wall_area": max(0.0, area),
            "outer_2d": outer.tolist(),
            "inner_2d": inner.tolist(),
            "outline_3d": (pos + outer @ np.vstack([u, v])).tolist(),
            "inner_outline_3d": (pos + inner @ np.vstack([u, v])).tolist(),
            "centroid_residual_mm": 0.0,
            "normal_deviation_deg": 0.0,
            "measurement_status": "measured",
            "station_source": "straight_junction_bridge",
            "straight_junction_bridge": True,
        })
        row.pop("end_straight_segment", None)
        row.pop("x_length", None)
        row.pop("y_length", None)
        bridge_rows.append(row)
    return bridge_rows


def _shape_volume_and_bbox(shape) -> tuple[float, list[float]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    prop = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, prop)
    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    return abs(float(prop.Mass())), [float(v) for v in bbox.Get()]


def merge_straight_and_body_payload(
    straight_rows: list[dict],
    body_payload: dict,
    full_shape,
    detect_info: dict,
    *,
    sparse_step_mm: float = 25.0,
) -> dict:
    """将大径端直管段独立测量站位（0..L_straight）与主体测量结果合并为完整管件 payload。"""
    if not isinstance(body_payload, dict) or body_payload.get("error"):
        return body_payload

    out = copy.deepcopy(body_payload)
    large_info = dict((detect_info or {}).get("large_end") or {})
    L_straight = float(large_info.get("length_mm") or 0.0)
    if L_straight <= 0.0 or not straight_rows:
        return out

    # 计算相邻直管段站距，确保直管段起点=0、末站=L_straight
    straight = copy.deepcopy(straight_rows)
    step = float(straight[1]["cumulative_length"] - straight[0]["cumulative_length"]) if len(straight) > 1 else 1.0

    raw_body = list(out.get("sections_full") or [])
    shifted_body: list[dict] = []
    for row in raw_body:
        item = copy.deepcopy(row)
        s_shifted = float(item.get("cumulative_length") or 0.0) + L_straight
        if s_shifted <= L_straight + 0.25:
            # 过滤切缝首站重叠点，防止与直管段末站 L_straight 冲突
            continue
        item["cumulative_length"] = s_shifted
        shifted_body.append(item)

    if not shifted_body:
        raise ValueError("主体测量结果有效站位为空，无法与大径端直管段合并")

    bridge_rows = _bridge_junction_rows(straight[-1], shifted_body[0], step_mm=step)
    merged_sections = straight + bridge_rows + shifted_body
    for idx, row in enumerate(merged_sections):
        row["index"] = idx

    # 更新稀疏截面（按全长弧长抽取）
    contoured = [s for s in merged_sections if s.get("outline_3d") and not s.get("straight_fill")]
    contoured_lengths = np.array([float(s["cumulative_length"]) for s in contoured], dtype=float)
    sparse = []
    if len(contoured) > 0:
        for i in sparse_indices_by_arc_length(contoured_lengths, step_mm=sparse_step_mm):
            s = contoured[i]
            sparse.append(
                {k: s[k] for k in ("position", "perimeter", "wall_thickness", "cumulative_length", "index")}
                | {"outline": s["outline_3d"] + [s["outline_3d"][0]]}
            )

    centerline = np.array([s["position"] for s in merged_sections], dtype=float)
    lengths = np.array([float(s["cumulative_length"]) for s in merged_sections], dtype=float)
    measured = [
        s for s in merged_sections
        if s.get("measurement_status") != "extrapolated" and not s.get("straight_fill")
    ]
    wt = np.array([float(s["wall_thickness"]) for s in merged_sections if not s.get("straight_fill")], dtype=float)
    measured_wt = np.array([float(s["wall_thickness"]) for s in measured], dtype=float) if measured else wt

    full_vol, full_bbox = _shape_volume_and_bbox(full_shape)
    geo_arc = float(np.sum(np.linalg.norm(np.diff(centerline, axis=0), axis=1))) if len(centerline) >= 2 else 0.0
    end_dist = float(np.linalg.norm(centerline[-1] - centerline[0])) if len(centerline) >= 2 else 0.0

    out["sections_full"] = merged_sections
    out["sections"] = sparse
    out["center_line_points"] = centerline.tolist()
    out["center_line_length"] = float(lengths[-1])
    out["centerline_endpoint_length"] = end_dist
    out["actual_z_length"] = end_dist
    out["bounding_box"] = full_bbox
    out["volume"] = full_vol
    if len(wt):
        out["wall_thickness_stats"] = {
            "median_mm": float(np.median(wt)),
            "mean_mm": float(wt.mean()),
            "min_mm": float(wt.min()),
            "max_mm": float(wt.max()),
            "count": int(len(wt)),
        }

    # 若主体的 dense 网格存在（粗站距模式），同样补充直管段层
    if isinstance(out.get("sections_dense"), list) and out["sections_dense"]:
        dense_body = []
        for row in out["sections_dense"]:
            item = copy.deepcopy(row)
            s_shifted = float(item.get("cumulative_length") or 0.0) + L_straight
            if s_shifted <= L_straight + 0.25:
                continue
            item["cumulative_length"] = s_shifted
            dense_body.append(item)
        dense_merged = straight + bridge_rows + dense_body
        for idx, row in enumerate(dense_merged):
            row["index"] = idx
        out["sections_dense"] = dense_merged

    # 同步算法 A 的型线总长度（含直管段部分）
    if isinstance(out.get("profile_lines"), dict):
        plines = copy.deepcopy(out["profile_lines"])
        for side_key in ("upper", "lower"):
            if isinstance(plines.get(side_key), dict) and "length_mm" in plines[side_key]:
                plines[side_key]["length_mm"] = round(float(plines[side_key]["length_mm"]) + L_straight, 4)
        for len_key in ("reference_length_mm", "shorter_length_mm", "longer_length_mm"):
            if len_key in plines and plines[len_key] is not None:
                plines[len_key] = round(float(plines[len_key]) + L_straight, 4)
        plines["includes_straight_segment_mm"] = round(L_straight, 4)
        out["profile_lines"] = plines

    large_info["trimmed"] = True
    large_info["merged_straight_stations"] = int(len(straight))
    large_info["bridge_stations"] = int(len(bridge_rows))
    seg_meta = {
        "enabled": True,
        "large_end": large_info,
        "small_end": dict((detect_info or {}).get("small_end") or {"detected": False, "trimmed": False}),
    }
    out["end_straight_segments"] = seg_meta

    quality = out.get("analysis_quality")
    if isinstance(quality, dict):
        quality["measured_station_count"] = int(len(measured))
        quality["geometric_centerline_length_mm"] = geo_arc
        if len(measured_wt):
            quality["wall_thickness_stats"] = {
                "median_mm": float(np.median(measured_wt)),
                "mean_mm": float(measured_wt.mean()),
                "min_mm": float(measured_wt.min()),
                "max_mm": float(measured_wt.max()),
                "count": int(len(measured_wt)),
            }
        quality["end_straight_segments"] = seg_meta
        if isinstance(out.get("profile_lines"), dict):
            quality["profile_lines"] = {
                k: v for k, v in out["profile_lines"].items()
                if k in ("reference_side", "reference_length_mm", "shorter_length_mm", "longer_length_mm", "includes_straight_segment_mm")
                or isinstance(v, (int, float, str, bool))
            }
            if isinstance(out["profile_lines"].get("upper"), dict):
                quality["profile_lines"]["upper_length_mm"] = out["profile_lines"]["upper"].get("length_mm")
            if isinstance(out["profile_lines"].get("lower"), dict):
                quality["profile_lines"]["lower_length_mm"] = out["profile_lines"]["lower"].get("length_mm")
        end_info = quality.get("end_treatment")
        if isinstance(end_info, dict):
            end_info["reference_length_mm"] = float(lengths[-1])
            end_info["straight_segment_length_mm"] = L_straight

        warnings = list(quality.get("warnings") or [])
        msg_large = (
            f"大径端智能识别出 {L_straight:.2f} mm 等截面直管段：已分离并沿直管段轴线单独实测"
            f"（{len(straight)} 个实测站位并入 0～{L_straight:.2f} mm），主体从切分处接续并跳过大径端 C1 外推。"
        )
        if msg_large not in warnings:
            warnings.insert(0, msg_large)
        small_tip = seg_meta["small_end"].get("tip")
        if small_tip and small_tip not in warnings:
            warnings.insert(1, small_tip)
        quality["warnings"] = warnings

    return out
