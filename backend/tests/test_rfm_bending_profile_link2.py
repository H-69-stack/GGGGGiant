"""压弯链路二（型线基准 · 外壁相切贴靠）单元与真实管件回归测试。"""
from __future__ import annotations

import os
import sys
import numpy as np
import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(BACKEND)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer

from api.rfm import _download_name
from core.entity import checks as entity_checks
from core.rfm.bending_centerline import (
    extract_step_xoy_profile_lines,
    offset_sections_from_profile_curve,
    prepare_profile_reference_curve,
)
from core.rfm.processors import BendingProcessor
from core.rfm.quality import inspect_solid

TUBE_DB_PATH = r'D:\GiantTubeApp\backend\database\pp\tube_analysis.db'
STP_2052_2 = os.path.join(REPO_ROOT, 'gnt管件', '24TK_2052-2.stp')


def _count_faces(shape) -> int:
    count = 0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        count += 1
        ex.Next()
    return count


def _make_curved_profile_tube(
    *,
    length=300.0,
    n=151,
    curvature=0.0018,
    r_small=10.0,
    r_large=18.0,
    side='lower',
    major_axis='y',
):
    """构造单向弯曲合成管件的 sections_full、rows 与 profile_lines（小径端在 x=0，拱起朝 +Y）。"""
    s = np.linspace(0.0, length, n)
    ds = float(s[1] - s[0])
    # 中心线
    theta = curvature * s
    cx = np.r_[0.0, np.cumsum(np.cos(theta[1:]) * ds)]
    cy = np.r_[0.0, np.cumsum(np.sin(theta[1:]) * ds)]
    radii = np.linspace(r_small, r_large, n)
    if major_axis == 'y':
        rx, ry = radii * 1.15, radii * 0.85
    else:
        rx, ry = radii * 0.85, radii * 1.15

    # 外表面上下型线
    tx = np.gradient(cx, s)
    ty = np.gradient(cy, s)
    tn = np.hypot(tx, ty)
    tx /= tn
    ty /= tn
    nx_up, ny_up = -ty, tx
    p_upper = np.column_stack([cx + rx * nx_up, cy + rx * ny_up, np.zeros(n)])
    p_lower = np.column_stack([cx - rx * nx_up, cy - rx * ny_up, np.zeros(n)])

    # sections_full & rows（从大径端到小径端排布）
    angles = np.linspace(0.0, 2.0 * np.pi, 64, endpoint=False)
    sections = []
    rows = []
    for i in range(n - 1, -1, -1):
        idx = n - 1 - i
        t_vec = np.array([-tx[i], -ty[i], 0.0], dtype=float)
        u_vec = np.array([0.0, 0.0, 1.0], dtype=float)
        v_vec = np.cross(t_vec, u_vec)
        v_vec /= np.linalg.norm(v_vec)
        # major_axis='y' -> y 跨度大（v_vec 方向）；major_axis='z' -> z 跨度大（u_vec 方向）
        outer_2d = np.column_stack([ry[i] * np.cos(angles), rx[i] * np.sin(angles)])
        sec = {
            'index': idx,
            'cumulative_length': float(s[idx]),
            'position': [float(cx[i]), float(cy[i]), 0.0],
            'normal': t_vec.tolist(),
            'basis_u': u_vec.tolist(),
            'basis_v': v_vec.tolist(),
            'outer_2d': outer_2d.tolist(),
            'perimeter': float(2.0 * np.pi * radii[i]),
            'wall_thickness': 1.2,
            'measurement_status': 'measured',
        }
        sections.append(sec)
        rows.append({
            '中心线长度(mm)': float(s[idx]),
            '外径周长(mm)': float(2.0 * np.pi * radii[i]),
            '壁厚(mm)': 1.2,
        })

    plines = {
        'upper': {'points': p_upper[::-1].tolist(), 'length_mm': float(np.sum(np.linalg.norm(np.diff(p_upper, axis=0), axis=1)))},
        'lower': {'points': p_lower[::-1].tolist(), 'length_mm': float(np.sum(np.linalg.norm(np.diff(p_lower, axis=0), axis=1)))},
        'reference_mode': side,
        'shorter_side': 'upper',
        'reference_side': side,
        'includes_straight_segment_mm': 0.0,
    }
    return sections, rows, plines


def _outer_tangent_error(centers, normals, dims, horizontal, p_scaled, side, shift_vec):
    """核验生成截面在基准型线侧的极值落点与 p_scaled 的最大偏差。"""
    errs = []
    for c, n, (a, b), h, p_ref in zip(centers, normals, dims, horizontal, p_scaled):
        n_v = n / np.linalg.norm(n)
        u_v = h - n_v * float(np.dot(h, n_v))
        u_v /= np.linalg.norm(u_v)
        v_v = np.cross(n_v, u_v)
        n_in = np.array([-n_v[1], n_v[0], 0.0]) if side == 'lower' else np.array([n_v[1], -n_v[0], 0.0])
        r_in = float(np.hypot(a * float(np.dot(u_v, n_in)), b * float(np.dot(v_v, n_in))))
        wall_pt_world = (c + shift_vec) - r_in * n_in
        errs.append(float(np.linalg.norm(wall_pt_world - p_ref)))
    return max(errs)


@pytest.mark.parametrize('side', ['lower', 'upper'])
def test_profile_link2_outer_tangent_and_three_face_solid(side):
    sections, rows, plines = _make_curved_profile_tube(side=side, curvature=0.0012)
    proc = BendingProcessor()
    proc.set_sections(sections)
    proc.set_session_data([s['position'] for s in sections], rows)
    proc.profile_lines = plines
    proc.canonical_align = True
    proc.smooth_perimeter = False
    proc.bending_reference_mode = 'profile'
    proc.bending_profile_side = side
    proc.trim_non_monotonic_bend = False
    proc.bend_percent = 100
    proc.generate_model()

    assert BRepCheck_Analyzer(proc.shape).IsValid()
    assert _count_faces(proc.shape) == 3
    assert inspect_solid(proc.shape)['status'] == 'ok'
    assert np.allclose(proc.generated_centerline[0], [0.0, 0.0, 0.0], atol=1e-6)
    assert proc.profile_bend_info['resolved_side'] == side

    # 验证生成的外壁落点精确贴合基准型线（< 0.05 mm）
    from core.rfm.processors import press_frame, press_vector
    normals = np.column_stack([
        np.gradient(proc.generated_profile_curve[:, 0], proc.generated_stations),
        np.gradient(proc.generated_profile_curve[:, 1], proc.generated_stations),
        np.zeros(len(proc.generated_stations)),
    ])
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    horz, _ = press_frame(normals, press_vector(proc.press_axis), np.array([0.0, 0.0, 1.0]))
    shift_vec = np.array([0.0, -proc.profile_bend_info['origin_shift_y_mm'], 0.0])
    err = _outer_tangent_error(
        proc.generated_centerline, normals, proc.generated_axes, horz, proc.generated_profile_curve, side, shift_vec
    )
    assert err < 0.05, f'outer tangent error={err:.4f} mm'


def test_profile_link2_bend_percent_0_100_120():
    sections, rows, plines = _make_curved_profile_tube(side='lower', curvature=0.0015)

    def _run(bp):
        proc = BendingProcessor()
        proc.set_sections(sections)
        proc.set_session_data([s['position'] for s in sections], rows)
        proc.profile_lines = plines
        proc.canonical_align = True
        proc.smooth_perimeter = False
        proc.bending_reference_mode = 'profile'
        proc.bending_profile_side = 'lower'
        proc.trim_non_monotonic_bend = False
        proc.bend_percent = bp
        proc.generate_model()
        assert BRepCheck_Analyzer(proc.shape).IsValid()
        assert _count_faces(proc.shape) == 3
        return proc

    p0 = _run(0)
    p100 = _run(100)
    p120 = _run(120)

    # 0% 时基准型线严格水平直线
    assert float(np.max(np.abs(p0.generated_profile_curve[:, 1]))) < 1e-6
    assert float(np.max(np.abs(p0.generated_profile_curve[:, 2]))) < 1e-6
    # 弧长一致且 120% 弯曲更深
    arc100 = float(np.sum(np.linalg.norm(np.diff(p100.generated_profile_curve, axis=0), axis=1)))
    arc120 = float(np.sum(np.linalg.norm(np.diff(p120.generated_profile_curve, axis=0), axis=1)))
    assert abs(arc120 - arc100) < 0.5
    assert float(p120.generated_profile_curve[-1, 1]) > float(p100.generated_profile_curve[-1, 1])


@pytest.mark.parametrize('major_axis', ['y', 'z'])
def test_profile_link2_with_flattening_both_major_axes(major_axis):
    sections, rows, plines = _make_curved_profile_tube(
        side='lower', curvature=0.0012, r_small=14.0, r_large=22.0, major_axis=major_axis,
    )
    proc = BendingProcessor()
    proc.set_sections(sections)
    proc.set_session_data([s['position'] for s in sections], rows)
    proc.profile_lines = plines
    proc.canonical_align = True
    proc.smooth_perimeter = False
    proc.bending_reference_mode = 'profile'
    proc.bending_profile_side = 'lower'
    proc.flattening_executed = True
    proc.flattening_length = 80.0
    proc.transition_length = 50.0
    proc.perimeter_offset_mm = 2.0
    proc.trim_non_monotonic_bend = False
    proc.generate_model()

    assert BRepCheck_Analyzer(proc.shape).IsValid()
    assert _count_faces(proc.shape) == 3
    assert inspect_solid(proc.shape)['status'] == 'ok'
    assert proc.major_axis == major_axis

    # 验证大径端（压扁区）偏置量恰好等于对应 xOy 平面内的椭圆半轴
    # major_axis='y' -> Y 向为长半轴 dims_end[0]；major_axis='z' -> Y 向为短半轴 dims_end[1]
    dims_end = proc.generated_axes[-1]
    r_in_end = proc.profile_bend_info['r_in_end_mm']
    expected_r = float(dims_end[0]) if major_axis == 'y' else float(dims_end[1])
    assert abs(r_in_end - expected_r) < 0.05, f'major_axis={major_axis}: r_in_end={r_in_end}, dims_end={dims_end}'


def test_profile_link2_monotonic_default_warn_only_and_manual_trim():
    s = np.linspace(0.0, 320.0, 161)
    theta = np.where(s <= 200.0, 0.0016 * s, 0.32 - 0.003 * (s - 200.0))
    px = np.r_[0.0, np.cumsum(np.cos(theta[1:]) * 2.0)]
    py = np.r_[0.0, np.cumsum(np.sin(theta[1:]) * 2.0)]
    sections, rows, _ = _make_curved_profile_tube(side='lower', curvature=0.0, length=320.0, n=161)
    plines = {
        'lower': {'points': np.column_stack([px[::-1], py[::-1], np.zeros(len(s))]).tolist()},
        'reference_side': 'lower',
        'includes_straight_segment_mm': 0.0,
    }

    p_keep = BendingProcessor()
    p_keep.set_sections(sections)
    p_keep.set_session_data([sec['position'] for sec in sections], rows)
    p_keep.profile_lines = plines
    p_keep.canonical_align = True
    p_keep.smooth_perimeter = False
    p_keep.bending_reference_mode = 'profile'
    p_keep.bending_profile_side = 'lower'
    p_keep.trim_non_monotonic_bend = False
    p_keep.generate_model()
    assert p_keep.bend_monotonic_report['is_monotonic'] is False
    assert p_keep.bend_monotonic_report['truncated'] is False
    assert '保留全长' in p_keep.bend_monotonic_report['message']
    assert BRepCheck_Analyzer(p_keep.shape).IsValid()
    assert _count_faces(p_keep.shape) == 3

    p_trim = BendingProcessor()
    p_trim.set_sections(sections)
    p_trim.set_session_data([sec['position'] for sec in sections], rows)
    p_trim.profile_lines = plines
    p_trim.canonical_align = True
    p_trim.smooth_perimeter = False
    p_trim.bending_reference_mode = 'profile'
    p_trim.bending_profile_side = 'lower'
    p_trim.trim_non_monotonic_bend = True
    p_trim.generate_model()
    assert p_trim.bend_monotonic_report['is_monotonic'] is False
    assert p_trim.bend_monotonic_report['truncated'] is True
    assert 190.0 <= p_trim.bend_monotonic_report['cut_station_mm'] <= 210.0
    assert BRepCheck_Analyzer(p_trim.shape).IsValid()
    assert _count_faces(p_trim.shape) == 3


def test_profile_link2_curvature_self_intersection_guard():
    # 急弯（R_bend = 20 mm）配大半径（r = 15 mm），对侧壁裕度 1 - 2*(15/20) = -0.5 <= 0.05
    s = np.linspace(0.0, 60.0, 61)
    theta = 0.05 * s
    px = np.r_[0.0, np.cumsum(np.cos(theta[1:]))]
    py = np.r_[0.0, np.cumsum(np.sin(theta[1:]))]
    pts = np.column_stack([px, py, np.zeros_like(px)])
    dims = np.full((len(s), 2), 15.0)
    horz = np.repeat([[0.0, 0.0, 1.0]], len(s), axis=0)
    with pytest.raises(ValueError, match='内弯自交阻断'):
        offset_sections_from_profile_curve(pts, s, dims, horz, side='lower', bend_percent=100)


def test_download_name_distinguishes_link1_and_link2():
    sess_link1 = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'centerline', 'bend_percent': 100},
    }
    sess_link2_lower = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'profile', 'bend_percent': 100},
        'bending_resolved_profile_side': 'lower',
    }
    sess_link2_upper_80 = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'profile', 'bend_percent': 80},
        'bending_resolved_profile_side': 'upper',
    }
    assert _download_name(sess_link1) == '24TK_2052-2_压弯_压弯模型.step'
    assert _download_name(sess_link2_lower) == '24TK_2052-2_压弯_压弯模型_型线基准_下.step'
    assert _download_name(sess_link2_upper_80) == '24TK_2052-2_压弯_压弯模型_型线基准_上_弯度80%.step'


def _load_tube_from_db(tube_id: int):
    from core.pp.thickness_db import get_full_analysis
    rec = get_full_analysis(tube_id, TUBE_DB_PATH)
    assert rec is not None
    res = rec['results']
    secs = res['sections_full']
    rows = [
        {
            '中心线长度(mm)': float(s['cumulative_length']),
            '外径周长(mm)': float(s['perimeter']),
            '壁厚(mm)': float(s['wall_thickness']),
        }
        for s in secs
    ]
    return rec, res, secs, rows


@pytest.mark.skipif(not os.path.isfile(TUBE_DB_PATH), reason='本地实测数据库不存在')
def test_real_2052_2_and_h0a2z3_profile_link2():
    # 1) 24TK_2052-2 (id=3): lower 0/100/120%、先压扁、关闭剔除直管段外延 14.875 mm
    _rec, res, secs, rows = _load_tube_from_db(3)
    for bp, flat in [(0, False), (100, False), (120, False), (100, True)]:
        proc = BendingProcessor()
        proc.set_sections(secs)
        proc.set_session_data([s['position'] for s in secs], rows)
        proc.profile_lines = res['profile_lines']
        proc.end_straight_segments = res.get('end_straight_segments')
        proc.canonical_align = True
        proc.smooth_perimeter = False
        proc.exclude_large_end_straight = True
        proc.bending_reference_mode = 'profile'
        proc.bending_profile_side = 'auto'
        proc.trim_non_monotonic_bend = False
        proc.bend_percent = bp
        if flat:
            proc.flattening_executed = True
            proc.flattening_length = 80.0
            proc.transition_length = 60.0
            proc.perimeter_offset_mm = 2.0
        proc.generate_model()
        assert BRepCheck_Analyzer(proc.shape).IsValid()
        assert _count_faces(proc.shape) == 3
        assert inspect_solid(proc.shape)['status'] == 'ok'
        assert proc.bend_monotonic_report['is_monotonic'] is True
        assert entity_checks.inspect_shape(proc.shape).volume_mm3 > 110000.0
        if bp == 0:
            assert float(np.max(np.abs(proc.generated_profile_curve[:, 1]))) < 1e-6

    # 关闭剔除大端直管段 -> 精确外延 ~14.875 mm
    p_ext = BendingProcessor()
    p_ext.set_sections(secs)
    p_ext.set_session_data([s['position'] for s in secs], rows)
    p_ext.profile_lines = res['profile_lines']
    p_ext.end_straight_segments = res.get('end_straight_segments')
    p_ext.canonical_align = True
    p_ext.smooth_perimeter = False
    p_ext.exclude_large_end_straight = False
    p_ext.bending_reference_mode = 'profile'
    p_ext.bending_profile_side = 'lower'
    p_ext.trim_non_monotonic_bend = False
    p_ext.generate_model()
    assert BRepCheck_Analyzer(p_ext.shape).IsValid()
    assert _count_faces(p_ext.shape) == 3
    assert p_ext.profile_bend_info['straight_op'] == 'extended_large_straight'
    assert abs(p_ext.profile_bend_info['straight_extended_mm'] - 14.875) < 0.05

    # upper 型线：关闭四线保凸平滑且不截断时被曲率自交保护阻断；
    # 开启四线保凸平滑后能拉顺并产出有效 3 面实体；开启自动截断后同样有效
    p_up_block = BendingProcessor()
    p_up_block.set_sections(secs)
    p_up_block.set_session_data([s['position'] for s in secs], rows)
    p_up_block.profile_lines = res['profile_lines']
    p_up_block.end_straight_segments = res.get('end_straight_segments')
    p_up_block.canonical_align = True
    p_up_block.smooth_perimeter = False
    p_up_block.exclude_large_end_straight = True
    p_up_block.bending_reference_mode = 'profile'
    p_up_block.bending_profile_side = 'upper'
    p_up_block.trim_non_monotonic_bend = False
    p_up_block.smooth_large_end_isocline = False
    with pytest.raises(ValueError, match='内弯自交阻断'):
        p_up_block.generate_model()

    p_up_smooth = BendingProcessor()
    p_up_smooth.set_sections(secs)
    p_up_smooth.set_session_data([s['position'] for s in secs], rows)
    p_up_smooth.profile_lines = res['profile_lines']
    p_up_smooth.end_straight_segments = res.get('end_straight_segments')
    p_up_smooth.canonical_align = True
    p_up_smooth.smooth_perimeter = False
    p_up_smooth.exclude_large_end_straight = True
    p_up_smooth.bending_reference_mode = 'profile'
    p_up_smooth.bending_profile_side = 'upper'
    p_up_smooth.trim_non_monotonic_bend = False
    p_up_smooth.smooth_large_end_isocline = True
    p_up_smooth.generate_model()
    assert BRepCheck_Analyzer(p_up_smooth.shape).IsValid()
    assert _count_faces(p_up_smooth.shape) == 3

    p_up_trim = BendingProcessor()
    p_up_trim.set_sections(secs)
    p_up_trim.set_session_data([s['position'] for s in secs], rows)
    p_up_trim.profile_lines = res['profile_lines']
    p_up_trim.end_straight_segments = res.get('end_straight_segments')
    p_up_trim.canonical_align = True
    p_up_trim.smooth_perimeter = False
    p_up_trim.exclude_large_end_straight = True
    p_up_trim.bending_reference_mode = 'profile'
    p_up_trim.bending_profile_side = 'upper'
    p_up_trim.trim_non_monotonic_bend = True
    p_up_trim.generate_model()
    assert BRepCheck_Analyzer(p_up_trim.shape).IsValid()
    assert _count_faces(p_up_trim.shape) == 3
    assert p_up_trim.bend_monotonic_report['truncated'] is True

    # 2) H0A2Z3-DT (id=2): 平底 lower 型线保持平直
    _rec2, res2, secs2, rows2 = _load_tube_from_db(2)
    p_h0 = BendingProcessor()
    p_h0.set_sections(secs2)
    p_h0.set_session_data([s['position'] for s in secs2], rows2)
    p_h0.profile_lines = res2['profile_lines']
    p_h0.end_straight_segments = res2.get('end_straight_segments')
    p_h0.canonical_align = True
    p_h0.smooth_perimeter = False
    p_h0.exclude_large_end_straight = True
    p_h0.bending_reference_mode = 'profile'
    p_h0.bending_profile_side = 'auto'
    p_h0.trim_non_monotonic_bend = False
    p_h0.generate_model()
    assert BRepCheck_Analyzer(p_h0.shape).IsValid()
    assert _count_faces(p_h0.shape) == 3
    assert inspect_solid(p_h0.shape)['status'] == 'ok'
    assert float(np.max(np.abs(p_h0.generated_profile_curve[:, 1]))) < 0.1


def _measure_occ_y_isocline_drop(shape, v_start=0.75, v_end=1.0, samples=26):
    """直接用 OpenCASCADE GeomLProp_SLProps 实测 3 面 B-spline 曲面的 Y 向 0° 等斜度曲线尾部回折角。"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.TopoDS import TopoDS

    side_face = None
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        if 'BSpline' in BRep_Tool.Surface_s(face).DynamicType().Name():
            side_face = face
            break
        ex.Next()
    assert side_face is not None, '未找到 B-spline 侧壁面'
    surf = BRep_Tool.Surface_s(side_face)
    u0, u1, v0b, v1b = BRepTools.UVBounds_s(side_face)
    props = GeomLProp_SLProps(surf, 1, 1e-7)
    us = np.linspace(u0, u1, 361)
    pts_iso = []
    for vf in np.linspace(v_start, v_end, samples):
        v = v0b + vf * (v1b - v0b)
        vals, pts = [], []
        for u in us:
            props.SetParameters(float(u), float(v))
            n = props.Normal()
            p = props.Value()
            vals.append(n.Y())
            pts.append([p.X(), p.Y(), p.Z()])
        vals = np.asarray(vals, float)
        pts = np.asarray(pts, float)
        for k in range(len(us) - 1):
            if vals[k] * vals[k + 1] <= 0 and vals[k] != vals[k + 1]:
                t = -vals[k] / (vals[k + 1] - vals[k])
                pt = (1.0 - t) * pts[k] + t * pts[k + 1]
                if pt[2] >= -0.5:
                    pts_iso.append(pt)
                    break
    assert len(pts_iso) >= 5, '等斜度采样点不足'
    pts_iso = np.asarray(pts_iso, float)
    angs = np.degrees(np.arctan2(np.diff(pts_iso[:, 1]), np.diff(pts_iso[:, 0])))
    drops = np.maximum.accumulate(angs) - angs
    return float(angs[0]), float(np.max(angs)), float(angs[-1]), float(np.max(drops))


def test_isocline_fix_download_name():
    s_l1 = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'centerline', 'bend_percent': 100},
        'bending_isocline_fixed': True,
    }
    s_l2 = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'profile', 'bend_percent': 100},
        'bending_resolved_profile_side': 'lower',
        'bending_isocline_fixed': True,
    }
    s_l2_80 = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'profile', 'bend_percent': 80},
        'bending_resolved_profile_side': 'lower',
        'bending_isocline_fixed': True,
    }
    s_off = {
        'part_label': '24TK_2052-2',
        'operation': 'bending',
        'config': {'bending_reference_mode': 'profile', 'bend_percent': 100},
        'bending_resolved_profile_side': 'lower',
        'bending_isocline_fixed': False,
    }
    assert _download_name(s_l1) == '24TK_2052-2_压弯_压弯模型.step'
    assert _download_name(s_l2) == '24TK_2052-2_压弯_压弯模型_型线基准_下.step'
    assert _download_name(s_l2_80) == '24TK_2052-2_压弯_压弯模型_型线基准_下_弯度80%.step'
    assert _download_name(s_off) == '24TK_2052-2_压弯_压弯模型_型线基准_下.step'


def _measure_occ_four_curves_reversals(shape, u_samples=241, v_samples=121):
    """用 OpenCASCADE GeomLProp_SLProps 在真实 3 面 B-spline 曲面上直接测量四条特征线各自回折角。"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.TopoDS import TopoDS

    side_face = None
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        if 'BSpline' in BRep_Tool.Surface_s(face).DynamicType().Name():
            side_face = face
            break
        ex.Next()
    assert side_face is not None, '未找到 B-spline 侧壁面'
    surf = BRep_Tool.Surface_s(side_face)
    u0, u1, v0b, v1b = BRepTools.UVBounds_s(side_face)
    props = GeomLProp_SLProps(surf, 1, 1e-7)
    us = np.linspace(u0, u1, u_samples)
    vs = np.linspace(v0b, v1b, v_samples)
    iso_y, upper_z0, lower_z0, centers = [], [], [], []
    for v in vs:
        ny_vals, pts = [], []
        for u in us:
            props.SetParameters(float(u), float(v))
            n = props.Normal()
            p = props.Value()
            ny_vals.append(n.Y())
            pts.append([p.X(), p.Y(), p.Z()])
        pts = np.asarray(pts, float)
        ny_vals = np.asarray(ny_vals, float)
        centers.append(pts[:-1].mean(axis=0))
        z_cross = []
        for k in range(len(us) - 1):
            if pts[k, 2] * pts[k + 1, 2] <= 0 and pts[k, 2] != pts[k + 1, 2]:
                t = -pts[k, 2] / (pts[k + 1, 2] - pts[k, 2])
                z_cross.append((1.0 - t) * pts[k] + t * pts[k + 1])
        if len(z_cross) >= 2:
            z_cross.sort(key=lambda q: q[1])
            lower_z0.append(z_cross[0])
            upper_z0.append(z_cross[-1])
        for k in range(len(us) - 1):
            if ny_vals[k] * ny_vals[k + 1] <= 0 and ny_vals[k] != ny_vals[k + 1]:
                t = -ny_vals[k] / (ny_vals[k + 1] - ny_vals[k])
                pt = (1.0 - t) * pts[k] + t * pts[k + 1]
                if pt[2] > 0:
                    iso_y.append(pt)
                    break

    revs = {}
    for nm, arr in (('center', centers), ('upper', upper_z0), ('lower', lower_z0), ('y_isocline', iso_y)):
        arr = np.asarray(arr, float)
        ang = np.degrees(np.unwrap(np.arctan2(np.diff(arr[:, 1]), np.diff(arr[:, 0]))))
        if max(float(np.max(ang) - ang[0]), float(ang[0] - np.min(ang))) < 0.05:
            revs[nm] = 0.0
        else:
            delta = float(ang[-1] - ang[0])
            dom = 1.0 if (delta > 0 if abs(delta) > 0.2 else (np.max(ang) + np.min(ang) - 2.0 * ang[0] >= 0)) else -1.0
            sa = dom * (ang - ang[0])
            revs[nm] = float(np.max(np.maximum.accumulate(sa) - sa))
    return revs


def test_isocline_fix_synthetic_smooth_shrink_and_warning():
    from core.rfm.bending_centerline import smooth_large_end_isocline_perimeter
    s = np.linspace(0.0, 300.0, 301)
    theta = 0.0018 * s
    px = np.r_[0.0, np.cumsum(np.cos(theta[1:]))]
    py = np.r_[0.0, np.cumsum(np.sin(theta[1:]))]
    spine = np.column_stack([px, py, np.zeros_like(px)])

    # 1) 本已光滑递增的半径 -> applied=False 不做任何修改
    r_ok = 10.0 + 0.02 * s
    p_ok, rep_ok = smooth_large_end_isocline_perimeter(s, spine, 2.0 * np.pi * r_ok, mode='profile', side='lower')
    assert rep_ok['applied'] is False
    assert np.allclose(p_ok, 2.0 * np.pi * r_ok)

    # 2) 大端最后 10 mm 骤然收平导致回折 -> 自动扩径并无预警
    r_drop = 10.0 + 0.02 * s + 0.0005 * np.maximum(0.0, s - 220.0) ** 2
    r_drop[s > 290.0] = r_drop[s <= 290.0][-1] + 0.005 * (s[s > 290.0] - 290.0)
    p_fix, rep_fix = smooth_large_end_isocline_perimeter(s, spine, 2.0 * np.pi * r_drop, mode='profile', side='lower')
    assert rep_fix['applied'] is True
    assert rep_fix['direction_label'] == '扩大'
    assert rep_fix['after_max_drop_deg'] < 1.5
    assert np.allclose(p_fix[s < rep_fix['fix_start_mm'] - 1e-6], (2.0 * np.pi * r_drop)[s < rep_fix['fix_start_mm'] - 1e-6])

    # 3) 大幅骤缩造成 |ΔP| > 10 mm -> 仍完成修正并触发超幅黄色预警
    r_big_drop = 10.0 + 0.04 * s + 0.0012 * np.maximum(0.0, s - 200.0) ** 2
    r_big_drop[s > 280.0] = r_big_drop[s <= 280.0][-1] + 0.002 * (s[s > 280.0] - 280.0)
    _p_big, rep_big = smooth_large_end_isocline_perimeter(s, spine, 2.0 * np.pi * r_big_drop, mode='profile', side='lower')
    assert rep_big['applied'] is True
    assert abs(rep_big['max_delta_p_mm']) > 10.0
    assert '超' in rep_big['warning']

    # 4) 凹函数（upper/下弯）且尾部骤扩 -> 触发缩小周长分支
    theta_down = -0.0018 * s
    px_d = np.r_[0.0, np.cumsum(np.cos(theta_down[1:]))]
    py_d = np.r_[0.0, np.cumsum(np.sin(theta_down[1:]))]
    spine_d = np.column_stack([px_d, py_d, np.zeros_like(px_d)])
    r_concave = 10.0 + 0.02 * s
    r_concave[s > 290.0] = r_concave[s <= 290.0][-1] + 0.002 * (s[s > 290.0] - 290.0)
    _p_cc, rep_cc = smooth_large_end_isocline_perimeter(s, spine_d, 2.0 * np.pi * r_concave, mode='centerline')
    assert rep_cc['applied'] is True
    assert rep_cc['convexity'] == 'concave'


@pytest.mark.skipif(not os.path.isfile(TUBE_DB_PATH), reason='本地实测数据库不存在')
def test_real_tubes_isocline_fix_occ_verified():
    # 1) 24TK_2052-2 链路二开启修正
    _rec, res, secs, rows = _load_tube_from_db(3)
    p2_raw = BendingProcessor()
    p2_raw.set_sections(secs)
    p2_raw.set_session_data([s['position'] for s in secs], rows)
    p2_raw.profile_lines = res['profile_lines']
    p2_raw.end_straight_segments = res.get('end_straight_segments')
    p2_raw.canonical_align = True
    p2_raw.smooth_perimeter = False
    p2_raw.exclude_large_end_straight = True
    p2_raw.bending_reference_mode = 'profile'
    p2_raw.bending_profile_side = 'auto'
    p2_raw.trim_non_monotonic_bend = False
    p2_raw.smooth_large_end_isocline = False
    p2_raw.generate_model()
    _s, _mx, _e, drop_raw_l2 = _measure_occ_y_isocline_drop(p2_raw.shape)
    assert drop_raw_l2 > 15.0

    p2_fix = BendingProcessor()
    p2_fix.set_sections(secs)
    p2_fix.set_session_data([s['position'] for s in secs], rows)
    p2_fix.profile_lines = res['profile_lines']
    p2_fix.end_straight_segments = res.get('end_straight_segments')
    p2_fix.canonical_align = True
    p2_fix.smooth_perimeter = False
    p2_fix.exclude_large_end_straight = True
    p2_fix.bending_reference_mode = 'profile'
    p2_fix.bending_profile_side = 'auto'
    p2_fix.trim_non_monotonic_bend = False
    p2_fix.smooth_large_end_isocline = True
    p2_fix.generate_model()
    assert BRepCheck_Analyzer(p2_fix.shape).IsValid()
    assert _count_faces(p2_fix.shape) == 3
    assert inspect_solid(p2_fix.shape)['status'] == 'ok'
    rep2 = p2_fix.isocline_fix_report
    rep2 = p2_fix.isocline_fix_report
    assert rep2['applied'] is True
    assert rep2['after_max_drop_deg'] < 0.3
    revs_l2 = _measure_occ_four_curves_reversals(p2_fix.shape)
    assert max(revs_l2.values()) < 0.3, f'Link2 OCC 4-curve revs={revs_l2}'

    # 2) 24TK_2052-2 链路一开启修正（含扩口外径自动同源继承）
    if os.path.isfile(STP_2052_2):
        from core.rfm.bending_centerline import extract_step_true_centerline
        p1_fix = BendingProcessor()
        p1_fix.set_sections(secs)
        p1_fix.set_session_data([s['position'] for s in secs], rows)
        p1_fix.true_centerline = extract_step_true_centerline(STP_2052_2)
        p1_fix.end_straight_segments = res.get('end_straight_segments')
        p1_fix.canonical_align = True
        p1_fix.smooth_perimeter = False
        p1_fix.exclude_large_end_straight = True
        p1_fix.bending_reference_mode = 'centerline'
        p1_fix.trim_non_monotonic_bend = False
        p1_fix.smooth_large_end_isocline = True
        p1_fix.generate_model()
        assert BRepCheck_Analyzer(p1_fix.shape).IsValid()
        assert _count_faces(p1_fix.shape) == 3
        assert inspect_solid(p1_fix.shape)['status'] == 'ok'
        assert p1_fix.belling_inheritance_info['applied'] is True
        assert p1_fix.belling_inheritance_info['source'] == 'auto_belling_outer'
        assert p1_fix.isocline_fix_report['applied'] is True
        revs_l1 = _measure_occ_four_curves_reversals(p1_fix.shape)
        assert max(revs_l1.values()) < 0.3, f'Link1 OCC 4-curve revs={revs_l1}'

        # 复用已保存扩口型腔母线路径验证
        p1_reuse = BendingProcessor()
        p1_reuse.set_sections(secs)
        p1_reuse.set_session_data([s['position'] for s in secs], rows)
        p1_reuse.true_centerline = extract_step_true_centerline(STP_2052_2)
        p1_reuse.end_straight_segments = res.get('end_straight_segments')
        p1_reuse.canonical_align = True
        p1_reuse.smooth_perimeter = False
        p1_reuse.exclude_large_end_straight = True
        p1_reuse.bending_reference_mode = 'centerline'
        p1_reuse.trim_non_monotonic_bend = False
        p1_reuse.smooth_large_end_isocline = True
        p1_reuse.inherited_belling_profile = {
            'stations_mm': np.linspace(0.0, 461.91, 101).tolist(),
            'diameters_mm': np.linspace(16.53, 31.06, 101).tolist(),
            'exclude_large_end_straight': True,
            'large_end_straight_mm': 14.875,
        }
        p1_reuse.belling_inherit_source = 'saved_belling_cavity'
        p1_reuse.generate_model()
        assert BRepCheck_Analyzer(p1_reuse.shape).IsValid()
        assert _count_faces(p1_reuse.shape) == 3
        assert p1_reuse.belling_inheritance_info['source'] == 'saved_belling_cavity'

    # 3) 24TK_2052-2 链路二 + 先压扁 + 开启修正
    p2_flat = BendingProcessor()
    p2_flat.set_sections(secs)
    p2_flat.set_session_data([s['position'] for s in secs], rows)
    p2_flat.profile_lines = res['profile_lines']
    p2_flat.end_straight_segments = res.get('end_straight_segments')
    p2_flat.canonical_align = True
    p2_flat.smooth_perimeter = False
    p2_flat.exclude_large_end_straight = True
    p2_flat.bending_reference_mode = 'profile'
    p2_flat.bending_profile_side = 'auto'
    p2_flat.trim_non_monotonic_bend = False
    p2_flat.flattening_executed = True
    p2_flat.flattening_length = 80.0
    p2_flat.transition_length = 60.0
    p2_flat.perimeter_offset_mm = 2.0
    p2_flat.smooth_large_end_isocline = True
    p2_flat.generate_model()
    assert BRepCheck_Analyzer(p2_flat.shape).IsValid()
    assert _count_faces(p2_flat.shape) == 3
    assert inspect_solid(p2_flat.shape)['status'] == 'ok'
    assert p2_flat.isocline_fix_report['applied'] is True

    # 4) H0A2Z3-DT 链路二开启修正
    _rec2, res2, secs2, rows2 = _load_tube_from_db(2)
    p_h0 = BendingProcessor()
    p_h0.set_sections(secs2)
    p_h0.set_session_data([s['position'] for s in secs2], rows2)
    p_h0.profile_lines = res2['profile_lines']
    p_h0.end_straight_segments = res2.get('end_straight_segments')
    p_h0.canonical_align = True
    p_h0.smooth_perimeter = False
    p_h0.exclude_large_end_straight = True
    p_h0.bending_reference_mode = 'profile'
    p_h0.bending_profile_side = 'auto'
    p_h0.trim_non_monotonic_bend = False
    p_h0.smooth_large_end_isocline = True
    p_h0.generate_model()
    assert BRepCheck_Analyzer(p_h0.shape).IsValid()
    assert _count_faces(p_h0.shape) == 3
    assert inspect_solid(p_h0.shape)['status'] == 'ok'
    assert p_h0.isocline_fix_report['applied'] is True
    revs_h0 = _measure_occ_four_curves_reversals(p_h0.shape)
    assert max(revs_h0.values()) < 0.3, f'H0A2Z3-DT Link2 OCC 4-curve revs={revs_h0}'


@pytest.mark.skipif(not os.path.isfile(STP_2052_2), reason='24TK_2052-2.stp 不存在')
def test_extract_step_xoy_profile_lines_realtime():
    plines = extract_step_xoy_profile_lines(STP_2052_2)
    assert plines['extracted_from_step'] is True
    assert plines['includes_straight_segment_mm'] == 0.0
    assert len(plines['upper']['points']) >= 10
    assert len(plines['lower']['points']) >= 10
    pts, meta = prepare_profile_reference_curve(
        plines, side='lower', exclude_large_end_straight=True, ls_mm=14.875,
    )
    assert meta['straight_op'] == 'trimmed_large_straight'
    assert abs(meta['straight_trimmed_mm'] - 14.875) < 0.2
    assert np.allclose(pts[0], [0.0, 0.0, 0.0], atol=1e-6)
