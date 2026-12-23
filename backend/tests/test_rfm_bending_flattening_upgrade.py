"""压扁/压弯升级回归测试：大径直管段默认剔除、混合真中心线、单向弯曲检测与可关闭截断。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import numpy as np
import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(BACKEND)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer

from core.rfm.bending_centerline import (
    check_and_trim_monotonic_bend,
    clean_section_centerline,
    extract_step_true_centerline,
    trim_centerline_large_end,
)
from core.rfm.processors import (
    BendingProcessor,
    FlatteningProcessor,
    flattening_defaults_for_rows,
)
from core.rfm.quality import inspect_solid


def _count_faces(shape) -> int:
    count = 0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        count += 1
        ex.Next()
    return count


def _make_synthetic_sections(xs, ys, radii, *, straight_count=0, review_idx=None, spike_idx=None):
    """构造含外轮廓 2D、法向、可选大端直管段标记、needs_review 擦边站与折返尖刺的合成数据。"""
    n = len(xs)
    theta = np.linspace(0.0, 2.0 * np.pi, 48, endpoint=False)
    cos_t = np.cos(theta)
    sin_t = np.sin(theta)
    pts = np.column_stack([xs, ys, np.zeros(n)])
    # 从大径端(idx 0)到小径端(idx n-1)排布，贴合实测口径
    pts_ls = pts[::-1].copy()
    r_ls = radii[::-1].copy()
    diffs = np.diff(pts_ls, axis=0)
    arc_ls = np.r_[0.0, np.cumsum(np.linalg.norm(diffs, axis=1))]

    sections = []
    rows = []
    for i in range(n):
        pos = pts_ls[i].copy()
        if spike_idx is not None and i == spike_idx:
            pos[1] -= 2.2
        if i == 0:
            t = pts_ls[1] - pts_ls[0]
        elif i == n - 1:
            t = pts_ls[-1] - pts_ls[-2]
        else:
            t = pts_ls[i + 1] - pts_ls[i - 1]
        t = t / np.maximum(np.linalg.norm(t), 1e-12)
        u = np.array([0.0, 0.0, 1.0])
        v = np.cross(t, u)
        v /= np.linalg.norm(v)
        r = float(r_ls[i])
        outer_2d = np.column_stack([r * cos_t, r * sin_t])
        sec = {
            'index': i,
            'cumulative_length': float(arc_ls[i]),
            'position': pos.tolist(),
            'normal': t.tolist(),
            'basis_u': u.tolist(),
            'basis_v': v.tolist(),
            'outer_2d': outer_2d.tolist(),
            'perimeter': float(2.0 * np.pi * r),
            'wall_thickness': 1.2,
            'measurement_status': 'needs_review' if (review_idx is not None and i == review_idx) else 'measured',
        }
        if i < straight_count:
            sec['end_straight_segment'] = True
            sec['station_source'] = 'end_straight_segment'
        sections.append(sec)
        rows.append({
            '中心线长度(mm)': float(arc_ls[i]),
            '外径周长(mm)': float(2.0 * np.pi * r),
            '壁厚(mm)': 1.2,
        })
    return sections, rows


def test_monotonic_bend_allows_straight_then_single_bend():
    # 小径端 0..300 mm 直线（含 0.3° 微噪），300..440 mm 向上单向弯曲
    s1 = np.linspace(0.0, 300.0, 151)
    x1 = s1
    y1 = 0.05 * s1 + 0.03 * np.sin(s1 / 30.0)
    s2 = np.linspace(1.0, 140.0, 140)
    theta2 = 0.05 + 0.005 * s2
    x2 = x1[-1] + np.cumsum(np.cos(theta2))
    y2 = y1[-1] + np.cumsum(np.sin(theta2))
    pts = np.column_stack([np.r_[x1, x2], np.r_[y1, y2], np.zeros(len(x1) + len(x2))])
    pts -= pts[0]
    out, rep = check_and_trim_monotonic_bend(pts, trim_enabled=True)
    assert rep['is_monotonic'] is True
    assert rep['truncated'] is False
    assert abs(rep['final_length_mm'] - rep['original_length_mm']) < 1e-3
    assert np.allclose(out[-1], pts[-1], atol=1e-3)


def test_monotonic_bend_detects_and_trims_s_curve():
    # 前段 0..200 mm 向上弯，后段 200..360 mm 明显向下反弯
    s = np.linspace(0.0, 360.0, 361)
    theta = np.where(s <= 200.0, 0.0018 * s, 0.36 - 0.003 * (s - 200.0))
    x = np.r_[0.0, np.cumsum(np.cos(theta[1:]))]
    y = np.r_[0.0, np.cumsum(np.sin(theta[1:]))]
    pts = np.column_stack([x, y, np.zeros_like(x)])

    trimmed, rep_trim = check_and_trim_monotonic_bend(pts, trim_enabled=True)
    assert rep_trim['is_monotonic'] is False
    assert rep_trim['truncated'] is True
    assert 190.0 <= rep_trim['cut_station_mm'] <= 210.0
    assert rep_trim['removed_length_mm'] > 140.0
    assert rep_trim['max_reverse_angle_deg'] > 20.0
    assert '自动截去' in rep_trim['message']
    assert len(trimmed) < len(pts)

    kept, rep_keep = check_and_trim_monotonic_bend(pts, trim_enabled=False)
    assert rep_keep['is_monotonic'] is False
    assert rep_keep['truncated'] is False
    assert '保留全长' in rep_keep['message']
    assert abs(rep_keep['final_length_mm'] - 360.0) < 2.0
    assert len(kept) > len(trimmed)


def test_clean_section_centerline_removes_review_spike():
    xs = np.linspace(0.0, 200.0, 101)
    ys = 0.0005 * xs ** 2
    radii = np.linspace(12.0, 18.0, 101)
    # 倒序后 idx=10 靠近大径端，注入 needs_review + 2.2mm 突跳
    sections, _rows = _make_synthetic_sections(xs, ys, radii, review_idx=10, spike_idx=10)
    cl_can, _arc, info = clean_section_centerline(sections, small_end='end')
    assert info['removed_needs_review'] >= 1
    assert np.all(np.isfinite(cl_can))
    # 确保没有突跳导致 y 倒退或尖折
    diffs = np.diff(cl_can, axis=0)
    u = diffs / np.linalg.norm(diffs, axis=1)[:, None]
    assert float(np.min(np.sum(u[:-1] * u[1:], axis=1))) > 0.99


def test_flattening_excludes_large_end_straight_by_default():
    xs = np.linspace(0.0, 300.0, 151)
    ys = np.zeros_like(xs)
    radii = np.r_[np.linspace(12.0, 20.0, 141), np.full(10, 20.0)]
    sections, rows = _make_synthetic_sections(xs, ys, radii, straight_count=10)
    ls_meta = {'enabled': True, 'large_end': {'detected': True, 'length_mm': 18.0}}

    d_excl = flattening_defaults_for_rows(
        sections, rows, 2.0, smooth_perimeter=False,
        exclude_large_end_straight=True, end_straight_segments=ls_meta,
    )
    d_keep = flattening_defaults_for_rows(
        sections, rows, 2.0, smooth_perimeter=False,
        exclude_large_end_straight=False, end_straight_segments=ls_meta,
    )
    assert abs(d_excl['large_end_straight_mm'] - 18.0) < 1e-6
    assert abs((d_keep['effective_length_mm'] - d_excl['effective_length_mm']) - 18.0) < 1e-3

    # 即使前端仍传了未裁直管段的总长，后端也能自动钳位并成功生成 3 面实体
    proc = FlatteningProcessor()
    proc.set_sections(sections)
    proc.set_session_data([s['position'] for s in sections], rows)
    proc.end_straight_segments = ls_meta
    proc.exclude_large_end_straight = True
    proc.canonical_align = True
    proc.smooth_perimeter = False
    proc.total_length = rows[-1]['中心线长度(mm)']
    proc.flattening_length = 80.0
    proc.transition_length = 60.0
    proc.perimeter_offset_mm = 2.0
    proc.generate_model()
    assert BRepCheck_Analyzer(proc.shape).IsValid()
    assert _count_faces(proc.shape) == 3
    assert abs(proc.generated_stations[-1] - d_excl['effective_length_mm']) < 0.05


def test_bending_s_curve_with_flattening_truncates_and_keeps_valid_solid():
    s = np.linspace(0.0, 320.0, 161)
    theta = np.where(s <= 220.0, 0.0016 * s, 0.352 - 0.003 * (s - 220.0))
    xs = np.r_[0.0, np.cumsum(np.cos(theta[1:]) * 2.0)]
    ys = np.r_[0.0, np.cumsum(np.sin(theta[1:]) * 2.0)]
    radii = np.linspace(12.0, 20.0, 161)
    sections, rows = _make_synthetic_sections(xs, ys, radii)

    proc = BendingProcessor()
    proc.set_sections(sections)
    proc.set_session_data([sec['position'] for sec in sections], rows)
    proc.canonical_align = True
    proc.smooth_perimeter = False
    proc.flattening_executed = True
    proc.flattening_length = 60.0
    proc.transition_length = 40.0
    proc.perimeter_offset_mm = 2.0
    proc.trim_non_monotonic_bend = True
    proc.generate_model()

    assert proc.bend_monotonic_report['is_monotonic'] is False
    assert proc.bend_monotonic_report['truncated'] is True
    assert 205.0 <= proc.effective_model_length_mm <= 235.0
    assert BRepCheck_Analyzer(proc.shape).IsValid()
    assert _count_faces(proc.shape) == 3
    assert inspect_solid(proc.shape)['status'] == 'ok'


@pytest.mark.skipif(
    not os.path.isfile(r'D:\GiantTubeApp\backend\data\rfm_sessions\rfm_845c0906245c46ed995c458d3c3f9ed6.json'),
    reason='24TK_2052-2 实测会话不存在',
)
def test_real_2052_2_session_bending_all_modes():
    sess_path = r'D:\GiantTubeApp\backend\data\rfm_sessions\rfm_845c0906245c46ed995c458d3c3f9ed6.json'
    stp_path = os.path.join(REPO_ROOT, 'gnt管件', '24TK_2052-2.stp')
    with open(sess_path, 'r', encoding='utf-8') as f:
        sess = json.load(f)

    true_cl = extract_step_true_centerline(stp_path) if os.path.isfile(stp_path) else None

    # 模式 1：默认剔除大径直管段 + 混合真中心线 -> 3 面光滑无反弯误报
    p1 = BendingProcessor()
    p1.set_sections(sess['sections_full'])
    p1.set_session_data(sess['centerline'], sess['perimeter_data'])
    p1.end_straight_segments = sess.get('end_straight_segments')
    p1.true_centerline = true_cl
    p1.canonical_align = True
    p1.smooth_perimeter = False
    p1.exclude_large_end_straight = True
    p1.trim_non_monotonic_bend = True
    p1.generate_model()
    assert BRepCheck_Analyzer(p1.shape).IsValid()
    assert _count_faces(p1.shape) == 3
    q1 = inspect_solid(p1.shape)
    assert q1['status'] == 'ok', f'q1={q1}'
    assert p1.bend_monotonic_report['is_monotonic'] is True
    diffs1 = np.diff(p1.generated_centerline, axis=0)
    angs1 = np.degrees(np.arctan2(diffs1[:, 1], diffs1[:, 0]))
    assert float(np.max(np.abs(np.diff(angs1)))) < 1.8
    from core.entity import checks as entity_checks
    assert entity_checks.inspect_shape(p1.shape).volume_mm3 > 110000.0

    # 模式 2：保留大径直管段 + 开启自动截断 -> 捕获大端直管段回落并截断
    p2 = BendingProcessor()
    p2.set_sections(sess['sections_full'])
    p2.set_session_data(sess['centerline'], sess['perimeter_data'])
    p2.end_straight_segments = sess.get('end_straight_segments')
    p2.true_centerline = true_cl
    p2.canonical_align = True
    p2.smooth_perimeter = False
    p2.exclude_large_end_straight = False
    p2.trim_non_monotonic_bend = True
    p2.generate_model()
    assert BRepCheck_Analyzer(p2.shape).IsValid()
    assert _count_faces(p2.shape) == 3
    assert p2.bend_monotonic_report['truncated'] is True

    # 模式 3：无源 STEP 回退（截面形心清洗，自动踢除第 16 站）-> 仍生成 3 面光滑实体
    p3 = BendingProcessor()
    p3.set_sections(sess['sections_full'])
    p3.set_session_data(sess['centerline'], sess['perimeter_data'])
    p3.end_straight_segments = sess.get('end_straight_segments')
    p3.true_centerline = None
    p3.canonical_align = True
    p3.smooth_perimeter = False
    p3.exclude_large_end_straight = False
    p3.trim_non_monotonic_bend = False
    p3.generate_model()
    assert BRepCheck_Analyzer(p3.shape).IsValid()
    assert _count_faces(p3.shape) == 3
    assert p3.centerline_clean_info['removed_needs_review'] >= 1
    assert p3.bend_monotonic_report['truncated'] is False
    q3 = inspect_solid(p3.shape)
    assert q3['status'] == 'ok', f'q3={q3}'


@pytest.mark.skipif(
    not os.path.isfile(os.path.join(REPO_ROOT, 'gnt管件', '24TK_2052-2.stp')),
    reason='24TK_2052-2.stp 不存在',
)
def test_canonicalize_step_persists_coarse_centerline():
    from core.pp.tube.canonical import canonicalize_step_file
    stp_path = os.path.join(REPO_ROOT, 'gnt管件', '24TK_2052-2.stp')
    with tempfile.TemporaryDirectory() as td:
        out_stp = os.path.join(td, 'canon.stp')
        meta = canonicalize_step_file(stp_path, out_stp)
        cl = np.asarray(meta.get('coarse_centerline'), dtype=float)
        assert cl.ndim == 2 and cl.shape[1] == 3 and len(cl) >= 4
        assert float(np.linalg.norm(cl[0])) < 1e-2
        assert cl[-1, 0] > cl[0, 0]
