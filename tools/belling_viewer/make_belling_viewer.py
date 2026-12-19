# -*- coding: utf-8 -*-
"""扩口测量修正数据、芯轴与型腔站位及三维模型离线 WebGL 可视化生成器。

从 part_viewer_out_v2/_cache/ 读取 7 管件（A/B/C 算法）测量缓存，按以下口径构建数据并生成独立看板：
  1. 外径周长修正：剔除大径端直管段 Ls + 有效段保形平滑（smooth_perimeter_series，径向偏差 <= 0.03 mm）；
  2. 壁厚修正：使用系统内置 analyze_uploaded_wall() 自动识别等壁厚段 TL1~TL4（整段拉平）与过渡段 TLM1~TLM3（线性化）；
  3. 三维实体：使用修正后壁厚与外径生成原生 4 面双半 NURBS 扩口腔体、3 面全局 C2 短芯轴与长芯轴，以及 2 实体同轴配合体；
  4. 输出：
     <out>/viewer/
       index.html
       <part>.html
       assets/three_bundle.min.js
       step/<part>_alg<A|B|C>_01_扩口腔体.step
       step/<part>_alg<A|B|C>_02_扩口短芯轴.step
       step/<part>_alg<A|B|C>_02_扩口长芯轴.step
       step/<part>_alg<A|B|C>_03_腔体与长芯轴配合.step
       open_viewer.py / open_viewer.cmd
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
import time
import traceback
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
TOOLS_DIR = ROOT / "tools"
for _p in (str(BACKEND_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import batch_entity_models as B  # noqa: E402
import compound_io  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.GeomAbs import (  # noqa: E402
    GeomAbs_BSplineCurve,
    GeomAbs_BSplineSurface,
    GeomAbs_Plane,
    GeomAbs_SurfaceOfRevolution,
)
from OCP.IFSelect import IFSelect_RetDone  # noqa: E402
from OCP.STEPControl import STEPControl_Reader  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402

from core.common.solid_geometry import bounds, step_bytes, volume  # noqa: E402
from core.entity import checks as entity_checks  # noqa: E402
from core.pp.mesh_converter import shape_to_mesh  # noqa: E402
from core.pp.wall_thickness_segments import analyze_uploaded_wall  # noqa: E402
from core.rfm.processors import (  # noqa: E402
    BellingProcessor,
    detect_large_end_straight,
    perimeter_series,
    smooth_perimeter_series,
)
from core.rfm.quality import inspect_solid  # noqa: E402

DEFAULT_OUT_ROOT = Path(r"D:\AAAGNT-7-压弯压扁修改\belling_viewer_out")
ASSET_BUNDLE = ROOT / "tools" / "part_viewer" / "assets" / "three_bundle.min.js"
VIEWER_TEMPLATE = Path(__file__).with_name("viewer_template.html")
INDEX_TEMPLATE = Path(__file__).with_name("index_template.html")
SKIP_GROUPS = {("24TK_1324-2", "A")}

# 未测出算法的说明（与 part_viewer 口径一致）
ALG_FAILURE_REASONS: dict[str, dict[str, str]] = {
    "24TK_1324-1": {
        "B": "算法 B 要求 STEP 两端均有环形平面端面，本件不满足，请改用算法 A 或 C。",
    },
    "24TK_1324-2": {
        "A": "算法 A 本件未生成可用连续型线缓存（跳过），请查看算法 B 或 C。",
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


def _read_raw_step(path: Path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError(f"读取 STEP 失败：{path}")
    return reader.OneShape()


def _revolution_knot_stats(shape) -> tuple[int, int]:
    """返回旋转侧面母线 (NbKnots, max_internal_mult)。"""
    nb_knots = 0
    max_mult = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        surf = BRepAdaptor_Surface(TopoDS.Face_s(exp.Current()))
        if surf.GetType() == GeomAbs_SurfaceOfRevolution:
            basis = surf.BasisCurve()
            if basis.GetType() == GeomAbs_BSplineCurve:
                bs = basis.BSpline()
                nb_knots = max(nb_knots, int(bs.NbKnots()))
                for i in range(2, bs.NbKnots()):
                    max_mult = max(max_mult, int(bs.Multiplicity(i)))
        exp.Next()
    return nb_knots, max_mult


def _build_wall_segments(fields: dict) -> list[dict]:
    """根据 analyze_uploaded_wall 返回的 fields 构造按轴向顺序排列的 TL*/TLM* 分段标注。"""
    segs = []
    cur = 0.0
    for idx in range(1, 5):
        tl_len = fields.get(f"TL{idx}")
        t_val = fields.get(f"T{idx}")
        if tl_len is not None and t_val is not None and float(tl_len) > 0:
            s0 = cur
            s1 = cur + float(tl_len)
            segs.append({
                "name": f"TL{idx}",
                "kind": "flat",
                "s0": r(s0, 2),
                "s1": r(s1, 2),
                "length": r(tl_len, 2),
                "t0": r(t_val, 3),
                "t1": r(t_val, 3),
            })
            cur = s1
        if idx < 4:
            tlm_len = fields.get(f"TLM{idx}")
            t_next = fields.get(f"T{idx + 1}")
            if tlm_len is not None and float(tlm_len) > 0 and t_val is not None and t_next is not None:
                s0 = cur
                s1 = cur + float(tlm_len)
                segs.append({
                    "name": f"TLM{idx}",
                    "kind": "trans",
                    "s0": r(s0, 2),
                    "s1": r(s1, 2),
                    "length": r(tlm_len, 2),
                    "t0": r(t_val, 3),
                    "t1": r(t_next, 3),
                })
                cur = s1
    return segs


def _compact_mesh(shape, tol: float = 0.2, ang_tol: float = 0.18) -> dict:
    raw = shape_to_mesh(shape, tolerance=tol, angular_tolerance=ang_tol)
    verts = [round(float(v), 2) for v in raw["vertices"]]
    faces = [int(i) for i in raw["faces"]]
    return {
        "v": verts,
        "f": faces,
        "vc": len(verts) // 3,
        "fc": len(faces) // 3,
    }


def _compute_parting_lines(cav_prof: dict, n_pts: int = 140) -> list[list[list[float]]]:
    """根据标准 X 轴型腔母线构造两条 xOy 分型边折线 [x, 0, +r] 与 [x, 0, -r]。"""
    xs = np.asarray(cav_prof["stations_mm"], dtype=float)
    rs = np.asarray(cav_prof["diameters_mm"], dtype=float) / 2.0
    if len(xs) < 2:
        return [[], []]
    if len(xs) > n_pts:
        x_sample = np.linspace(float(xs[0]), float(xs[-1]), n_pts)
        r_sample = np.interp(x_sample, xs, rs)
    else:
        x_sample, r_sample = xs, rs
    upper = [[r(xi, 2), 0.0, r(ri, 2)] for xi, ri in zip(x_sample, r_sample)]
    lower = [[r(xi, 2), 0.0, r(-ri, 2)] for xi, ri in zip(x_sample, r_sample)]
    return [upper, lower]


def _make_proc(rows: list[dict], sections: list[dict], length: float, *, match_cavity: bool) -> BellingProcessor:
    proc = BellingProcessor()
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    proc.belling_length = min(200.0, float(length))
    proc.wall_thickness = 2.0
    proc.wall_thickness_source = "data"
    proc.match_cavity_length = match_cavity
    proc.exclude_large_end_straight = True
    return proc


def _process_one_group(part: str, alg: str, step_dir: Path) -> dict:
    t0 = time.perf_counter()
    rows_raw, sections, source_len = B.make_ctx(part, alg)

    # 1) 原始测量列
    _, s_raw, p_raw = perimeter_series(rows_raw)
    t_raw = np.array([float(row["壁厚(mm)"]) for row in rows_raw], dtype=float)

    # 2) 大径端直管段 Ls 识别 + 有效段外径保形平滑
    ls_mm, ls_src = detect_large_end_straight(rows_raw, sections=sections)
    ls_mm = float(ls_mm or 0.0)
    eff_mask = s_raw >= (ls_mm - 1e-6)
    p_smooth = p_raw.copy()
    if int(np.sum(eff_mask)) >= 3:
        p_smooth[eff_mask] = smooth_perimeter_series(s_raw[eff_mask], p_raw[eff_mask], max_radial_dev_mm=0.03)
    dr_mm = (p_smooth - p_raw) / (2.0 * np.pi)

    # 3) 壁厚自动平台规整（analyze_uploaded_wall）
    wall_analysis = analyze_uploaded_wall(sections)
    wall_fields = wall_analysis.get("fields") or {}
    wall_curve = wall_analysis.get("curve") or []
    rec_segs = wall_analysis.get("recommended_segments")
    if wall_curve:
        c_s = np.array([float(pt["cumulative_length"]) for pt in wall_curve], dtype=float)
        c_t = np.array([float(pt["wall_thickness"]) for pt in wall_curve], dtype=float)
        t_corr = np.interp(s_raw, c_s, c_t)
    else:
        t_corr = t_raw.copy()
    # 安全防线：保证修正壁厚严格为正且小于最小半径的一半，避免极端自交
    t_corr = np.clip(t_corr, 0.05, np.maximum(0.1, (p_smooth / (2.0 * np.pi)) * 0.85))
    dt_mm = t_corr - t_raw
    wall_segments = _build_wall_segments(wall_fields)

    # 4) 壁厚平台规整已是 BellingProcessor 的正式几何口径（data 来源默认自动规整），
    #    这里直接传实测行；t_corr 只用于看板曲线展示，避免二次规整。
    proc_short = _make_proc(rows_raw, sections, source_len, match_cavity=False)
    proc_short.generate_mandrel()
    short_prof = dict(proc_short.mandrel_profile)

    proc_long = _make_proc(rows_raw, sections, source_len, match_cavity=True)
    proc_long.generate_mandrel()
    long_prof = dict(proc_long.mandrel_profile)

    proc_long.generate_cavity_model()
    cav_prof = dict(proc_long.cavity_profile)

    # 5) 写出 4 个 STEP 并逐一校验
    prefix = f"{part}_alg{alg}"
    cav_step = step_dir / f"{prefix}_01_扩口腔体.step"
    short_step = step_dir / f"{prefix}_02_扩口短芯轴.step"
    long_step = step_dir / f"{prefix}_02_扩口长芯轴.step"
    fit_step = step_dir / f"{prefix}_03_腔体与长芯轴配合.step"

    cav_step.write_bytes(step_bytes(proc_long.cavity_shape))
    short_step.write_bytes(step_bytes(proc_short.shape))
    long_step.write_bytes(step_bytes(proc_long.shape))
    compound_io.write_compound([proc_long.cavity_shape, proc_long.shape], fit_step)

    sh_cav = _read_raw_step(cav_step)
    rec_cav = entity_checks.inspect_shape(sh_cav)
    q_cav = inspect_solid(sh_cav)
    lo_c, hi_c = bounds(sh_cav)
    cav_text = cav_step.read_text(encoding="utf-8", errors="ignore")
    cav_types = []
    ex_c = TopExp_Explorer(sh_cav, TopAbs_FACE)
    while ex_c.More():
        cav_types.append(BRepAdaptor_Surface(TopoDS.Face_s(ex_c.Current())).GetType())
        ex_c.Next()

    sh_short = _read_raw_step(short_step)
    rec_short = entity_checks.inspect_shape(sh_short)
    short_knots, short_max_mult = _revolution_knot_stats(sh_short)

    sh_long = _read_raw_step(long_step)
    rec_long = entity_checks.inspect_shape(sh_long)
    long_knots, long_max_mult = _revolution_knot_stats(sh_long)
    lo_l, hi_l = bounds(sh_long)

    vol_c = volume(proc_long.cavity_shape)
    vol_l = volume(proc_long.shape)
    compound_io.verify_compound(fit_step, [vol_c, vol_l])
    sh_fit = _read_raw_step(fit_step)
    fit_solids = len(list(compound_io.subshapes(sh_fit, TopAbs_SOLID)))
    fit_faces = len(list(compound_io.subshapes(sh_fit, TopAbs_FACE)))

    errors = []
    if not (rec_cav.faces == 4 and rec_cav.solids == 1 and rec_cav.valid and rec_cav.free_edges == 0 and rec_cav.parting_edges == 2):
        errors.append(f"腔体拓扑异常: {rec_cav}")
    if not (cav_types.count(GeomAbs_BSplineSurface) == 2 and cav_types.count(GeomAbs_Plane) == 2):
        errors.append(f"腔体面类型异常: {cav_types}")
    if "SURFACE_OF_REVOLUTION" in cav_text:
        errors.append("腔体 STEP 仍含 SURFACE_OF_REVOLUTION")
    if q_cav.get("status") != "ok":
        errors.append(f"腔体质量异常: {q_cav}")
    if not (rec_short.faces == 3 and rec_short.solids == 1 and rec_short.valid and rec_short.free_edges == 0):
        errors.append(f"短芯轴拓扑异常: {rec_short}")
    if short_max_mult > 1:
        errors.append(f"短芯轴存在重节点 mult={short_max_mult}")
    if not (rec_long.faces == 3 and rec_long.solids == 1 and rec_long.valid and rec_long.free_edges == 0):
        errors.append(f"长芯轴拓扑异常: {rec_long}")
    if long_max_mult > 1:
        errors.append(f"长芯轴存在重节点 mult={long_max_mult}")
    if not (fit_solids == 2 and fit_faces == 7):
        errors.append(f"配合体异常: solids={fit_solids} faces={fit_faces}")
    if errors:
        raise RuntimeError(" | ".join(errors))

    # 6) 构造标准 X 轴系与原始曲线统一数据
    cav_x = np.asarray(cav_prof["stations_mm"], dtype=float)
    cav_d = np.asarray(cav_prof["diameters_mm"], dtype=float)
    long_x = np.asarray(long_prof["stations_mm"], dtype=float)
    long_d = np.asarray(long_prof["diameters_mm"], dtype=float)
    short_x = np.asarray(short_prof["stations_mm"], dtype=float)
    short_d = np.asarray(short_prof["diameters_mm"], dtype=float)

    l_eff = float(cav_prof["model_length_mm"])
    l_flare = float(short_prof["model_length_mm"])
    ext_len = float(long_prof.get("extension_length_mm") or 0.0)
    fillet_len = float(long_prof.get("transition_length_mm") or 0.0)
    x_fillet_lo = max(0.0, ext_len - 0.5 * fillet_len) if fillet_len > 0 else ext_len
    x_fillet_hi = min(l_eff, ext_len + 0.5 * fillet_len) if fillet_len > 0 else ext_len
    # 同轴对齐大端时短芯轴 x 偏移量
    short_x_offset = max(0.0, l_eff - l_flare) if long_prof.get("extended_end") != "start" else (
        l_eff - l_flare if l_flare < l_eff else 0.0
    )
    # 核实短芯轴落在长芯轴的区段（prof['profile_interval_mm']）
    prof_int = long_prof.get("profile_interval_mm") or [0.0, l_eff]
    flare_x0, flare_x1 = float(prof_int[0]), float(prof_int[1])

    # 按有效测量站构建站位序列（与标准 X 轴系严格 1:1 映射）
    reversed_dir = float(p_smooth[eff_mask][-1]) <= float(p_smooth[eff_mask][0])
    s_eff_arr = s_raw[eff_mask]
    p_eff_raw = p_raw[eff_mask]
    p_eff_corr = p_smooth[eff_mask]
    t_eff_raw = t_raw[eff_mask]
    t_eff_corr = t_corr[eff_mask]
    if reversed_dir:
        x_eff_arr = (float(s_raw[-1]) - s_eff_arr)[::-1]
        s_orig_ord = s_eff_arr[::-1]
        p_raw_ord = p_eff_raw[::-1]
        p_corr_ord = p_eff_corr[::-1]
        t_raw_ord = t_eff_raw[::-1]
        t_corr_ord = t_eff_corr[::-1]
    else:
        x_eff_arr = s_eff_arr - ls_mm
        s_orig_ord = s_eff_arr
        p_raw_ord = p_eff_raw
        p_corr_ord = p_eff_corr
        t_raw_ord = t_eff_raw
        t_corr_ord = t_eff_corr

    d_cav_eff = np.interp(x_eff_arr, cav_x, cav_d)
    d_long_eff = np.interp(x_eff_arr, long_x, long_d)
    gap_eff = 0.5 * (d_cav_eff - d_long_eff)
    d_inner_raw_eff = (p_raw_ord / np.pi) - 2.0 * t_raw_ord

    belling_stations = []
    for i in range(len(x_eff_arr)):
        xi = float(x_eff_arr[i])
        if fillet_len > 0 and x_fillet_lo - 1e-6 <= xi <= x_fillet_hi + 1e-6:
            zone = "fillet"
        elif (xi >= flare_x0 - 1e-6) and (xi <= flare_x1 + 1e-6):
            zone = "flare"
        else:
            zone = "straight_ext"

        # 短芯轴对应位置的外径（若当前 x 落在扩口工作段内）
        d_sh = None
        if flare_x0 - 1e-6 <= xi <= flare_x1 + 1e-6:
            x_sh_local = xi - flare_x0
            if -1e-6 <= x_sh_local <= l_flare + 1e-6:
                d_sh = r(float(np.interp(np.clip(x_sh_local, short_x[0], short_x[-1]), short_x, short_d)), 3)

        belling_stations.append({
            "i": i,
            "x": r(xi, 3),
            "s": r(s_orig_ord[i], 3),
            "z": zone,
            "pr": r(p_raw_ord[i], 3),
            "pc": r(p_corr_ord[i], 3),
            "tr": r(t_raw_ord[i], 3),
            "tc": r(t_corr_ord[i], 3),
            "dc": r(d_cav_eff[i], 3),
            "dl": r(d_long_eff[i], 3),
            "ds": d_sh,
            "gw": r(gap_eff[i], 3),
            "di": r(d_inner_raw_eff[i], 3),
        })

    # 多算法对比用的均匀抽样曲线（含 x 和 0~1 相对位置）
    cmp_u = np.linspace(0.0, 1.0, 180)
    cmp_x = cmp_u * l_eff
    cmp_dc = np.interp(cmp_x, cav_x, cav_d)
    cmp_dl = np.interp(cmp_x, long_x, long_d)
    cmp_tc = np.interp(cmp_x, x_eff_arr, t_corr_ord) if len(x_eff_arr) >= 2 else np.zeros_like(cmp_x)

    # 7) 轻量化 WebGL 网格 + 分型边折线
    mesh_cav = _compact_mesh(proc_long.cavity_shape, tol=0.22, ang_tol=0.18)
    mesh_long = _compact_mesh(proc_long.shape, tol=0.22, ang_tol=0.18)
    mesh_short = _compact_mesh(proc_short.shape, tol=0.22, ang_tol=0.18)
    parting_lines = _compute_parting_lines(cav_prof, n_pts=140)

    step_files = {
        "cav": {"name": cav_step.name, "href": f"step/{cav_step.name}", "kb": r(cav_step.stat().st_size / 1024.0, 1)},
        "short": {"name": short_step.name, "href": f"step/{short_step.name}", "kb": r(short_step.stat().st_size / 1024.0, 1)},
        "long": {"name": long_step.name, "href": f"step/{long_step.name}", "kb": r(long_step.stat().st_size / 1024.0, 1)},
        "fit": {"name": fit_step.name, "href": f"step/{fit_step.name}", "kb": r(fit_step.stat().st_size / 1024.0, 1)},
    }

    wall_label_parts = []
    for seg in wall_segments:
        if seg["kind"] == "flat":
            wall_label_parts.append(f"{seg['name']}={seg['t0']:.2f}mm({seg['length']:.0f})")
    wall_summary_txt = " / ".join(wall_label_parts) if wall_label_parts else f"T={r(float(np.median(t_corr)), 2)}mm"

    dt = round(time.perf_counter() - t0, 2)
    return {
        "alg": alg,
        "ok": True,
        "seconds": dt,
        "meta": {
            "source_length_mm": r(source_len, 3),
            "large_end_straight_mm": r(ls_mm, 3),
            "large_end_straight_source": ls_src,
            "cavity_length_mm": r(l_eff, 3),
            "short_length_mm": r(l_flare, 3),
            "long_length_mm": r(float(long_prof["model_length_mm"]), 3),
            "extension_length_mm": r(ext_len, 3),
            "fillet_mm": r(fillet_len, 2),
            "flare_interval_x": [r(flare_x0, 3), r(flare_x1, 3)],
            "short_x_offset": r(flare_x0, 3),
            "cav_small_dia_mm": r(float(cav_d[0]), 3),
            "cav_large_dia_mm": r(float(cav_d[-1]), 3),
            "long_small_dia_mm": r(float(long_d[0]), 3),
            "long_large_dia_mm": r(float(long_d[-1]), 3),
            "short_small_dia_mm": r(float(short_d[0]), 3),
            "short_large_dia_mm": r(float(short_d[-1]), 3),
            "max_radial_smooth_mm": r(float(np.max(np.abs(dr_mm))), 4),
            "max_wall_corr_mm": r(float(np.max(np.abs(dt_mm))), 4),
            "mean_wall_corr_mm": r(float(np.mean(np.abs(dt_mm))), 4),
            "wall_segments_count": int(rec_segs or len([s for s in wall_segments if s["kind"] == "flat"])),
            "wall_summary": wall_summary_txt,
            "raw_count": len(s_raw),
            "eff_count": len(belling_stations),
        },
        "cad": {
            "cav_faces": rec_cav.faces,
            "cav_parting_edges": rec_cav.parting_edges,
            "cav_seam_deg": r(q_cav.get("max_lateral_seam_deg") or 0.0, 4),
            "cav_volume_mm3": r(vol_c, 1),
            "cav_bounds": [[r(v, 2) for v in lo_c], [r(v, 2) for v in hi_c]],
            "short_faces": rec_short.faces,
            "short_knots": short_knots,
            "short_max_mult": short_max_mult,
            "short_volume_mm3": r(volume(proc_short.shape), 1),
            "long_faces": rec_long.faces,
            "long_knots": long_knots,
            "long_max_mult": long_max_mult,
            "long_volume_mm3": r(vol_l, 1),
            "long_bounds": [[r(v, 2) for v in lo_l], [r(v, 2) for v in hi_l]],
            "fit_solids": fit_solids,
            "fit_faces": fit_faces,
        },
        "wall_segments": wall_segments,
        "raw_series": {
            "s": [r(v, 3) for v in s_raw],
            "pr": [r(v, 3) for v in p_raw],
            "ps": [r(v, 3) for v in p_smooth],
            "dr": [r(v, 4) for v in dr_mm],
            "tr": [r(v, 3) for v in t_raw],
            "tc": [r(v, 3) for v in t_corr],
            "dt": [r(v, 4) for v in dt_mm],
            "trim": [bool(s_raw[i] < ls_mm - 1e-6) for i in range(len(s_raw))],
        },
        "belling_stations": belling_stations,
        "cmp_curve": {
            "u": [r(v, 4) for v in cmp_u],
            "x": [r(v, 2) for v in cmp_x],
            "dc": [r(v, 3) for v in cmp_dc],
            "dl": [r(v, 3) for v in cmp_dl],
            "tc": [r(v, 3) for v in cmp_tc],
        },
        "meshes": {
            "cavity": mesh_cav,
            "long": mesh_long,
            "short": mesh_short,
            "parting_lines": parting_lines,
        },
        "step_files": step_files,
    }


def _write_launchers(viewer_dir: Path):
    open_py = """# -*- coding: utf-8 -*-
\"\"\"扩口数据与三维模型离线可视化 - 本地 HTTP 预览服务。\"\"\"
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
print("=" * 68)
print(" 扩口测量修正数据、芯轴与型腔三维模型可视化 - 本地预览服务")
print(" 访问地址: " + url)
print(" 关闭此窗口即可停止服务。")
print("=" * 68)

threading.Timer(0.6, lambda: webbrowser.open(url)).start()
with socketserver.TCPServer(("127.0.0.1", port), Handler) as httpd:
    httpd.serve_forever()
"""
    (viewer_dir / "open_viewer.py").write_text(open_py, encoding="utf-8")

    open_cmd = """@echo off
setlocal
cd /d "%~dp0"
echo 正在启动扩口数据与三维模型可视化预览服务（关闭此窗口即可退出）...
if exist "D:\\python\\envs\\occ\\Scripts\\python.exe" (
  "D:\\python\\envs\\occ\\Scripts\\python.exe" -u open_viewer.py
) else if exist "D:\\GiantTubeApp\\python\\python.exe" (
  "D:\\GiantTubeApp\\python\\python.exe" -u open_viewer.py
) else (
  python -u open_viewer.py
)
pause
"""
    (viewer_dir / "open_viewer.cmd").write_text(open_cmd, encoding="utf-8")


def _safe_json_embed(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _retemplate_existing(viewer_dir: Path, viewer_tpl: str, index_tpl: str) -> int:
    """不重跑 OCC 几何与 STEP，直接从现有 HTML 提取数据 JSON并用最新模板秒级重渲染。"""
    t0 = time.perf_counter()
    idx_path = viewer_dir / "index.html"
    if not idx_path.is_file():
        raise FileNotFoundError(f"找不到现有总览文件：{idx_path}")
    idx_txt = idx_path.read_text(encoding="utf-8")
    m_idx = re.search(r"const INDEX_DATA = (\{.*?\});\n", idx_txt, re.S)
    if not m_idx:
        raise RuntimeError("无法从现有 index.html 解析 INDEX_DATA")
    index_payload = json.loads(m_idx.group(1).replace("<\\/", "</"))

    for item in index_payload.get("items", []):
        pfile = viewer_dir / item["href"]
        ptxt = pfile.read_text(encoding="utf-8")
        m_p = re.search(r"const PART_DATA = (\{.*?\});\n\nconst ALGS", ptxt, re.S)
        if not m_p:
            raise RuntimeError(f"无法从现有 {pfile.name} 解析 PART_DATA")
        part_payload = json.loads(m_p.group(1).replace("<\\/", "</"))
        new_html = viewer_tpl.replace("__DATA_JSON__", _safe_json_embed(part_payload))
        pfile.write_text(new_html, encoding="utf-8")
        item["size_mb"] = round(pfile.stat().st_size / (1024.0 * 1024.0), 2)
        print(f"  retemplate {pfile.name} ({item['size_mb']:.2f} MB) OK", flush=True)

    idx_path.write_text(index_tpl.replace("__DATA_JSON__", _safe_json_embed(index_payload)), encoding="utf-8")
    print(f"RETEMPLATE DONE parts={len(index_payload.get('items', []))} time={time.perf_counter() - t0:.2f}s")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="生成扩口测量修正数据与三维模型离线可视化")
    parser.add_argument("parts", nargs="*", help="可选指定管件名称，留空处理全部 7 个")
    parser.add_argument("--out", default=str(DEFAULT_OUT_ROOT), help="输出根目录")
    parser.add_argument("--retemplate", action="store_true", help="仅用最新模板重渲染现有 HTML（保留已生成 STEP 与测量数据）")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    out_root = Path(args.out)
    viewer_dir = out_root / "viewer"
    viewer_tpl = VIEWER_TEMPLATE.read_text(encoding="utf-8")
    index_tpl = INDEX_TEMPLATE.read_text(encoding="utf-8")
    if args.retemplate:
        _write_launchers(viewer_dir)
        return _retemplate_existing(viewer_dir, viewer_tpl, index_tpl)

    assets_dir = viewer_dir / "assets"
    step_dir = viewer_dir / "step"
    assets_dir.mkdir(parents=True, exist_ok=True)
    step_dir.mkdir(parents=True, exist_ok=True)

    if not ASSET_BUNDLE.is_file():
        raise FileNotFoundError(f"缺少 Three.js 离线包：{ASSET_BUNDLE}")
    shutil.copy2(ASSET_BUNDLE, assets_dir / "three_bundle.min.js")
    _write_launchers(viewer_dir)

    all_parts = sorted({p.name.split("_alg")[0] for p in B.CACHE.glob("*_alg*_measured.json")})
    if args.parts:
        wanted = set(args.parts)
        all_parts = [p for p in all_parts if p in wanted]

    t_all = time.perf_counter()
    summary_records = []
    index_items = []
    failures = []

    for part in all_parts:
        algs = sorted({
            p.name.split("_alg")[1].split("_")[0]
            for p in B.CACHE.glob(f"{part}_alg*_measured.json")
        })
        algs = [a for a in algs if (part, a) not in SKIP_GROUPS]
        if not algs:
            continue

        print(f"=== {part} 算法 {algs} ===", flush=True)
        alg_map = {}
        for alg in algs:
            try:
                g = _process_one_group(part, alg, step_dir)
                alg_map[alg] = g
                rec = {
                    "part": part,
                    "alg": alg,
                    "ok": True,
                    **g["meta"],
                    **g["cad"],
                    "seconds": g["seconds"],
                }
                summary_records.append(rec)
                print(
                    f"  [{part}/{alg}] OK Ls={g['meta']['large_end_straight_mm']:.3f}({g['meta']['large_end_straight_source']}) "
                    f"eff={g['meta']['cavity_length_mm']:.2f} short={g['meta']['short_length_mm']:.2f} "
                    f"wall={g['meta']['wall_summary']} k={g['cad']['long_knots']}/m{g['cad']['long_max_mult']} ({g['seconds']:.2f}s)",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                err_rec = {"part": part, "alg": alg, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
                summary_records.append(err_rec)
                failures.append(err_rec)

        if not alg_map:
            continue

        default_alg = "C" if "C" in alg_map else next(iter(alg_map.keys()))
        part_payload = {
            "part": part,
            "default_alg": default_alg,
            "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "failure_reasons": ALG_FAILURE_REASONS.get(part, {}),
            "algorithms": alg_map,
        }
        part_html = viewer_tpl.replace("__DATA_JSON__", _safe_json_embed(part_payload))
        part_path = viewer_dir / f"{part}.html"
        part_path.write_text(part_html, encoding="utf-8")
        size_mb = round(part_path.stat().st_size / (1024.0 * 1024.0), 2)

        # 总览页精简索引记录
        idx_algs = {}
        for k, g in alg_map.items():
            idx_algs[k] = {
                "meta": g["meta"],
                "cad": g["cad"],
                "step_files": g["step_files"],
            }
        rep = alg_map[default_alg]
        index_items.append({
            "name": part,
            "href": f"{part}.html",
            "size_mb": size_mb,
            "default_alg": default_alg,
            "failure_reasons": ALG_FAILURE_REASONS.get(part, {}),
            "algorithms": idx_algs,
            "wall_summary": rep["meta"]["wall_summary"],
        })

    built_at = time.strftime("%Y-%m-%d %H:%M:%S")
    index_payload = {
        "built_at": built_at,
        "total_parts": len(index_items),
        "total_groups": len(summary_records),
        "passed_groups": len([x for x in summary_records if x.get("ok")]),
        "failed_groups": len(failures),
        "items": index_items,
    }
    (viewer_dir / "index.html").write_text(
        index_tpl.replace("__DATA_JSON__", _safe_json_embed(index_payload)),
        encoding="utf-8",
    )

    step_count = len(list(step_dir.glob("*.step")))
    summary = {
        "generated_at": built_at,
        "output_root": str(out_root),
        "total_groups": len(summary_records),
        "passed_groups": len([x for x in summary_records if x.get("ok")]),
        "failed_groups": len(failures),
        "step_file_count": step_count,
        "seconds": round(time.perf_counter() - t_all, 2),
        "records": summary_records,
        "failures": failures,
    }
    (out_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# 扩口测量修正数据与三维模型可视化构建汇总",
        "",
        f"- 生成时间：{built_at}",
        f"- 入口文件：`{viewer_dir / 'open_viewer.cmd'}` / `{viewer_dir / 'index.html'}`",
        "- 口径：剔除大端直段 `Ls` + 外径周长保形平滑（≤0.03 mm）+ 系统内置 `analyze_uploaded_wall()` 壁厚平台规整；芯轴 3 面全局 $C^2$（`mult=1`）；长芯轴小端延伸段交界强制 4 mm 光滑圆角过渡；腔体 4 面双半 NURBS",
        f"- 合计：{summary['total_groups']} 组，通过 {summary['passed_groups']} 组，失败 {summary['failed_groups']} 组，STEP 文件 {step_count} 个，用时 {summary['seconds']}s",
        "",
        "| 件号 | 算法 | 原长 | 大端直段 Ls | 有效长 | 短芯轴 | 壁厚平台分段 | 长芯轴节点/重数 | 体检 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for rec in summary_records:
        if not rec.get("ok"):
            md.append(f"| {rec['part']} | {rec['alg']} | - | - | - | - | - | - | FAIL: {rec.get('error')} |")
            continue
        md.append(
            f"| {rec['part']} | {rec['alg']} | {rec['source_length_mm']:.2f} | "
            f"{rec['large_end_straight_mm']:.2f} ({rec['large_end_straight_source']}) | "
            f"{rec['cavity_length_mm']:.2f} | {rec['short_length_mm']:.2f} | "
            f"{rec['wall_summary']} | {rec['long_knots']}/{rec['long_max_mult']} | OK |"
        )
    (out_root / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nDONE total={summary['total_groups']} ok={summary['passed_groups']} fail={summary['failed_groups']} steps={step_count} time={summary['seconds']}s")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
