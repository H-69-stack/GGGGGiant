# -*- coding: utf-8 -*-
"""为全部 7 根捷安特管件批量生成「压扁后沿中心线压弯（100% 弯度）」离线三维与法向切片可视化套包。

输出目录：bending_flatten_viewer_out/
  - 清单.json
  - 汇总核验总图_7管件压扁后压弯.png
  - viewer/
      - index.html
      - open_viewer.cmd / open_viewer.py
      - assets/three_bundle.min.js
      - <part>.html（7 个单件交互详情页，含 2 档压扁段长度一键切换）
      - png/<part>_bend_fl<int>mm.png（14 张高清三栏核验图）
      - step/<part>_压扁压弯_fl<int>mm.step（14 个原生 3 面压扁压弯 STEP）
      - step/<part>_压扁压弯+原管件_fl<int>mm.step（14 个双实体对比 STEP）

用法：
    & 'D:\\python\\envs\\occ\\Scripts\\python.exe' tools/build_bending_flatten_viewer.py
"""
from __future__ import annotations

from array import array
from base64 import b64encode
import gzip
import html as html_lib
import json
import os
from pathlib import Path
import pickle
import shutil
import sqlite3
import sys
import tempfile
import time
import zlib

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'backend'))

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from core.common.solid_geometry import step_bytes
from core.entity import checks as entity_checks, giant_adapter
from core.pp.tube.brep_sections import read_shape
from core.rfm.bending_centerline import extract_step_true_centerline
from core.rfm.processors import (
    BendingProcessor,
    FlatteningProcessor,
    _canonical_xoy_alignment,
    _section_outline_in_canonical,
    canonicalize_centerline_xoy,
    ellipse_perimeter,
    flattening_defaults_for_rows,
    identify_small_end_side,
    perimeter_series,
    press_frame,
    press_vector,
    transport_frames,
)
from core.rfm.quality import inspect_solid

plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
plt.rcParams['axes.unicode_minus'] = False

CACHE_DIR = REPO / 'part_viewer_out_v2' / '_cache'
ASSET_SRC = REPO / 'part_viewer_out_v2' / 'viewer' / 'assets' / 'three_bundle.min.js'
TUBE_DB = Path(r'D:\GiantTubeApp\backend\database\pp\tube_analysis.db')

OUT_ROOT = REPO / 'bending_flatten_viewer_out'
VIEWER_DIR = OUT_ROOT / 'viewer'
STEP_DIR = VIEWER_DIR / 'step'
PNG_DIR = VIEWER_DIR / 'png'
ASSET_DIR = VIEWER_DIR / 'assets'

PARTS = [
    'H0A2Z3-DT',
    'H0A3Z2-DT',
    '24TK_1442-1',
    '24TK_2052-2',
    '24TK_1324-1',
    '24TK_1324-2',
    '24TK_1324-31',
]
DB_PREFERRED = {
    'H0A2Z3-DT': 2,
    '24TK_2052-2': 4,
}


def log(msg: str) -> None:
    print(msg, flush=True)


def load_part_data(part: str) -> dict:
    canonical_stp = CACHE_DIR / f'{part}_canonical.stp'
    if not canonical_stp.is_file():
        raise FileNotFoundError(f'缺少标准系原管件 STEP：{canonical_stp}')
    raw_shape = read_shape(canonical_stp)

    try:
        true_cl = extract_step_true_centerline(str(canonical_stp))
        cl_source = 'step_extracted'
    except Exception as exc:  # noqa: BLE001
        true_cl = None
        cl_source = f'sections_fallback({exc})'

    loaded_from_db = False
    source_label = ''
    smooth_perimeter = True
    end_straight_segments = None
    rows = None
    secs = None

    if part in DB_PREFERRED and TUBE_DB.is_file():
        tid = DB_PREFERRED[part]
        conn = sqlite3.connect(f'file:///{TUBE_DB.as_posix()}?mode=ro', uri=True)
        try:
            row = conn.cursor().execute(
                'SELECT id, file_name, analysis_payload FROM tube_analysis WHERE id=?',
                (tid,),
            ).fetchone()
        finally:
            conn.close()
        if row and row[2]:
            raw = row[2]
            payload = pickle.loads(raw) if raw[0] == 0x80 else pickle.loads(zlib.decompress(raw))
            sp = payload.get('saved_process_data') or {}
            db_rows = sp.get('centerline_perimeter_data') or []
            db_secs = payload.get('sections_full') or []
            if len(db_rows) >= 2 and len(db_secs) >= 2:
                rows = db_rows
                secs = db_secs
                end_straight_segments = payload.get('end_straight_segments')
                smooth_perimeter = False
                source_label = f'主程序数据库 QA 修正后（tube #{tid}）'
                loaded_from_db = True

    if not loaded_from_db:
        alg = 'C'
        jpath = CACHE_DIR / f'{part}_alg{alg}_measured.json'
        if not jpath.is_file():
            for fb in ('B', 'A'):
                cand = CACHE_DIR / f'{part}_alg{fb}_measured.json'
                if cand.is_file():
                    jpath = cand
                    alg = fb
                    break
        data = json.loads(jpath.read_text(encoding='utf-8'))
        secs = data.get('sections_full') or []
        rows = giant_adapter.build_rows(secs)
        end_straight_segments = data.get('end_straight_segments')
        smooth_perimeter = True
        source_label = f'离线测量缓存 alg{alg}（平滑）'

    return {
        'part': part,
        'rows': rows,
        'secs': secs,
        'end_straight_segments': end_straight_segments,
        'smooth_perimeter': smooth_perimeter,
        'source_label': source_label,
        'raw_shape': raw_shape,
        'true_cl': true_cl,
        'cl_source': cl_source,
    }


def extract_canonical_outlines(secs: list, rows: list, n_samples: int = 45, n_pts: int = 64) -> list[dict]:
    _rows, s_arr, p_arr = perimeter_series(rows)
    small_end = identify_small_end_side(s_arr, p_arr)
    ordered = sorted(
        [(float(sec.get('cumulative_length', i)), i, sec) for i, sec in enumerate(secs) if isinstance(sec, dict)],
        key=lambda t: (t[0], t[1]),
    )
    pts = []
    for _k, _i, sec in ordered:
        try:
            p = np.asarray(sec.get('position'), float)
            if p.shape == (3,) and np.all(np.isfinite(p)):
                pts.append(p)
        except (TypeError, ValueError):
            continue
    if len(pts) < 2:
        return []
    _aligned, origin, basis = _canonical_xoy_alignment(np.asarray(pts, float), small_end=small_end)
    s_max = float(s_arr[-1])
    valid_items = []
    for key, _i, sec in ordered:
        status = str(sec.get('measurement_status') or '')
        if status in ('extrapolated', 'rejected'):
            continue
        out = _section_outline_in_canonical(sec, origin, basis)
        if out is None or len(out) < 8:
            continue
        x_small = (s_max - key) if small_end == 'end' else (key - float(s_arr[0]))
        yz = out[:, 1:3]
        ctr = np.array([
            0.5 * (float(yz[:, 0].min()) + float(yz[:, 0].max())),
            0.5 * (float(yz[:, 1].min()) + float(yz[:, 1].max())),
        ])
        yz_c = yz - ctr
        idx_sel = np.linspace(0, len(yz_c) - 1, n_pts, dtype=int)
        valid_items.append((float(x_small), np.round(yz_c[idx_sel], 2).tolist()))
    valid_items.sort(key=lambda t: t[0])
    if len(valid_items) <= n_samples:
        chosen = valid_items
    else:
        idxs = np.unique(np.round(np.linspace(0, len(valid_items) - 1, n_samples)).astype(int))
        chosen = [valid_items[int(i)] for i in idxs]
    return [{'x': round(xv, 2), 'pts': ring} for xv, ring in chosen]


def choose_two_fl_presets(info0: dict) -> list[dict]:
    eff_len = float(info0['effective_length_mm'])
    flare = float(info0.get('detected_flare_length_mm') or 0.0)
    rec_flare = float(info0.get('recommended_flare_flattening_mm') or 0.0)
    if flare > 0.0 and rec_flare > 0.0:
        rec_fl = min(eff_len, rec_flare)
        rec_label = f'智能推荐扩口包络 {rec_fl:.0f} mm'
    else:
        rec_fl = min(eff_len, 150.0)
        rec_label = f'智能推荐默认 {rec_fl:.0f} mm'

    std_fl = 125.0 if eff_len < 520.0 else 200.0
    if abs(std_fl - rec_fl) < 10.0:
        std_fl = 150.0 if std_fl >= 180.0 else 220.0
    std_fl = min(eff_len, std_fl)
    std_label = f'标准对比档 {std_fl:.0f} mm'

    return [
        {'id': 'rec', 'fl': round(float(rec_fl), 2), 'label': rec_label, 'is_default': True},
        {'id': 'std', 'fl': round(float(std_fl), 2), 'label': std_label, 'is_default': False},
    ]


def mesh_solid_packed(shape, deflection: float = 0.14, angular: float = 0.35) -> dict:
    BRepMesh_IncrementalMesh(shape, deflection, False, angular, True)
    positions, indices = array('f'), array('I')
    base = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None:
            trsf = loc.Transformation()
            rev = face.Orientation() == TopAbs_REVERSED
            for i in range(1, tri.NbNodes() + 1):
                p = tri.Node(i).Transformed(trsf)
                positions.extend((p.X(), p.Y(), p.Z()))
            for i in range(1, tri.NbTriangles() + 1):
                a, b, c = tri.Triangle(i).Get()
                if rev:
                    b, c = c, b
                indices.extend((base + a - 1, base + b - 1, base + c - 1))
            base += tri.NbNodes()
        exp.Next()
    if not indices:
        raise RuntimeError('实体三角化失败：无有效面片')
    payload = positions.tobytes() + indices.tobytes()
    return {
        'mesh': b64encode(gzip.compress(payload, 5, mtime=0)).decode('ascii'),
        'verts': len(positions) // 3,
        'tris': len(indices) // 3,
    }


def make_compound_step_bytes(shape_a, shape_b) -> bytes:
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    builder.Add(comp, shape_a)
    builder.Add(comp, shape_b)
    writer = STEPControl_Writer()
    writer.Transfer(comp, STEPControl_AsIs)
    with tempfile.NamedTemporaryFile(suffix='.step', delete=False) as tf:
        tmp_path = tf.name
    try:
        status = writer.Write(tmp_path)
        if status != IFSelect_RetDone:
            raise RuntimeError(f'双实体 STEP 写入失败：status={status}')
        return Path(tmp_path).read_bytes()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def slice_normal_to_centerline(shape, pt: np.ndarray, normal: np.ndarray, u_vec: np.ndarray, v_vec: np.ndarray, max_dist: float = 120.0):
    """用过 pt、法向为 normal 的平面切取真实压弯实体截面，返回 (major_mm, minor_mm, perimeter_mm)。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    n_u = normal / max(1e-12, float(np.linalg.norm(normal)))
    plane = gp_Pln(gp_Pnt(float(pt[0]), float(pt[1]), float(pt[2])), gp_Dir(float(n_u[0]), float(n_u[1]), float(n_u[2])))
    sec = BRepAlgoAPI_Section(shape, plane, False)
    sec.ComputePCurveOn1(True)
    sec.Approximation(True)
    sec.Build()
    if not sec.IsDone():
        return None
    s_shape = sec.Shape()

    pts_local = []
    perim = 0.0
    exp = TopExp_Explorer(s_shape, TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge_s(exp.Current())
        crv = BRepAdaptor_Curve(edge)
        u0, u1 = crv.FirstParameter(), crv.LastParameter()
        mid = crv.Value(0.5 * (u0 + u1))
        mid_arr = np.array([mid.X(), mid.Y(), mid.Z()], dtype=float)
        if float(np.linalg.norm(mid_arr - pt)) <= max_dist:
            gp_l = GProp_GProps()
            BRepGProp.LinearProperties_s(edge, gp_l)
            perim += float(gp_l.Mass())
            for k in range(33):
                p = crv.Value(u0 + (u1 - u0) * k / 32.0)
                d = np.array([p.X(), p.Y(), p.Z()], dtype=float) - pt
                pts_local.append((float(np.dot(d, u_vec)), float(np.dot(d, v_vec))))
        exp.Next()

    if len(pts_local) < 8 or perim <= 1e-3:
        return None
    arr = np.asarray(pts_local, float)
    du = float(arr[:, 0].max() - arr[:, 0].min())
    dv = float(arr[:, 1].max() - arr[:, 1].min())
    return du, dv, float(perim)


def plot_single_row(axes_row, part: str, fl: float, info: dict, slice_data: dict, geom: dict, *, show_title: bool = True) -> None:
    ax1, ax2, ax3 = axes_row
    palette = {'major': '#1b7a5a', 'minor': '#c24e2d', 'dp': '#3b5bdb', 'cap': '#d6336c', 'raw': '#2563eb'}
    title_prefix = f'{part}（压扁段 {fl:.0f} mm）'

    # 左栏：xOy 弯曲平面俯视包络与中心线
    cl_gen = np.asarray(geom['cl_gen'], float)
    cl_raw = np.asarray(geom['cl_raw'], float)
    env_up = np.asarray(geom['env_up'], float)
    env_lo = np.asarray(geom['env_lo'], float)
    j_pt_a = np.asarray(geom['junc_seg'][0], float)
    j_pt_b = np.asarray(geom['junc_seg'][1], float)

    ax1.fill(
        np.r_[env_up[:, 0], env_lo[::-1, 0]],
        np.r_[env_up[:, 1], env_lo[::-1, 1]],
        color='#fde68a', alpha=0.35, label='压弯外轮廓包络',
    )
    ax1.plot(env_up[:, 0], env_up[:, 1], color='#d97706', lw=1.7)
    ax1.plot(env_lo[:, 0], env_lo[:, 1], color='#d97706', lw=1.7)
    ax1.plot(cl_raw[:, 0], cl_raw[:, 1], color=palette['raw'], ls='-.', lw=1.1, alpha=0.8, label='原中心线')
    ax1.plot(cl_gen[:, 0], cl_gen[:, 1], color='#0f172a', ls='--', lw=1.3, label='拟合中心线')
    ax1.plot([j_pt_a[0], j_pt_b[0]], [j_pt_a[1], j_pt_b[1]], color='#dc2626', lw=2.0, label=f"交界 s0={slice_data['x0']:.0f}")
    ax1.set_ylabel('Y 坐标 (mm)', fontsize=9)
    ax1.set_xlabel('X 坐标 (mm)', fontsize=8.5)
    ax1.grid(True, ls=':', alpha=0.5)
    ax1.legend(loc='upper left', fontsize=7.0, frameon=True)
    ax1.text(
        0.98, 0.08,
        f"最大拱高 {geom['max_y']:.1f} mm · 末角 {geom['end_angle_deg']:+.1f}°",
        transform=ax1.transAxes, ha='right', va='bottom', fontsize=7.5,
        bbox=dict(boxstyle='round,pad=0.22', facecolor='#fffbeb', edgecolor='#d97706', alpha=0.92),
    )

    # 中栏：沿中心线弧长 s 展开的实测法向长短轴型线
    ss = np.asarray(slice_data['xs'], float)
    maj = np.asarray(slice_data['major'], float)
    mnr = np.asarray(slice_data['minor'], float)
    s0 = float(slice_data['x0'])

    ax2.plot(ss, maj / 2.0, color=palette['major'], lw=2.0, label='长轴 +A/2')
    ax2.plot(ss, -maj / 2.0, color=palette['major'], lw=2.0)
    ax2.plot(ss, mnr / 2.0, color=palette['minor'], lw=1.9, ls='--', label='短轴 +B/2')
    ax2.plot(ss, -mnr / 2.0, color=palette['minor'], lw=1.9, ls='--')
    ax2.axvline(s0, color='#6c757d', ls=':', lw=1.1, label=f's0={s0:.0f}')
    ax2.set_ylabel('法向半轴 (mm)', fontsize=9)
    ax2.set_xlabel('中心线弧长 s (mm)', fontsize=8.5)
    ax2.grid(True, ls=':', alpha=0.5)
    ax2.legend(loc='lower left', fontsize=7.2, frameon=True)
    tag = '自动放宽' if info['major_axis_raised_for_minor'] else '≤+4达标'
    ax2.text(
        0.02, 0.96,
        f"A={info['default_major_axis_mm']:.2f}(+{info['major_axis_gain_mm']:.2f},{tag})  d0={info['start_circle_diameter_mm']:.2f}→B={info['default_minor_axis_mm']:.2f}",
        transform=ax2.transAxes, ha='left', va='top', fontsize=7.1,
        bbox=dict(boxstyle='round,pad=0.22', facecolor='#effaf5', edgecolor=palette['major'], alpha=0.92),
    )

    # 右栏：沿中心线弧长 s 的实测法向周长增量 ΔP(s)
    dp = np.asarray(slice_data['dp'], float)
    ax3.plot(ss, dp, color=palette['dp'], lw=2.0, label='法向切片 ΔP = P_STEP - P_db')
    ax3.axhline(2.0, color='#2b8a3e', ls='--', lw=1.1, label='基准下限 +2.0 mm')
    ax3.axhline(10.0, color=palette['cap'], ls='--', lw=1.2, label='上限红线 +10.0 mm')
    ax3.axvline(s0, color='#6c757d', ls=':', lw=1.0)
    ax3.set_ylim(0.0, max(11.5, float(dp.max()) + 1.5))
    ax3.set_ylabel('周长增量 ΔP (mm)', fontsize=9)
    ax3.set_xlabel('中心线弧长 s (mm)', fontsize=8.5)
    ax3.grid(True, ls=':', alpha=0.5)
    ax3.legend(loc='upper left', fontsize=7.2, frameon=True)
    ax3.text(
        0.98, 0.08,
        f"实测范围: [{dp.min():.2f}, {dp.max():.2f}] mm",
        transform=ax3.transAxes, ha='right', va='bottom', fontsize=7.6,
        bbox=dict(boxstyle='round,pad=0.22', facecolor='#eef2ff', edgecolor=palette['dp'], alpha=0.92),
    )

    if show_title:
        ax1.set_title(f'{title_prefix}\nxOy 弯曲平面俯视包络与中心线', fontsize=10, fontweight='bold')
        ax2.set_title(f'{title_prefix}\n沿弧长实测法向长短轴型线（STEP 切片）', fontsize=10, fontweight='bold')
        ax3.set_title(f'{title_prefix}\n沿弧长法向周长增量 ΔP(s)', fontsize=10, fontweight='bold')
    else:
        ax1.set_title(f'{title_prefix} — xOy 弯曲包络', fontsize=9.5, fontweight='bold')
        ax2.set_title(f'{title_prefix} — 法向长短轴型线', fontsize=9.5, fontweight='bold')
        ax3.set_title(f'{title_prefix} — 法向 ΔP(s)', fontsize=9.5, fontweight='bold')


def save_single_png(out_path: Path, part: str, fl: float, info: dict, slice_data: dict, geom: dict) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(15.4, 4.3), dpi=160)
    plot_single_row(axes, part, fl, info, slice_data, geom, show_title=True)
    fig.suptitle(f'{part} 压扁后沿中心线压弯（100% 弯度）— OCCT 法向平面切片核验（压扁段 {fl:.0f} mm）', fontsize=12.5, fontweight='bold', y=0.99)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(out_path, dpi=160, bbox_inches='tight')
    plt.close(fig)


def save_summary_png(out_path: Path, summary_cases: list[dict]) -> None:
    n = len(summary_cases)
    fig, axes = plt.subplots(n, 3, figsize=(15.8, 3.3 * n + 0.9), dpi=135)
    if n == 1:
        axes = np.array([axes])
    for i, item in enumerate(summary_cases):
        plot_single_row(axes[i], item['part'], item['fl'], item['info'], item['slice'], item['geom'], show_title=False)
    fig.suptitle('全部 7 根捷安特管件 · 压扁后沿中心线压弯（默认档 · 100% 弯度）OCCT 核验总览', fontsize=15, fontweight='bold', y=0.994)
    fig.tight_layout(rect=(0, 0, 1, 0.985))
    fig.savefig(out_path, dpi=135, bbox_inches='tight')
    plt.close(fig)


def run_one_preset(pdata: dict, preset: dict) -> dict:
    part = pdata['part']
    fl = float(preset['fl'])
    fl_tag = int(round(fl))

    info = flattening_defaults_for_rows(
        pdata['secs'],
        pdata['rows'],
        2.0,
        smooth_perimeter=pdata['smooth_perimeter'],
        exclude_large_end_straight=False,
        end_straight_segments=pdata['end_straight_segments'],
        flattening_length=fl,
    )
    if not info.get('valid'):
        raise RuntimeError(f'{part} (fl={fl}) 校验未通过：{info.get("warning")}')

    # 1) 参考直管压扁实体
    flat = FlatteningProcessor()
    flat.set_sections(pdata['secs'])
    flat.set_session_data([s['position'] for s in pdata['secs']], pdata['rows'])
    flat.end_straight_segments = pdata['end_straight_segments']
    flat.exclude_large_end_straight = False
    flat.canonical_align = True
    flat.smooth_perimeter = pdata['smooth_perimeter']
    flat.total_length = float(info['effective_length_mm'])
    flat.flattening_length = fl
    flat.num_sections = 200
    flat.perimeter_offset_mm = 2.0
    flat.flattening_ratio = None
    f_grid, f_dims = flat.canonical_section_dimensions()
    flat_mesh = mesh_solid_packed(flat.generate_model() and flat.shape, deflection=0.16, angular=0.40) if preset['is_default'] else None

    # 2) 压扁后沿中心线压弯（100% 弯度）
    bend = BendingProcessor()
    bend.set_sections(pdata['secs'])
    bend.set_session_data([s['position'] for s in pdata['secs']], pdata['rows'])
    bend.end_straight_segments = pdata['end_straight_segments']
    bend.true_centerline = pdata['true_cl']
    bend.exclude_large_end_straight = False
    bend.canonical_align = True
    bend.smooth_perimeter = pdata['smooth_perimeter']
    bend.bending_reference_mode = 'centerline'
    bend.smooth_large_end_isocline = True
    bend.trim_non_monotonic_bend = False
    bend.flattening_executed = True
    bend.flattening_length = fl
    bend.num_sections = 200
    bend.perimeter_offset_mm = 2.0
    bend.flattening_ratio = None
    bend.bend_percent = 100
    bend.generate_model()

    shape = bend.shape
    if not BRepCheck_Analyzer(shape).IsValid():
        raise RuntimeError(f'{part} (fl={fl}) 压弯实体未通过 BRepCheck_Analyzer')
    rec = entity_checks.inspect_shape(shape)
    if rec.faces != 3 or rec.solids != 1 or rec.free_edges != 0:
        raise RuntimeError(f'{part} (fl={fl}) 拓扑异常：faces={rec.faces}, solids={rec.solids}, free={rec.free_edges}')
    q = inspect_solid(shape)

    # 核对压弯生成轴与前一道压扁轴的一致性
    b_grid = np.asarray(bend.generated_stations, float)
    b_dims = np.asarray(bend.generated_axes, float)
    f_end_a, f_end_b = float(2.0 * f_dims[-1, 0]), float(2.0 * f_dims[-1, 1])
    b_end_a, b_end_b = float(2.0 * b_dims[-1, 0]), float(2.0 * b_dims[-1, 1])
    end_diff_mm = max(abs(b_end_a - f_end_a), abs(b_end_b - f_end_b))

    # 导出单实体压弯 STEP 与双实体对比 STEP
    bend_step_name = f'{part}_压扁压弯_fl{fl_tag}mm.step'
    combo_step_name = f'{part}_压扁压弯+原管件_fl{fl_tag}mm.step'
    bend_bytes = step_bytes(shape)
    (STEP_DIR / bend_step_name).write_bytes(bend_bytes)
    combo_bytes = make_compound_step_bytes(shape, pdata['raw_shape'])
    (STEP_DIR / combo_step_name).write_bytes(combo_bytes)

    # 沿 bend.generated_centerline 取 ~115 个站位做法向平面切片核验
    cl_gen = np.asarray(bend.generated_centerline, float)
    frames = transport_frames(cl_gen)
    normals = np.asarray([fr[0] for fr in frames], float)
    horizontal, vertical = press_frame(normals, press_vector(bend.press_axis), np.array([0., 0., 1.]))
    total_len = float(b_grid[-1])
    x0 = float(total_len - fl)

    _, per_db_grid, *_ = flat._ordered_perimeter_from_small_end()
    # 原中心线（标准系）
    if pdata['true_cl'] is not None:
        cl_raw = canonicalize_centerline_xoy(pdata['true_cl'], small_end='start')
    else:
        cl_raw = canonicalize_centerline_xoy([s['position'] for s in pdata['secs']], small_end='start')

    # 计算 xOy 弯曲平面包络（y 方向半宽：major_axis=='y' 时取 horizontal 分量，否则 vertical 分量）
    y_half = np.array([
        float(a) if info['major_axis'] == 'y' else float(b)
        for a, b in b_dims
    ], dtype=float)
    inplane_n = np.column_stack([-normals[:, 1], normals[:, 0], np.zeros(len(normals), dtype=float)])
    inplane_len = np.maximum(np.linalg.norm(inplane_n, axis=1, keepdims=True), 1e-12)
    inplane_n /= inplane_len
    env_up = cl_gen + y_half[:, None] * inplane_n
    env_lo = cl_gen - y_half[:, None] * inplane_n
    idx_junc = int(np.argmin(np.abs(b_grid - x0)))
    junc_seg = [env_up[idx_junc, :2].round(2).tolist(), env_lo[idx_junc, :2].round(2).tolist()]
    max_y = float(np.max(np.abs(cl_gen[:, 1])))
    end_ang = float(np.degrees(np.arctan2(cl_gen[-1, 1] - cl_gen[-2, 1], cl_gen[-1, 0] - cl_gen[-2, 0])))

    geom = {
        'cl_gen': np.round(cl_gen[:, :2], 2).tolist(),
        'cl_raw': np.round(cl_raw[:, :2], 2).tolist(),
        'env_up': np.round(env_up[:, :2], 2).tolist(),
        'env_lo': np.round(env_lo[:, :2], 2).tolist(),
        'junc_seg': junc_seg,
        'max_y': round(max_y, 2),
        'end_angle_deg': round(end_ang, 2),
    }

    with tempfile.TemporaryDirectory() as td:
        stp = Path(td) / bend_step_name
        stp.write_bytes(bend_bytes)
        reread = read_shape(stp)
        idxs_c = np.linspace(1, max(1, idx_junc - 1), 30)
        idxs_j = np.linspace(max(0, idx_junc - 8), min(len(b_grid) - 1, idx_junc + 8), 15)
        idxs_f = np.linspace(idx_junc, len(b_grid) - 2, 65)
        idxs = np.unique(np.round(np.r_[0, idxs_c, idxs_j, idxs_f, len(b_grid) - 1]).astype(int))

        ss_ok, maj_l, mnr_l, p_l, db_l = [], [], [], [], []
        c_ok, n_ok, u_ok, v_ok = [], [], [], []
        for idx_s in idxs:
            sv = float(b_grid[idx_s])
            pt = cl_gen[idx_s]
            n_vec = normals[idx_s]
            u_vec = horizontal[idx_s]
            v_vec = np.cross(n_vec, u_vec)
            res = slice_normal_to_centerline(reread, pt, n_vec, u_vec, v_vec)
            if res is None:
                continue
            du, dv, pv = res
            ma, mn = du, dv  # horizontal 恒沿压扁长轴方向
            pdb = float(np.interp(sv, f_grid, per_db_grid))
            ss_ok.append(round(sv, 2))
            maj_l.append(round(float(ma), 3))
            mnr_l.append(round(float(mn), 3))
            p_l.append(round(float(pv), 3))
            db_l.append(round(pdb, 3))
            c_ok.append(np.round(pt, 2).tolist())
            n_ok.append(np.round(n_vec, 4).tolist())
            u_ok.append(np.round(u_vec, 4).tolist())
            v_ok.append(np.round(v_vec, 4).tolist())

    ss_arr = np.asarray(ss_ok, float)
    maj_arr = np.asarray(maj_l, float)
    mnr_arr = np.asarray(mnr_l, float)
    p_arr = np.asarray(p_l, float)
    db_arr = np.asarray(db_l, float)
    dp_arr = p_arr - db_arr
    mask_c = ss_arr <= x0 - 0.5
    ovality_c = float(np.max(np.abs(maj_arr[mask_c] - mnr_arr[mask_c]))) if np.any(mask_c) else 0.0

    slice_data = {
        'x0': round(x0, 2),
        'total': round(total_len, 2),
        'xs': ss_ok,
        'major': maj_l,
        'minor': mnr_l,
        'perim': p_l,
        'db_perim': db_l,
        'dp': [round(float(v), 3) for v in dp_arr.tolist()],
        'dp_min': round(float(dp_arr.min()), 3),
        'dp_max': round(float(dp_arr.max()), 3),
        'ovality_c': round(ovality_c, 4),
        'centers': c_ok,
        'u_vecs': u_ok,
        'v_vecs': v_ok,
    }

    png_name = f'{part}_bend_fl{fl_tag}mm.png'
    save_single_png(PNG_DIR / png_name, part, fl, info, slice_data, geom)

    bend_mesh = mesh_solid_packed(shape, deflection=0.14, angular=0.35)

    info_clean = {
        'effective_length_mm': round(float(info['effective_length_mm']), 2),
        'detected_flare_length_mm': round(float(info.get('detected_flare_length_mm') or 0.0), 1),
        'recommended_flare_flattening_mm': round(float(info.get('recommended_flare_flattening_mm') or 0.0), 1),
        'major_axis': info['major_axis'],
        'press_axis': info['press_axis'],
        'raw_major_axis_mm': round(float(info['raw_major_axis_mm']), 2),
        'raw_minor_axis_mm': round(float(info['raw_minor_axis_mm']), 2),
        'default_major_axis_mm': round(b_end_a, 2),
        'default_minor_axis_mm': round(b_end_b, 2),
        'flat_end_major_mm': round(f_end_a, 2),
        'flat_end_minor_mm': round(f_end_b, 2),
        'end_diff_vs_flat_mm': round(end_diff_mm, 4),
        'major_axis_gain_mm': round(float(info['major_axis_gain_mm']), 2),
        'major_axis_raised_for_minor': bool(info['major_axis_raised_for_minor']),
        'start_circle_diameter_mm': round(float(info['start_circle_diameter_mm']), 2),
        'default_k': round(float(info['default_k']), 3),
        'max_y_mm': round(max_y, 2),
        'end_angle_deg': round(end_ang, 2),
        'iso_warning': str((bend.isocline_fix_report or {}).get('warning') or ''),
        'bend_warning': str(bend.bend_warning or ''),
    }

    log(
        f"  [{part} | {preset['id']} fl={fl_tag}] maxY={max_y:5.1f} ang={end_ang:+5.1f}° | "
        f"flat=({f_end_a:.2f}x{f_end_b:.2f}) bend=({b_end_a:.2f}x{b_end_b:.2f}) diff={end_diff_mm:.4f} | "
        f"ΔP=[{slice_data['dp_min']:.2f}, {slice_data['dp_max']:.2f}] oval={ovality_c:.3f} "
        f"faces={rec.faces} vol={rec.volume_mm3:,.0f} q={q['status']}"
    )

    return {
        'id': preset['id'],
        'label': preset['label'],
        'is_default': preset['is_default'],
        'fl': round(fl, 2),
        'png': f'png/{png_name}',
        'bend_step': f'step/{bend_step_name}',
        'combo_step': f'step/{combo_step_name}',
        'bend_step_mb': round(len(bend_bytes) / (1024 * 1024), 2),
        'combo_step_mb': round(len(combo_bytes) / (1024 * 1024), 2),
        'info': info_clean,
        'geom': geom,
        'slice': slice_data,
        'entity': {
            'faces': rec.faces,
            'solids': rec.solids,
            'free_edges': rec.free_edges,
            'parting_edges': rec.parting_edges,
            'valid': bool(rec.valid),
            'volume_mm3': round(float(rec.volume_mm3), 1),
            'quality': q['status'],
        },
        'bend_mesh': bend_mesh,
        'flat_mesh': flat_mesh,
    }


def write_open_viewer_scripts() -> None:
    open_py = '''# -*- coding: utf-8 -*-
"""本地 HTTP 静态服务器，支持离线浏览压扁后压弯三维可视化并下载 STEP 文件。"""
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
print(" 捷安特管件 · 压扁后沿中心线压弯 — 三维与切片型线可视化")
print(" 访问地址: " + url)
print(" 关闭此窗口即可停止服务。")
print("=" * 68)
threading.Timer(0.6, lambda: webbrowser.open(url)).start()
with socketserver.TCPServer(("127.0.0.1", port), Handler) as httpd:
    httpd.serve_forever()
'''
    (VIEWER_DIR / 'open_viewer.py').write_text(open_py, encoding='utf-8')
    cmd_src = REPO / 'part_viewer_out_v2' / 'viewer' / 'open_viewer.cmd'
    if cmd_src.is_file():
        shutil.copy2(cmd_src, VIEWER_DIR / 'open_viewer.cmd')


PART_HTML_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>__PART__ — 压扁后沿中心线压弯三维可视化</title>
<style>
  :root {
    --bg: #f1f5f9; --card: #ffffff; --ink: #0f172a; --muted: #475569;
    --line: #dbe4f0; --accent: #2563eb; --accent-soft: #eff6ff;
    --green: #059669; --green-soft: #ecfdf5; --amber: #d97706; --amber-soft: #fffbeb;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--ink); font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", system-ui, sans-serif; line-height: 1.45; }
  .mono { font-variant-numeric: tabular-nums; font-family: Consolas, "Courier New", monospace; }
  .topbar { position: sticky; top: 0; z-index: 40; background: rgba(15,23,42,.96); backdrop-filter: blur(8px); color: #fff; border-bottom: 1px solid #1e293b; padding: 10px 20px; }
  .topbar-row1 { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
  .brand-group { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .back-link { color: #93c5fd; text-decoration: none; font-size: 13px; padding: 5px 10px; border: 1px solid rgba(147,197,253,.35); border-radius: 6px; }
  .back-link:hover { background: rgba(59,130,246,.2); }
  select.part-select { background: #1e293b; color: #fff; border: 1px solid #334155; border-radius: 7px; padding: 6px 12px; font-size: 14px; font-weight: 700; cursor: pointer; }
  .preset-tabs { display: inline-flex; background: #1e293b; padding: 3px; border-radius: 9px; border: 1px solid #334155; gap: 3px; }
  .preset-btn { border: 0; background: transparent; color: #cbd5e1; padding: 6px 13px; border-radius: 6px; font-size: 13px; font-weight: 600; cursor: pointer; }
  .preset-btn.active { background: #2563eb; color: #fff; }
  .kpi-strip { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
  .kpi { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px; font-size: 12px; background: rgba(255,255,255,.09); color: #e2e8f0; }
  .kpi strong { color: #fff; }
  .kpi.green { background: rgba(5,150,105,.28); border: 1px solid rgba(52,211,153,.4); color: #a7f3d0; }
  .kpi.amber { background: rgba(217,119,6,.28); border: 1px solid rgba(251,191,36,.4); color: #fde68a; }
  .kpi.blue { background: rgba(37,99,235,.28); border: 1px solid rgba(96,165,250,.4); color: #bfdbfe; }
  main { max-width: 1520px; margin: 16px auto 48px; padding: 0 18px; display: flex; flex-direction: column; gap: 18px; }
  .panel { background: var(--card); border: 1px solid var(--line); border-radius: 12px; box-shadow: 0 2px 10px rgba(15,23,42,.04); overflow: hidden; }
  .panel-hd { padding: 12px 18px; background: #f8fafc; border-bottom: 1px solid var(--line); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
  .panel-title { display: flex; align-items: center; gap: 10px; font-size: 15px; font-weight: 700; }
  .badge-num { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; border-radius: 6px; background: var(--accent); color: #fff; font-size: 12px; font-weight: 700; }
  .panel-sub { font-size: 12px; color: var(--muted); }
  .panel-body { padding: 16px 18px; }
  .mode-tabs { display: inline-flex; gap: 4px; background: #e2e8f0; padding: 3px; border-radius: 8px; }
  .mode-btn { border: 0; background: transparent; color: #334155; padding: 5px 12px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer; }
  .mode-btn.active { background: #fff; color: var(--accent); }
  .png-preview { width: 100%; border-radius: 8px; border: 1px solid var(--line); display: block; cursor: zoom-in; }
  .curves-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
  @media (max-width: 1120px) { .curves-grid { grid-template-columns: 1fr; } }
  .chart-box { border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px; background: #fff; }
  .chart-title { font-size: 13px; font-weight: 700; margin-bottom: 6px; display: flex; justify-content: space-between; gap: 6px; }
  canvas.curve-canvas { width: 100%; height: 255px; display: block; cursor: crosshair; }
  .sec-grid { display: grid; grid-template-columns: 420px 1fr; gap: 18px; align-items: start; }
  @media (max-width: 1020px) { .sec-grid { grid-template-columns: 1fr; } }
  canvas.detail-canvas { width: 100%; height: 340px; background: #fff; border: 1px solid var(--line); border-radius: 10px; display: block; }
  .toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 10px 14px; background: #f8fafc; border: 1px solid var(--line); border-radius: 9px; margin-bottom: 12px; font-size: 12px; }
  .btn-sm { border: 1px solid #cbd5e1; background: #fff; color: var(--ink); border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 600; cursor: pointer; }
  .btn-sm:hover { border-color: var(--accent); color: var(--accent); }
  .btn-sm.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn-dl { display: inline-block; text-decoration: none; padding: 6px 13px; border-radius: 7px; background: var(--accent); color: #fff; font-size: 12px; font-weight: 600; }
  .btn-dl.sec { background: #0f766e; }
  label.chk { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; user-select: none; }
  .kv-table { width: 100%; border-collapse: collapse; font-size: 13px; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
  .kv-table td { padding: 7px 11px; border-bottom: 1px solid #eef2f7; }
  .kv-table td:first-child { color: var(--muted); width: 44%; background: #f8fafc; }
  .cmp-table { width: 100%; border-collapse: collapse; font-size: 13px; }
  .cmp-table th, .cmp-table td { padding: 9px 12px; border-bottom: 1px solid var(--line); text-align: left; }
  .cmp-table th { background: #f8fafc; color: var(--muted); font-size: 12px; }
  .gl-wrap { position: relative; width: 100%; height: 560px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: radial-gradient(ellipse at center, #fafcfe, #e2e8f0); }
  #glCanvas { width: 100%; height: 100%; display: block; touch-action: none; cursor: grab; }
  .gl-overlay { position: absolute; top: 10px; left: 10px; z-index: 5; pointer-events: none; display: flex; flex-direction: column; gap: 4px; }
  .gl-chip { background: rgba(15,23,42,.72); color: #fff; padding: 4px 10px; border-radius: 6px; font-size: 11px; width: fit-content; }
  .swatch { display: inline-block; width: 12px; height: 4px; border-radius: 2px; vertical-align: 2px; margin-right: 4px; }
  .note-box { margin-bottom: 12px; padding: 9px 13px; border-radius: 8px; font-size: 12.5px; background: var(--amber-soft); border: 1px solid #fde68a; color: #92400e; }
  .legend-row { display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--muted); margin-top: 8px; }
  .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 4px; vertical-align: -1px; }
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-row1">
    <div class="brand-group">
      <a class="back-link" href="index.html">← 返回总览</a>
      <select id="partSelect" class="part-select"></select>
      <span id="sourceBadge" class="kpi"></span>
    </div>
    <div id="presetTabs" class="preset-tabs"></div>
  </div>
  <div id="kpiStrip" class="kpi-strip"></div>
</header>

<main>
  <section class="panel">
    <div class="panel-hd">
      <div class="panel-title"><span class="badge-num">1</span>三栏实测压扁压弯核验（xOy 弯曲包络 + 法向长短轴型线 + 周长增量）</div>
      <div class="mode-tabs">
        <button type="button" class="mode-btn active" id="tabPng">高清核验图 (PNG)</button>
        <button type="button" class="mode-btn" id="tabCurve">交互式十字游标曲线</button>
      </div>
    </div>
    <div class="panel-body">
      <div id="warnNote" class="note-box" style="display:none"></div>
      <div id="viewPngWrap">
        <a id="pngLink" target="_blank"><img id="pngImg" class="png-preview" alt="三栏核验图" /></a>
      </div>
      <div id="viewCurveWrap" style="display:none">
        <div class="curves-grid">
          <div class="chart-box">
            <div class="chart-title"><span>法向短轴 ±B(s)/2</span><span class="panel-sub" id="lblMinorRead">悬停读数</span></div>
            <canvas id="cvMinor" class="curve-canvas"></canvas>
          </div>
          <div class="chart-box">
            <div class="chart-title"><span>法向长轴 ±A(s)/2</span><span class="panel-sub" id="lblMajorRead">悬停读数</span></div>
            <canvas id="cvMajor" class="curve-canvas"></canvas>
          </div>
          <div class="chart-box">
            <div class="chart-title"><span>法向周长增量 ΔP(s)</span><span class="panel-sub" id="lblDpRead">悬停读数</span></div>
            <canvas id="cvDp" class="curve-canvas"></canvas>
          </div>
        </div>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-hd">
      <div class="panel-title"><span class="badge-num">2</span>沿中心线任意弧长站位 1:1 法向横截面对比</div>
      <div class="panel-sub">压扁压弯实体法向切片椭圆 vs 交界参考圆 vs 原管件对应站位外轮廓</div>
    </div>
    <div class="panel-body">
      <div class="sec-grid">
        <div>
          <canvas id="cvSection" class="detail-canvas"></canvas>
          <div class="legend-row">
            <span><span class="dot" style="background:#059669"></span>压弯法向椭圆（STEP 切片）</span>
            <span><span class="dot" style="background:#94a3b8"></span>交界圆径 d0</span>
            <span><span class="dot" style="background:#2563eb"></span>原管件轮廓</span>
          </div>
        </div>
        <div>
          <div class="toolbar">
            <span>中心线弧长 s：</span>
            <input type="range" id="xSlider" min="0" max="100" value="100" step="1" style="flex:1;min-width:160px" />
            <strong id="xValText" class="mono">— mm</strong>
          </div>
          <div class="toolbar" style="gap:6px">
            <button type="button" class="btn-sm" id="btnSmall">小径端</button>
            <button type="button" class="btn-sm" id="btnJunc">交界 s0</button>
            <button type="button" class="btn-sm" id="btnMid">压扁中点</button>
            <button type="button" class="btn-sm" id="btnLarge">大径端</button>
          </div>
          <table class="kv-table">
            <tr><td>当前弧长 s / 总长</td><td class="mono" id="kvX">—</td></tr>
            <tr><td>所在区段</td><td id="kvSeg">—</td></tr>
            <tr><td>法向长轴 A(s) / 短轴 B(s)</td><td class="mono" id="kvAB">—</td></tr>
            <tr><td>当前截面椭圆扁度 K = A / B</td><td class="mono" id="kvK">—</td></tr>
            <tr><td>压弯法向周长 P_STEP(s)</td><td class="mono" id="kvP">—</td></tr>
            <tr><td>数据库原周长 P_db(s)</td><td class="mono" id="kvPdb">—</td></tr>
            <tr><td>周长增量 ΔP(s)</td><td class="mono" id="kvDp">—</td></tr>
          </table>
        </div>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-hd">
      <div class="panel-title"><span class="badge-num">3</span>Three.js 三维实体叠放预览（压扁后压弯 3 面实体 + 原弯管 + 压扁直管参考）</div>
      <div class="panel-sub">左键旋转 · 右键平移 · 滚轮缩放</div>
    </div>
    <div class="panel-body">
      <div class="toolbar">
        <button type="button" class="btn-sm primary" id="btnIso">等轴测</button>
        <button type="button" class="btn-sm" id="btnTop">弯曲俯视 (xOy)</button>
        <button type="button" class="btn-sm" id="btnSide">侧视 (xOz)</button>
        <button type="button" class="btn-sm" id="btnAxial">大端轴向视</button>
        <button type="button" class="btn-sm" id="btnFit">适应窗口</button>
        <label class="chk"><input type="checkbox" id="chkShowRaw" checked />显示原弯管</label>
        <label class="chk"><input type="checkbox" id="chkShowFlat" />显示压扁直管(0%)</label>
        <label class="chk"><input type="checkbox" id="chkClipRaw" />原管半剖</label>
        <label class="chk"><input type="checkbox" id="chkRing" checked />法向切片环</label>
        <span style="margin-left:auto;color:#475569">
          <span class="swatch" style="background:#d97706"></span>压扁压弯体
          <span class="swatch" style="background:#3b82f6;margin-left:8px"></span>原弯管
          <span class="swatch" style="background:#64748b;margin-left:8px"></span>压扁直管
        </span>
      </div>
      <div class="gl-wrap">
        <canvas id="glCanvas"></canvas>
        <div class="gl-overlay">
          <div class="gl-chip" id="glStatus">正在解压三维网格…</div>
          <div class="gl-chip" id="glAxisTip">100% 沿中心线压弯 · 3 面原生闭合实体</div>
        </div>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-hd">
      <div class="panel-title"><span class="badge-num">4</span>两档压扁段对比、与直管压扁一致性误差及 STEP 下载</div>
    </div>
    <div class="panel-body">
      <div style="overflow-x:auto"><table class="cmp-table" id="cmpTable"></table></div>
    </div>
  </section>
</main>

<script src="assets/three_bundle.min.js"></script>
<script id="viewer-data" type="application/json">__DATA__</script>
<script>
(async () => {
  "use strict";
  const D = JSON.parse(document.getElementById("viewer-data").textContent);
  let curIdx = Math.max(0, D.presets.findIndex(p => p.is_default));
  let curSliceIdx = 0;

  const partSel = document.getElementById("partSelect");
  D.all_parts.forEach(p => {
    const opt = document.createElement("option");
    opt.value = p + ".html"; opt.textContent = p;
    if (p === D.part) opt.selected = true;
    partSel.appendChild(opt);
  });
  partSel.onchange = () => { location.href = partSel.value; };
  document.getElementById("sourceBadge").textContent = "数据源：" + D.source_label;

  const presetTabs = document.getElementById("presetTabs");
  function renderPresetButtons() {
    presetTabs.innerHTML = "";
    D.presets.forEach((p, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "preset-btn" + (idx === curIdx ? " active" : "");
      b.textContent = p.label;
      b.onclick = () => switchPreset(idx);
      presetTabs.appendChild(b);
    });
  }

  let curveMode = false;
  document.getElementById("tabPng").onclick = () => {
    curveMode = false;
    document.getElementById("tabPng").classList.add("active");
    document.getElementById("tabCurve").classList.remove("active");
    document.getElementById("viewPngWrap").style.display = "";
    document.getElementById("viewCurveWrap").style.display = "none";
  };
  document.getElementById("tabCurve").onclick = () => {
    curveMode = true;
    document.getElementById("tabCurve").classList.add("active");
    document.getElementById("tabPng").classList.remove("active");
    document.getElementById("viewPngWrap").style.display = "none";
    document.getElementById("viewCurveWrap").style.display = "";
    drawAllCurves(curSliceIdx);
  };

  function setupCanvas(cv) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = cv.clientWidth || 400, h = cv.clientHeight || 255;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function drawSymCurve(cvId, values, color, x0, xs, hoverIdx, extraLines) {
    const cv = document.getElementById(cvId);
    const { ctx, w, h } = setupCanvas(cv);
    ctx.clearRect(0, 0, w, h);
    const pad = { l: 46, r: 14, t: 14, b: 28 };
    const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
    const xMin = xs[0], xMax = xs[xs.length - 1] || 1;
    let yMin, yMax;
    if (extraLines) { yMin = 0; yMax = Math.max(11.5, Math.max(...values) + 1.5); }
    else { const m = Math.max(...values.map(v => Math.abs(v) * 0.5)) * 1.12 || 10; yMin = -m; yMax = m; }
    const tx = x => pad.l + (x - xMin) / (xMax - xMin || 1) * pw;
    const ty = y => pad.t + ph - (y - yMin) / (yMax - yMin || 1) * ph;
    ctx.strokeStyle = "#e2e8f0"; ctx.lineWidth = 1; ctx.fillStyle = "#64748b"; ctx.font = "11px Consolas, monospace";
    for (let i = 0; i <= 4; i++) {
      const yv = yMin + (yMax - yMin) * i / 4, py = ty(yv);
      ctx.beginPath(); ctx.moveTo(pad.l, py); ctx.lineTo(pad.l + pw, py); ctx.stroke();
      ctx.textAlign = "right"; ctx.textBaseline = "middle"; ctx.fillText(yv.toFixed(1), pad.l - 5, py);
    }
    for (let i = 0; i <= 5; i++) {
      const xv = xMin + (xMax - xMin) * i / 5, px = tx(xv);
      ctx.beginPath(); ctx.moveTo(px, pad.t); ctx.lineTo(px, pad.t + ph); ctx.stroke();
      ctx.textAlign = "center"; ctx.textBaseline = "top"; ctx.fillText(Math.round(xv).toString(), px, pad.t + ph + 5);
    }
    ctx.save(); ctx.setLineDash([5, 4]); ctx.strokeStyle = "#64748b";
    ctx.beginPath(); ctx.moveTo(tx(x0), pad.t); ctx.lineTo(tx(x0), pad.t + ph); ctx.stroke(); ctx.restore();
    if (extraLines) {
      extraLines.forEach(ln => {
        ctx.save(); ctx.setLineDash([5, 4]); ctx.strokeStyle = ln.color; ctx.lineWidth = 1.3;
        ctx.beginPath(); ctx.moveTo(pad.l, ty(ln.y)); ctx.lineTo(pad.l + pw, ty(ln.y)); ctx.stroke(); ctx.restore();
      });
      ctx.strokeStyle = color; ctx.lineWidth = 2.2; ctx.beginPath();
      xs.forEach((x, i) => { if (i === 0) ctx.moveTo(tx(x), ty(values[i])); else ctx.lineTo(tx(x), ty(values[i])); }); ctx.stroke();
    } else {
      ctx.strokeStyle = color; ctx.lineWidth = 2.2;
      ctx.beginPath(); xs.forEach((x, i) => { if (i === 0) ctx.moveTo(tx(x), ty(values[i] * 0.5)); else ctx.lineTo(tx(x), ty(values[i] * 0.5)); }); ctx.stroke();
      ctx.beginPath(); xs.forEach((x, i) => { if (i === 0) ctx.moveTo(tx(x), ty(-values[i] * 0.5)); else ctx.lineTo(tx(x), ty(-values[i] * 0.5)); }); ctx.stroke();
    }
    if (hoverIdx >= 0 && hoverIdx < xs.length) {
      const px = tx(xs[hoverIdx]);
      ctx.save(); ctx.strokeStyle = "#0f172a"; ctx.globalAlpha = 0.45;
      ctx.beginPath(); ctx.moveTo(px, pad.t); ctx.lineTo(px, pad.t + ph); ctx.stroke(); ctx.restore();
    }
    cv._map = { pad, pw, xMin, xMax, xs };
  }

  function drawAllCurves(idx) {
    if (!curveMode) return;
    const s = D.presets[curIdx].slice;
    drawSymCurve("cvMinor", s.minor, "#c24e2d", s.x0, s.xs, idx, null);
    drawSymCurve("cvMajor", s.major, "#1b7a5a", s.x0, s.xs, idx, null);
    drawSymCurve("cvDp", s.dp, "#3b5bdb", s.x0, s.xs, idx, [{ y: 2, color: "#2b8a3e" }, { y: 10, color: "#d6336c" }]);
    if (idx >= 0 && idx < s.xs.length) {
      document.getElementById("lblMinorRead").textContent = `s=${s.xs[idx]} → B=${s.minor[idx].toFixed(2)}`;
      document.getElementById("lblMajorRead").textContent = `s=${s.xs[idx]} → A=${s.major[idx].toFixed(2)}`;
      document.getElementById("lblDpRead").textContent = `s=${s.xs[idx]} → ΔP=${s.dp[idx].toFixed(2)}`;
    }
  }
  ["cvMinor", "cvMajor", "cvDp"].forEach(id => {
    const cv = document.getElementById(id);
    const pick = ev => {
      if (!cv._map) return -1;
      const r = cv.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - r.left - cv._map.pad.l) / cv._map.pw));
      const x = cv._map.xMin + frac * (cv._map.xMax - cv._map.xMin);
      let best = 0, bestD = 1e9;
      cv._map.xs.forEach((v, i) => { const d = Math.abs(v - x); if (d < bestD) { bestD = d; best = i; } });
      return best;
    };
    cv.addEventListener("mousemove", ev => { const i = pick(ev); if (i >= 0) drawAllCurves(i); });
    cv.addEventListener("click", ev => { const i = pick(ev); if (i >= 0) selectSlice(i); });
  });

  function nearestRaw(x) {
    if (!D.raw_outlines.length) return null;
    let b = D.raw_outlines[0], bd = Math.abs(b.x - x);
    for (const it of D.raw_outlines) { const d = Math.abs(it.x - x); if (d < bd) { bd = d; b = it; } }
    return b;
  }

  function drawSection(idx) {
    const p = D.presets[curIdx], s = p.slice, info = p.info;
    const x = s.xs[idx], A = s.major[idx], B = s.minor[idx];
    const { ctx, w, h } = setupCanvas(document.getElementById("cvSection"));
    ctx.clearRect(0, 0, w, h);
    const raw = nearestRaw(x);
    let maxR = Math.max(A * 0.5, B * 0.5, info.start_circle_diameter_mm * 0.5, 10);
    if (raw) for (const [py, pz] of raw.pts) maxR = Math.max(maxR, Math.hypot(py, pz));
    const scale = (Math.min(w, h) * 0.41) / maxR, cx = w * 0.5, cy = h * 0.5;
    const majIsY = info.major_axis === "y";
    ctx.strokeStyle = "#e2e8f0"; ctx.beginPath(); ctx.moveTo(16, cy); ctx.lineTo(w - 16, cy); ctx.moveTo(cx, 16); ctx.lineTo(cx, h - 16); ctx.stroke();
    ctx.save(); ctx.setLineDash([5, 4]); ctx.strokeStyle = "#94a3b8"; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.arc(cx, cy, info.start_circle_diameter_mm * 0.5 * scale, 0, Math.PI * 2); ctx.stroke(); ctx.restore();
    if (raw) {
      ctx.save(); ctx.setLineDash([4, 3]); ctx.strokeStyle = "#2563eb"; ctx.lineWidth = 1.8; ctx.beginPath();
      raw.pts.forEach(([py, pz], i) => { const sx = cx + py * scale, sy = cy - pz * scale; if (i === 0) ctx.moveTo(sx, sy); else ctx.lineTo(sx, sy); });
      ctx.closePath(); ctx.stroke(); ctx.restore();
    }
    ctx.fillStyle = "rgba(5,150,105,.12)"; ctx.strokeStyle = "#059669"; ctx.lineWidth = 2.5;
    ctx.beginPath(); ctx.ellipse(cx, cy, (majIsY ? A : B) * 0.5 * scale, (majIsY ? B : A) * 0.5 * scale, 0, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    document.getElementById("xValText").textContent = `${x.toFixed(1)} mm`;
    document.getElementById("kvX").textContent = `${x.toFixed(2)} / ${s.total.toFixed(2)} mm`;
    document.getElementById("kvSeg").innerHTML = x < s.x0 - 0.1 ? '<span style="color:#2563eb;font-weight:700">圆截面段</span>' : '<span style="color:#059669;font-weight:700">压扁段</span>';
    document.getElementById("kvAB").textContent = `${A.toFixed(2)} / ${B.toFixed(2)} mm`;
    document.getElementById("kvK").textContent = (A / (B || 1)).toFixed(3);
    document.getElementById("kvP").textContent = `${s.perim[idx].toFixed(2)} mm`;
    document.getElementById("kvPdb").textContent = `${s.db_perim[idx].toFixed(2)} mm`;
    document.getElementById("kvDp").textContent = `+${s.dp[idx].toFixed(2)} mm（要求 ≤ 10.00）`;
  }

  let update3DRing = () => {};
  function selectSlice(idx) {
    const s = D.presets[curIdx].slice;
    curSliceIdx = Math.max(0, Math.min(s.xs.length - 1, idx));
    const sl = document.getElementById("xSlider"); sl.max = String(s.xs.length - 1); sl.value = String(curSliceIdx);
    drawSection(curSliceIdx); drawAllCurves(curSliceIdx); update3DRing(curSliceIdx);
  }
  document.getElementById("xSlider").oninput = e => selectSlice(parseInt(e.target.value, 10) || 0);
  function jumpTo(target) {
    const xs = D.presets[curIdx].slice.xs; let b = 0, bd = 1e9;
    xs.forEach((v, i) => { const d = Math.abs(v - target); if (d < bd) { bd = d; b = i; } });
    selectSlice(b);
  }
  document.getElementById("btnSmall").onclick = () => selectSlice(0);
  document.getElementById("btnJunc").onclick = () => jumpTo(D.presets[curIdx].slice.x0);
  document.getElementById("btnMid").onclick = () => { const s = D.presets[curIdx].slice; jumpTo(0.5 * (s.x0 + s.total)); };
  document.getElementById("btnLarge").onclick = () => selectSlice(D.presets[curIdx].slice.xs.length - 1);

  function renderKpisAndTable() {
    const p = D.presets[curIdx], info = p.info, s = p.slice, ent = p.entity;
    document.getElementById("kpiStrip").innerHTML = [
      `<span class="kpi">总长 <strong>${info.effective_length_mm.toFixed(1)} mm</strong></span>`,
      `<span class="kpi blue">压扁段 <strong>${p.fl.toFixed(0)} mm</strong></span>`,
      `<span class="kpi blue">拱高 <strong>${info.max_y_mm.toFixed(1)} mm</strong> / 末角 <strong>${info.end_angle_deg.toFixed(1)}°</strong></span>`,
      `<span class="kpi ${info.major_axis_raised_for_minor ? 'amber' : 'green'}">末端 <strong>${info.default_major_axis_mm.toFixed(2)}×${info.default_minor_axis_mm.toFixed(2)} mm</strong>（ΔA=+${info.major_axis_gain_mm.toFixed(2)}）</span>`,
      `<span class="kpi green">vs 直管压扁误差 <strong>${info.end_diff_vs_flat_mm.toFixed(4)} mm</strong></span>`,
      `<span class="kpi green">全管 ΔP <strong>[${s.dp_min.toFixed(2)}, ${s.dp_max.toFixed(2)}] mm</strong></span>`,
      `<span class="kpi"><strong>${ent.faces} 面</strong> / ${ent.quality}</span>`,
    ].join("");
    const wn = document.getElementById("warnNote");
    const msgs = [];
    if (info.major_axis_raised_for_minor) msgs.push(`强扩口/方口管件：为保周长与短轴递减，黑箱已将长轴自动放宽至 ${info.default_major_axis_mm.toFixed(2)} mm。`);
    if (info.iso_warning) msgs.push(info.iso_warning);
    if (msgs.length) { wn.style.display = ""; wn.textContent = msgs.join(" "); } else { wn.style.display = "none"; }

    document.getElementById("pngImg").src = p.png;
    document.getElementById("pngLink").href = p.png;

    let rows = `<thead><tr><th>档位</th><th>压扁段</th><th>拱高 / 末角</th><th>压扁直管末端</th><th>压扁压弯末端</th><th>一致性误差</th><th>全管切片 ΔP</th><th>STEP 下载</th></tr></thead><tbody>`;
    D.presets.forEach((pr, idx) => {
      rows += `<tr${idx === curIdx ? ' style="background:#eff6ff"' : ""}>
        <td><strong>${pr.label}</strong></td>
        <td class="mono">${pr.fl.toFixed(0)} mm</td>
        <td class="mono">${pr.info.max_y_mm.toFixed(1)} mm / ${pr.info.end_angle_deg.toFixed(1)}°</td>
        <td class="mono">${pr.info.flat_end_major_mm.toFixed(2)}×${pr.info.flat_end_minor_mm.toFixed(2)}</td>
        <td class="mono">${pr.info.default_major_axis_mm.toFixed(2)}×${pr.info.default_minor_axis_mm.toFixed(2)}</td>
        <td class="mono">${pr.info.end_diff_vs_flat_mm.toFixed(4)} mm</td>
        <td class="mono">[${pr.slice.dp_min.toFixed(2)}, ${pr.slice.dp_max.toFixed(2)}] mm</td>
        <td style="white-space:nowrap">
          <a class="btn-dl" href="${pr.bend_step}" download>压扁压弯 (${pr.bend_step_mb}MB)</a>
          <a class="btn-dl sec" href="${pr.combo_step}" download style="margin-left:6px">含原弯管 (${pr.combo_step_mb}MB)</a>
        </td>
      </tr>`;
    });
    document.getElementById("cmpTable").innerHTML = rows + "</tbody>";
  }

  async function gunzip(raw) {
    return new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer());
  }
  async function buildMesh(spec, mat) {
    const bytes = await gunzip(Uint8Array.from(atob(spec.mesh), c => c.charCodeAt(0)));
    const nV = spec.verts * 3, nI = spec.tris * 3;
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(bytes.buffer.slice(0, nV * 4)), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(bytes.buffer.slice(nV * 4, nV * 4 + nI * 4)), 1));
    g.computeVertexNormals();
    return new THREE.Mesh(g, mat);
  }

  const glCanvas = document.getElementById("glCanvas");
  const renderer = new THREE.WebGLRenderer({ canvas: glCanvas, antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.localClippingEnabled = true;
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0xf1f5f9);
  const camera = new THREE.PerspectiveCamera(36, 1, 1, 8000);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x9fb4c7, 1.1));
  const key = new THREE.DirectionalLight(0xffffff, 1.25); key.position.set(1, 1.4, 1.0); scene.add(key);
  const fill = new THREE.DirectionalLight(0xffffff, 0.55); fill.position.set(-1, -0.8, -0.9); scene.add(fill);
  const root = new THREE.Group(); scene.add(root);

  const bendMat = new THREE.MeshStandardMaterial({ color: 0xd97706, metalness: 0.22, roughness: 0.42, side: THREE.DoubleSide });
  const rawMat = new THREE.MeshStandardMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.22, side: THREE.DoubleSide, depthWrite: false, polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2 });
  const flatRefMat = new THREE.MeshStandardMaterial({ color: 0x64748b, transparent: true, opacity: 0.20, side: THREE.DoubleSide, depthWrite: false });
  const clipPlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);

  const rawMesh = await buildMesh(D.raw_mesh, rawMat);
  const rawEdges = new THREE.LineSegments(new THREE.EdgesGeometry(rawMesh.geometry, 25), new THREE.LineBasicMaterial({ color: 0x1d4ed8, transparent: true, opacity: 0.35 }));
  root.add(rawMesh, rawEdges);

  let flatRefMesh = null;
  if (D.flat_ref_mesh) {
    flatRefMesh = await buildMesh(D.flat_ref_mesh, flatRefMat);
    flatRefMesh.visible = false;
    root.add(flatRefMesh);
  }
  const bendMeshes = [];
  for (const p of D.presets) {
    const m = await buildMesh(p.bend_mesh, bendMat);
    m.visible = false; root.add(m); bendMeshes.push(m);
  }

  let sliceRing = null;
  update3DRing = (idx) => {
    const s = D.presets[curIdx].slice;
    if (sliceRing) { root.remove(sliceRing); sliceRing.geometry.dispose(); }
    const c = s.centers[idx], u = s.u_vecs[idx], v = s.v_vecs[idx];
    const a = s.major[idx] * 0.5 + 0.5, b = s.minor[idx] * 0.5 + 0.5;
    const pts = [];
    for (let i = 0; i <= 72; i++) {
      const th = i * Math.PI * 2 / 72;
      const ca = a * Math.cos(th), sb = b * Math.sin(th);
      pts.push(new THREE.Vector3(c[0] + ca * u[0] + sb * v[0], c[1] + ca * u[1] + sb * v[1], c[2] + ca * u[2] + sb * v[2]));
    }
    sliceRing = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0x059669, linewidth: 2 }));
    sliceRing.visible = document.getElementById("chkRing").checked;
    root.add(sliceRing);
  };

  function showActive3D() {
    bendMeshes.forEach((m, i) => { m.visible = i === curIdx; });
    const p = D.presets[curIdx];
    document.getElementById("glStatus").textContent = `压扁压弯体 ${p.bend_mesh.tris.toLocaleString()} 面片（3面原生）· 原弯管 ${D.raw_mesh.tris.toLocaleString()} 面片`;
    update3DRing(curSliceIdx);
  }

  const box = new THREE.Box3().setFromObject(rawMesh);
  const center = box.getCenter(new THREE.Vector3()), size = box.getSize(new THREE.Vector3());
  const radius = Math.max(size.x, size.y, size.z) * 0.5 || 100;
  root.position.sub(center);

  let yaw = -0.58, pitch = 0.36, dist = radius * 2.8;
  const target = new THREE.Vector3(0, 0, 0), viewDir = new THREE.Vector3();
  function applyCam() {
    const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), sy = Math.sin(yaw);
    camera.position.set(target.x + dist * cp * sy, target.y + dist * sp, target.z + dist * cp * cy);
    camera.lookAt(target);
    viewDir.copy(target).sub(camera.position).normalize();
    clipPlane.normal.copy(viewDir); clipPlane.constant = 0;
  }
  function fit() { dist = (radius * 2) / (2 * Math.tan(camera.fov * Math.PI / 360)) * 0.92; target.set(0, 0, 0); applyCam(); }
  function resizeGL() { const w = glCanvas.clientWidth, h = glCanvas.clientHeight; if (!w || !h) return; renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); applyCam(); }
  new ResizeObserver(resizeGL).observe(glCanvas);

  let drag = null;
  glCanvas.addEventListener("pointerdown", e => { drag = { x: e.clientX, y: e.clientY, b: e.button, s: e.shiftKey }; glCanvas.setPointerCapture(e.pointerId); });
  glCanvas.addEventListener("pointermove", e => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (drag.b === 0 && !drag.s) { yaw -= dx * 0.008; pitch = Math.max(-1.5, Math.min(1.5, pitch + dy * 0.008)); }
    else {
      const right = new THREE.Vector3(); camera.getWorldDirection(right);
      right.cross(camera.up).normalize().multiplyScalar(-dx * dist * 0.0014);
      target.add(right).add(new THREE.Vector3().copy(camera.up).normalize().multiplyScalar(dy * dist * 0.0014));
    }
    drag.x = e.clientX; drag.y = e.clientY; applyCam();
  });
  glCanvas.addEventListener("pointerup", () => { drag = null; });
  glCanvas.addEventListener("contextmenu", e => e.preventDefault());
  glCanvas.addEventListener("wheel", e => { e.preventDefault(); dist = Math.max(radius * 0.25, Math.min(radius * 20, dist * Math.exp(e.deltaY * 0.0012))); applyCam(); }, { passive: false });

  document.getElementById("btnIso").onclick = () => { yaw = -0.58; pitch = 0.36; fit(); };
  document.getElementById("btnTop").onclick = () => { yaw = 0; pitch = 0; fit(); };
  document.getElementById("btnSide").onclick = () => { yaw = 0; pitch = 1.50; fit(); };
  document.getElementById("btnAxial").onclick = () => { yaw = Math.PI / 2; pitch = 0; fit(); };
  document.getElementById("btnFit").onclick = fit;
  document.getElementById("chkShowRaw").onchange = e => { rawMesh.visible = rawEdges.visible = e.target.checked; };
  document.getElementById("chkShowFlat").onchange = e => { if (flatRefMesh) flatRefMesh.visible = e.target.checked; };
  document.getElementById("chkClipRaw").onchange = e => {
    const planes = e.target.checked ? [clipPlane] : [];
    rawMat.clippingPlanes = planes; rawEdges.material.clippingPlanes = planes;
    rawMat.opacity = e.target.checked ? 0.36 : 0.22; rawMat.needsUpdate = true;
  };
  document.getElementById("chkRing").onchange = e => { if (sliceRing) sliceRing.visible = e.target.checked; };

  function switchPreset(idx) {
    curIdx = idx; renderPresetButtons(); renderKpisAndTable(); showActive3D(); selectSlice(D.presets[curIdx].slice.xs.length - 1);
  }
  resizeGL(); switchPreset(curIdx); fit();
  (function loop() { requestAnimationFrame(loop); renderer.render(scene, camera); })();
})();
</script>
</body>
</html>
'''


INDEX_HTML_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>全部 7 根捷安特管件 · 压扁后沿中心线压弯可视化总览</title>
<style>
  :root { --bg: #f4f7fb; --card: #ffffff; --ink: #0f172a; --muted: #475569; --line: #dbe4f0; --accent: #2563eb; --accent-soft: #eff6ff; --green: #059669; --green-soft: #ecfdf5; --amber: #d97706; --amber-soft: #fffbeb; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", system-ui, sans-serif; background: var(--bg); color: var(--ink); line-height: 1.5; }
  header { background: linear-gradient(135deg, #0f172a 0%, #1e3a5f 100%); color: #fff; padding: 26px 32px; }
  header h1 { margin: 0 0 6px; font-size: 23px; }
  header p { margin: 0; font-size: 13px; color: #cbd5e1; }
  main { max-width: 1460px; margin: 22px auto 52px; padding: 0 22px; }
  .pill-row { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px; }
  .pill { display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; border-radius: 999px; font-size: 12px; font-weight: 600; background: var(--accent-soft); color: var(--accent); }
  .pill.green { background: var(--green-soft); color: var(--green); }
  .pill.amber { background: var(--amber-soft); color: var(--amber); }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; box-shadow: 0 2px 10px rgba(15,23,42,.04); overflow: hidden; margin-bottom: 22px; }
  .card-hd { padding: 13px 20px; border-bottom: 1px solid var(--line); background: #f8fafc; display: flex; justify-content: space-between; align-items: center; }
  .card-hd h2 { margin: 0; font-size: 15px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 10px 12px; border-bottom: 1px solid var(--line); text-align: left; white-space: nowrap; }
  th { background: #f8fafc; color: var(--muted); font-size: 12px; }
  .mono { font-variant-numeric: tabular-nums; font-family: Consolas, monospace; }
  .btn { display: inline-block; padding: 5px 12px; border-radius: 6px; background: var(--accent); color: #fff; text-decoration: none; font-size: 12px; font-weight: 600; }
  .btn.sec { background: #0f766e; margin-left: 5px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(640px, 1fr)); gap: 18px; margin-bottom: 22px; }
  @media (max-width: 720px) { .grid { grid-template-columns: 1fr; } }
  .part-card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 16px; box-shadow: 0 2px 8px rgba(15,23,42,.04); }
  .part-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 10px; }
  .part-title { font-size: 17px; font-weight: 700; }
  .part-sub { font-size: 12px; color: var(--muted); }
  .thumb { width: 100%; border-radius: 8px; border: 1px solid var(--line); display: block; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }
  .badge.ok { background: var(--green-soft); color: var(--green); }
  .badge.warn { background: var(--amber-soft); color: var(--amber); }
</style>
</head>
<body>
<header>
  <h1>捷安特管件 · 压扁后沿中心线压弯（100% 弯度）可视化总览</h1>
  <p>已修复压弯周长篡改问题：各站椭圆截面 A(s)、B(s)、P(s) 与前一道纯自动压扁黑箱 100% 同源一致，原生直出 3 面无分型线闭合弯曲 STEP 实体。</p>
</header>
<main>
  <div class="pill-row">
    <span class="pill">管件总数：__N_PARTS__ 根</span>
    <span class="pill green">生成模型：__N_MODELS__ 个原生 3 面压扁压弯 STEP</span>
    <span class="pill green">与直管压扁一致性误差：≤ __MAX_DIFF__ mm</span>
    <span class="pill amber">生成时间：__TS__</span>
  </div>
  <div class="card">
    <div class="card-hd"><h2>全部 7 根管件压扁后沿中心线压弯量化汇总（默认档 · 100% 弯度）</h2></div>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr><th>管件</th><th>总长</th><th>默认压扁段</th><th>拱高 / 末角</th><th>压扁末端 A×B</th><th>vs 直管压扁误差</th><th>全管法向 ΔP</th><th>面数</th><th>操作</th></tr>
        </thead>
        <tbody>__TABLE_ROWS__</tbody>
      </table>
    </div>
  </div>
  <div class="grid">__PART_CARDS__</div>
  <div class="card">
    <div class="card-hd"><h2>全部 7 根管件汇总核验总图（7 行 × 3 列）</h2><a class="btn" href="../汇总核验总图_7管件压扁后压弯.png" target="_blank">新标签查看原图</a></div>
    <div style="padding:14px"><a href="../汇总核验总图_7管件压扁后压弯.png" target="_blank"><img src="../汇总核验总图_7管件压扁后压弯.png" class="thumb" /></a></div>
  </div>
</main>
</body>
</html>
'''


def main() -> int:
    t0 = time.time()
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    for d in (OUT_ROOT, VIEWER_DIR, STEP_DIR, PNG_DIR, ASSET_DIR):
        d.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ASSET_SRC, ASSET_DIR / 'three_bundle.min.js')
    write_open_viewer_scripts()

    manifest_parts = []
    summary_png_cases = []
    table_rows = []
    part_cards = []
    total_models = 0
    max_diff_all = 0.0

    for idx_p, part in enumerate(PARTS, 1):
        log(f'\n[{idx_p}/{len(PARTS)}] 处理管件 {part} ...')
        pdata = load_part_data(part)
        info0 = flattening_defaults_for_rows(
            pdata['secs'],
            pdata['rows'],
            2.0,
            smooth_perimeter=pdata['smooth_perimeter'],
            exclude_large_end_straight=False,
            end_straight_segments=pdata['end_straight_segments'],
        )
        presets_spec = choose_two_fl_presets(info0)
        raw_mesh = mesh_solid_packed(pdata['raw_shape'], deflection=0.22, angular=0.45)
        raw_outlines = extract_canonical_outlines(pdata['secs'], pdata['rows'])

        built_presets = []
        flat_ref_mesh = None
        for spec in presets_spec:
            pr = run_one_preset(pdata, spec)
            if pr.get('flat_mesh') is not None:
                flat_ref_mesh = pr['flat_mesh']
            pr_clean = {k: v for k, v in pr.items() if k != 'flat_mesh'}
            built_presets.append(pr_clean)
            total_models += 1
            max_diff_all = max(max_diff_all, float(pr['info']['end_diff_vs_flat_mm']))

        page_payload = {
            'part': part,
            'all_parts': PARTS,
            'source_label': pdata['source_label'],
            'raw_mesh': raw_mesh,
            'flat_ref_mesh': flat_ref_mesh,
            'raw_outlines': raw_outlines,
            'presets': built_presets,
        }
        page_html = (
            PART_HTML_TEMPLATE
            .replace('__PART__', html_lib.escape(part))
            .replace('__DATA__', json.dumps(page_payload, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c'))
        )
        page_path = VIEWER_DIR / f'{part}.html'
        page_path.write_text(page_html, encoding='utf-8')
        page_mb = round(page_path.stat().st_size / (1024 * 1024), 2)
        log(f'  -> 生成 {page_path.name} ({page_mb:.2f} MB)')

        def_pr = built_presets[0]
        di, ds = def_pr['info'], def_pr['slice']
        summary_png_cases.append({'part': part, 'fl': def_pr['fl'], 'info': di, 'slice': ds, 'geom': def_pr['geom']})
        bcls = 'warn' if di['major_axis_raised_for_minor'] else 'ok'
        btxt = f'+{di["major_axis_gain_mm"]:.2f} 自动放宽' if di['major_axis_raised_for_minor'] else f'+{di["major_axis_gain_mm"]:.2f} ≤4达标'
        table_rows.append(
            f'<tr>'
            f'<td><strong>{html_lib.escape(part)}</strong></td>'
            f'<td class="mono">{di["effective_length_mm"]:.1f}</td>'
            f'<td class="mono">{def_pr["fl"]:.0f} mm</td>'
            f'<td class="mono">{di["max_y_mm"]:.1f} mm / {di["end_angle_deg"]:+.1f}°</td>'
            f'<td class="mono">{di["default_major_axis_mm"]:.2f}×{di["default_minor_axis_mm"]:.2f} <span class="badge {bcls}">{btxt}</span></td>'
            f'<td class="mono">{di["end_diff_vs_flat_mm"]:.4f} mm</td>'
            f'<td class="mono">[{ds["dp_min"]:.2f}, {ds["dp_max"]:.2f}]</td>'
            f'<td class="mono">{def_pr["entity"]["faces"]}</td>'
            f'<td><a class="btn" href="{part}.html">打开交互详情</a><a class="btn sec" href="{def_pr["bend_step"]}" download>STEP</a></td>'
            f'</tr>'
        )
        part_cards.append(
            f'<div class="part-card">'
            f'<div class="part-top">'
            f'<div><div class="part-title">{html_lib.escape(part)} <span class="badge {bcls}">{btxt}</span></div>'
            f'<div class="part-sub">{html_lib.escape(pdata["source_label"])} · 拱高 {di["max_y_mm"]:.1f} mm / 末角 {di["end_angle_deg"]:+.1f}° · 网页 {page_mb:.2f} MB</div></div>'
            f'<a class="btn" href="{part}.html">3D &amp; 切片详情 →</a>'
            f'</div>'
            f'<a href="{part}.html"><img class="thumb" src="{def_pr["png"]}" alt="{html_lib.escape(part)}" loading="lazy" /></a>'
            f'</div>'
        )
        manifest_parts.append({
            'part': part,
            'source_label': pdata['source_label'],
            'html': f'viewer/{part}.html',
            'html_mb': page_mb,
            'presets': [
                {k: v for k, v in pr.items() if k not in ('bend_mesh', 'slice', 'geom')}
                | {'dp_min': pr['slice']['dp_min'], 'dp_max': pr['slice']['dp_max'], 'ovality_c': pr['slice']['ovality_c']}
                for pr in built_presets
            ],
        })

    save_summary_png(OUT_ROOT / '汇总核验总图_7管件压扁后压弯.png', summary_png_cases)
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    index_html = (
        INDEX_HTML_TEMPLATE
        .replace('__N_PARTS__', str(len(PARTS)))
        .replace('__N_MODELS__', str(total_models))
        .replace('__MAX_DIFF__', f'{max_diff_all:.4f}')
        .replace('__TS__', ts)
        .replace('__TABLE_ROWS__', ''.join(table_rows))
        .replace('__PART_CARDS__', ''.join(part_cards))
    )
    (VIEWER_DIR / 'index.html').write_text(index_html, encoding='utf-8')
    manifest = {
        'generated_at': ts,
        'elapsed_seconds': round(time.time() - t0, 1),
        'n_parts': len(PARTS),
        'n_models': total_models,
        'max_end_diff_vs_flat_mm': round(max_diff_all, 4),
        'parts': manifest_parts,
    }
    (OUT_ROOT / '清单.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    log(f'\n全部完成！共 {len(PARTS)} 根管件 / {total_models} 个压扁压弯 3 面实体，最大一致性误差 {max_diff_all:.4f} mm，耗时 {time.time() - t0:.1f}s')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
