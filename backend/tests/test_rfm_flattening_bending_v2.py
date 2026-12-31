"""压扁/压弯新算法：QA 数据源、周长增量、长轴锁定、默认 K 与三段截面测试。"""
import sys
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.rfm.processors import (  # noqa: E402
    BendingProcessor,
    FlatteningProcessor,
    ellipse_axes_from_ratio,
    ellipse_perimeter,
    flattening_defaults_from_sections,
    flattening_section_axes,
)


def _outline(ry, rz, n=64):
    theta = np.arange(n) * 2 * np.pi / n
    return np.column_stack((ry * np.cos(theta), rz * np.sin(theta))).tolist()


def _canonical_tube(
    length=100.0,
    count=101,
    *,
    ry_fn=None,
    rz_fn=None,
    p_fn=None,
    positions=None,
):
    """规范坐标直管：x=0 小径端，x=length 大径端；截面局部 u→Y、v→Z。"""
    if positions is not None:
        positions = np.asarray(positions, float)
        count = len(positions)
    ss = np.linspace(0.0, float(length), int(count))
    sections = []
    rows = []
    for index, s_val in enumerate(ss):
        ry = 12.0 if ry_fn is None else float(ry_fn(float(s_val)))
        rz = 12.0 if rz_fn is None else float(rz_fn(float(s_val)))
        perimeter = (
            float(ellipse_perimeter(ry, rz))
            if p_fn is None else float(p_fn(float(s_val)))
        )
        position = (
            [float(s_val), 0.0, 0.0]
            if positions is None else np.asarray(positions[index], float).tolist()
        )
        sections.append({
            'position': position,
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': _outline(ry, rz),
            'cumulative_length': float(s_val),
            'perimeter': perimeter,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
        })
        rows.append({
            '中心线长度(mm)': float(s_val),
            '外径周长(mm)': perimeter,
            '壁厚(mm)': 2.0,
        })
    return sections, rows


def _bent_positions(length=100.0, count=21, arch=120.0):
    """规范 xOy 弯曲中心线：起始切向严格 +X，整管 Y 跨度远大于单截面跨度。"""
    t = np.linspace(0.0, 1.0, count)
    x = length * t
    bend = np.maximum(0.0, (t - 0.12) / 0.88)
    y = arch * bend * bend
    z = np.zeros_like(t)
    return np.column_stack((x, y, z))


def test_defaults_use_single_max_section_span_not_whole_tube_arch():
    sections, rows = _canonical_tube(
        ry_fn=lambda _s: 5.0, rz_fn=lambda _s: 15.0,
        positions=_bent_positions(),
    )
    s = np.asarray([r['中心线长度(mm)'] for r in rows])
    p = np.asarray([r['外径周长(mm)'] for r in rows])
    positions = np.asarray([sec['position'] for sec in sections])
    assert float(np.max(positions[:, 1]) - np.min(positions[:, 1])) > 80.0

    info = flattening_defaults_from_sections(sections, s, p, 2.0)
    assert info['valid'] is True
    assert info['major_axis'] == 'z'
    assert info['press_axis'] == 'y'
    assert info['max_section_dy_mm'] == pytest.approx(10.0, abs=1e-6)
    assert info['max_section_dz_mm'] == pytest.approx(30.0, abs=1e-6)
    assert info['fixed_major_axis_mm'] == pytest.approx(33.0, abs=1e-6)
    assert info['default_minor_axis_mm'] == pytest.approx(33.0 / info['default_k'], rel=1e-9)
    assert info['max_perimeter_adjusted_mm'] == pytest.approx(float(np.max(p)) + 2.0)
    assert ellipse_perimeter(16.5, info['default_minor_axis_mm'] / 2.0) == pytest.approx(
        float(np.max(p)) + 2.0, abs=1e-8)

    sections_y, rows_y = _canonical_tube(
        ry_fn=lambda _s: 20.0, rz_fn=lambda _s: 10.0,
        positions=_bent_positions(),
    )
    sy = np.asarray([r['中心线长度(mm)'] for r in rows_y])
    py = np.asarray([r['外径周长(mm)'] for r in rows_y])
    info_y = flattening_defaults_from_sections(sections_y, sy, py, 2.0)
    assert info_y['valid'] is True
    assert info_y['major_axis'] == 'y'
    assert info_y['press_axis'] == 'z'
    assert info_y['max_section_dy_mm'] == pytest.approx(40.0, abs=1e-6)
    assert info_y['max_section_dz_mm'] == pytest.approx(20.0, abs=1e-6)
    assert info_y['fixed_major_axis_mm'] == pytest.approx(43.0, abs=1e-6)


def test_equivalent_circle_and_physical_limit_return_clear_alarms():
    sections, rows = _canonical_tube(
        length=30.0, count=7, ry_fn=lambda _s: 5.0, rz_fn=lambda _s: 7.5,
        p_fn=lambda _s: 200.0,
    )
    s = np.asarray([r['中心线长度(mm)'] for r in rows])
    p = np.full(len(s), 200.0)
    info = flattening_defaults_from_sections(sections, s, p, 2.0)
    assert info['valid'] is False
    assert info['default_k'] is None and info['default_minor_axis_mm'] is None
    assert info['fixed_major_axis_mm'] == pytest.approx(18.0)
    assert '报警' in info['warning']
    assert '小于增容后等效圆直径' in info['warning']
    assert '禁止进入下一步' in info['warning']

    # 2*A0 >= P'max：长轴已经达到或超过周长的一半，短轴无正实数解。
    short_sections, short_rows = _canonical_tube(
        length=30.0, count=7, ry_fn=lambda _s: 3.0, rz_fn=lambda _s: 5.0,
        p_fn=lambda _s: 10.0,
    )
    s2 = np.asarray([r['中心线长度(mm)'] for r in short_rows])
    p2 = np.full(len(s2), 10.0)
    limit = flattening_defaults_from_sections(short_sections, s2, p2, 1.0)
    assert limit['valid'] is False
    assert 2.0 * limit['fixed_major_axis_mm'] >= limit['max_perimeter_adjusted_mm'] - 1e-6
    assert '短轴无正实数解' in limit['warning']


def test_three_segment_axes_preserve_perimeter_at_default_k_and_adjust_only_minor_at_custom_k():
    length = 100.0
    sections, rows = _canonical_tube(
        length=length, count=101,
        ry_fn=lambda _s: 0.0, rz_fn=lambda _s: 0.0,
        p_fn=lambda s: 60.0 + 40.0 * s / length,
    )
    # _canonical_tube 的圆截面外轮廓随 p_fn 同步更新（ry=rz=p/2π）。
    for index, section in enumerate(sections):
        radius = (60.0 + 40.0 * float(section['cumulative_length']) / length) / (2 * np.pi)
        section['outer_2d'] = _outline(radius, radius)

    proc = FlatteningProcessor()
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    proc.canonical_align = True
    proc.total_length = length
    proc.flattening_length = 40.0
    proc.num_sections = 200
    proc.perimeter_offset_mm = 2.0
    assert proc.flattening_ratio is None

    grid_default, dims_default = proc.canonical_section_dimensions()
    info = proc.flattening_info
    assert info['valid'] is True
    assert info['major_axis'] == 'y' and proc.press_axis == 'z'
    k_default = proc.resolved_flattening_ratio
    assert k_default == pytest.approx(info['default_k'])
    _grid, per, total, fl, _tl, _small = proc._ordered_perimeter_from_small_end()
    assert grid_default == pytest.approx(_grid)
    x0 = total - fl

    # 全管任意站位周长均 >= P_db + ΔP，且圆截面段严格正圆
    for x_val, perimeter_qa, (a_i, b_i) in zip(grid_default, per, dims_default):
        perimeter_adj = float(perimeter_qa) + 2.0
        assert ellipse_perimeter(a_i, b_i) >= perimeter_adj - 1e-8
        if float(x_val) <= x0 + 1e-9:
            assert a_i == pytest.approx(b_i, abs=1e-9)

    # 压扁段内短轴严格单调递减（越来越短），长轴单调递增（越来越长）
    mask_flat = grid_default >= x0 - 1e-9
    long_flat = 2.0 * dims_default[mask_flat, 0]
    short_flat = 2.0 * dims_default[mask_flat, 1]
    assert np.all(np.diff(short_flat) < 0.0)
    assert np.all(np.diff(long_flat) >= -1e-9)
    assert short_flat[-1] < short_flat[0]
    assert long_flat[-1] > long_flat[0]

    # 最大截面（大径端，P_qa=100）：满足保周长与 K_default
    p_max_adj = 100.0 + 2.0
    a_def_full, b_def_full = ellipse_axes_from_ratio(p_max_adj, k_default)
    assert 2.0 * dims_default[-1][0] == pytest.approx(a_def_full, rel=1e-7)
    assert 2.0 * dims_default[-1][1] == pytest.approx(b_def_full, rel=1e-7)
    assert ellipse_perimeter(dims_default[-1][0], dims_default[-1][1]) == pytest.approx(p_max_adj, abs=1e-7)

    # 调大扁度 K != K_default：严格保周长联动（长轴同步略增、短轴压小，周长绝不低于 P_db + ΔP）
    chosen_k = k_default + 0.2
    proc.flattening_ratio = chosen_k
    grid2, dims_custom = proc.canonical_section_dimensions()
    assert proc.resolved_flattening_ratio == pytest.approx(chosen_k)
    a_cust_full, b_cust_full = ellipse_axes_from_ratio(p_max_adj, chosen_k)
    assert 2.0 * dims_custom[-1][0] == pytest.approx(a_cust_full, rel=1e-7)
    assert 2.0 * dims_custom[-1][1] == pytest.approx(b_cust_full, rel=1e-7)
    assert dims_custom[-1][0] > dims_default[-1][0]
    assert dims_custom[-1][1] < dims_default[-1][1]
    for perimeter_qa, (a_i, b_i) in zip(per, dims_custom):
        assert ellipse_perimeter(a_i, b_i) >= float(perimeter_qa) + 2.0 - 1e-8

    mask_flat2 = grid2 >= x0 - 1e-9
    assert np.all(np.diff(dims_custom[mask_flat2, 1]) < 0.0)
    assert np.all(np.diff(dims_custom[mask_flat2, 0]) >= -1e-9)

    # 超出允许范围或 K<1 必须拒绝。
    for bad_k in (info['k_max'] + 0.05, 0.5):
        proc.flattening_ratio = bad_k
        with pytest.raises(ValueError, match='允许范围|扁度'):
            proc.canonical_section_dimensions()


def test_bending_pure_round_has_no_offset_and_flattened_bending_inherits_new_axes():
    length = 90.0
    n = 61
    theta = np.linspace(0.0, 0.42, n)
    radius_curve = length / 0.42
    positions = np.column_stack((
        radius_curve * np.sin(theta),
        radius_curve * (1.0 - np.cos(theta)),
        np.zeros(n),
    ))
    arc_s = radius_curve * theta
    radius = 12.0
    perimeter = float(ellipse_perimeter(10.0, 15.0))
    sections = []
    rows = []
    for s_val, position in zip(arc_s, positions):
        sections.append({
            'position': position.tolist(),
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': _outline(10.0, 15.0),
            'cumulative_length': float(s_val),
            'perimeter': perimeter,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
        })
        rows.append({
            '中心线长度(mm)': float(s_val),
            '外径周长(mm)': perimeter,
            '壁厚(mm)': 2.0,
        })

    bend = BendingProcessor()
    bend.set_session_data(positions, rows)
    bend.set_sections(sections)
    bend.canonical_align = True
    bend.total_length = length
    bend.bend_percent = 100
    bend.flattening_executed = False
    bend.flattening_length = 30.0
    bend.transition_length = 20.0
    bend.num_sections = 120
    bend.generate_model()
    pure_radius = perimeter / (2.0 * np.pi)
    assert bend.flattening_info is None
    assert bend.generated_axes == pytest.approx(
        np.tile([pure_radius, pure_radius], (len(bend.generated_axes), 1)), abs=1e-9)
    assert all(a == pytest.approx(pure_radius) for a, _b in bend.generated_axes)

    bend.flattening_executed = True
    bend.flattening_ratio = None
    bend.generate_model()
    info = bend.flattening_info
    assert info['valid'] is True
    assert info['major_axis'] == 'z' and bend.press_axis == 'y'
    k_default = bend.resolved_flattening_ratio
    a_end_full, b_end_full = ellipse_axes_from_ratio(perimeter + 2.0, k_default)
    expected_round_radius = (perimeter + 2.0) / (2.0 * np.pi)
    assert bend.generated_axes[-1] == pytest.approx([a_end_full / 2.0, b_end_full / 2.0], rel=1e-6)
    x0 = length - bend.flattening_length
    mask_flat = bend.generated_stations >= x0 - 1e-9
    mask_round = bend.generated_stations <= x0 - 1e-6
    assert np.any(mask_flat) and np.any(mask_round)
    for a_i, b_i in bend.generated_axes[mask_round]:
        assert a_i == pytest.approx(b_i, abs=1e-9)
        assert a_i >= expected_round_radius - 1e-9
    assert np.all(np.diff(bend.generated_axes[mask_flat, 1]) < 0.0)
    assert np.all(np.diff(bend.generated_axes[mask_flat, 0]) >= -1e-9)

    from core.entity import checks as entity_checks
    rec = entity_checks.inspect_shape(bend.shape)
    assert rec.faces == 3 and rec.solids == 1 and rec.free_edges == 0 and rec.parting_edges == 0 and rec.valid is True


def _qa_bundle(status='QA_PASS', choice='auto', s=None, p=None, manual=None, parsed=None):
    s = [0.0, 5.0, 10.0, 15.0, 20.0, 30.0] if s is None else s
    p = [100.0, 99.0, 98.0, 96.0, 94.0, 90.0] if p is None else p
    profile = {'s_mm': s, 'outer_circumference_mm': p}
    bundle = {
        'status': status,
        'profile_choice': choice,
        'final_profile': dict(profile),
        'working_profile': dict(profile),
        'raw_profile': {'s_mm': s, 'outer_circumference_mm': [r + 5.0 for r in p]},
        'wall_thickness': {'parsed': parsed or {}},
    }
    if manual is not None:
        bundle['manual_profile'] = manual
    return bundle


def test_qa_profile_overrides_stale_design_rows_and_wall_segments_fill_without_mod_rows():
    import api.rfm as api

    qa = _qa_bundle(parsed={'T1': 2.0, 'TL1': 10.0, 'TLM1': 10.0, 'T2': 3.0, 'TL2': 10.0})
    stale = [
        {'中心线长度(mm)': z, '外径周长(mm)': 500.0 + z, '壁厚(mm)': 1.5}
        for z in (0.0, 5.0, 10.0, 15.0, 20.0, 30.0)
    ]
    design = {'id': 1, 'params': {}, 'centerline_perimeter_data': stale}
    results = {'qa': qa, 'wall_thickness_data': stale, 'centerline_perimeter_data': stale}

    rows, info = api._resolve_design_perimeter_rows(design, results, return_info=True)
    assert info == {'applied': True, 'source': 'auto', 'from_saved_process_data': False, 'warning': ''}
    assert [r['外径周长(mm)'] for r in rows] == pytest.approx(qa['final_profile']['outer_circumference_mm'])
    assert [r['中心线长度(mm)'] for r in rows] == pytest.approx(qa['final_profile']['s_mm'])
    walls = {round(r['中心线长度(mm)'], 2): r['壁厚(mm)'] for r in rows}
    assert walls[0.0] == pytest.approx(2.0)
    assert walls[5.0] == pytest.approx(2.0)
    assert walls[15.0] == pytest.approx(2.5)
    assert walls[20.0] == pytest.approx(3.0)
    assert walls[30.0] == pytest.approx(3.0)

    # 工艺优化确认的逐站“修改后壁厚”优先于 QA 分段回退。
    design_mod = {
        'id': 1,
        'params': {'壁厚数据': [{'中心线长度(mm)': 5.0, '修改后壁厚(mm)': 4.4}]},
        'centerline_perimeter_data': stale,
    }
    rows_mod, info_mod = api._resolve_design_perimeter_rows(design_mod, results, return_info=True)
    assert info_mod['applied'] is True
    walls_mod = {round(r['中心线长度(mm)'], 2): r['壁厚(mm)'] for r in rows_mod}
    assert walls_mod[5.0] == pytest.approx(4.4)
    assert walls_mod[20.0] == pytest.approx(1.5)


def test_qa_manual_source_and_unconfirmed_fallback_warning():
    import api.rfm as api

    manual = {'s_mm': [0.0, 10.0, 20.0, 30.0], 'outer_circumference_mm': [120.0, 110.0, 100.0, 90.0]}
    qa = _qa_bundle(choice='manual', s=[0.0, 10.0, 20.0, 30.0], p=[99.0, 99.0, 98.0, 97.0], manual=manual)
    # resolve_chosen_profile(manual) 应取人工测量形线而非 final/working 的自动值。
    qa['final_profile'] = manual
    results = {'qa': qa}
    rows, info = api._resolve_design_perimeter_rows({'id': 2, 'centerline_perimeter_data': []}, results, return_info=True)
    assert info == {'applied': True, 'source': 'manual', 'from_saved_process_data': False, 'warning': ''}
    assert [r['外径周长(mm)'] for r in rows] == pytest.approx(manual['outer_circumference_mm'])

    old = [
        {'中心线长度(mm)': z, '外径周长(mm)': 80.0 + z, '壁厚(mm)': 2.0}
        for z in (0.0, 10.0, 20.0)
    ]
    pending = {'status': 'QA_PENDING', 'profile_choice': None, 'final_profile': None, 'working_profile': None}
    with pytest.raises(ValueError, match='尚未在模型测量页完成确认并保存第二套工程数据'):
        api._resolve_design_perimeter_rows(
            {'id': 3, 'centerline_perimeter_data': old},
            {'qa': pending, 'wall_thickness_data': old},
            return_info=True,
            require_saved=True,
        )
    rows_fallback, info_fallback = api._resolve_design_perimeter_rows(
        {'id': 3, 'centerline_perimeter_data': old},
        {'qa': pending, 'wall_thickness_data': old},
        return_info=True,
    )
    assert info_fallback == {
        'applied': False,
        'source': 'raw_fallback',
        'from_saved_process_data': False,
        'warning': '该管件尚未在模型测量页完成确认并保存第二套工程数据，请先确认保存',
    }
    assert rows_fallback == old


def test_rfm_api_qa_flags_processor_smoothing_and_unconfirmed_warning(tmp_path, monkeypatch):
    import api.rfm as api

    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    length = 60.0
    ss = np.linspace(0.0, length, 31)
    ps = 80.0 + 20.0 * ss / length
    sections = []
    for s_val, p_val in zip(ss, ps):
        radius = float(p_val) / (2 * np.pi)
        sections.append({
            'position': [float(s_val), 0.0, 0.0],
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': _outline(radius, radius),
            'cumulative_length': float(s_val),
            'perimeter': float(p_val),
            'wall_thickness': 2.0,
        })
    qa = {
        'status': 'QA_PASS',
        'profile_choice': 'auto',
        'final_profile': {'s_mm': ss.tolist(), 'outer_circumference_mm': ps.tolist()},
        'working_profile': {'s_mm': ss.tolist(), 'outer_circumference_mm': ps.tolist()},
        'wall_thickness': {'parsed': {'T1': 2.4, 'TL1': 30.0, 'T2': 2.0, 'TL2': 30.0}},
    }
    design = {
        'id': 31, 'source_file_name': 'QA_PASS.stp',
        'params': {'LL': length, 'L1': 20.0},
        'centerline_perimeter_data': [],
    }
    result = {'qa': qa, 'sections_full': sections, 'wall_thickness_data': []}
    with app.test_request_context():
        init = api._init(result, 'flattening', design).get_json()
    assert init['success'] is True
    assert init['qa_applied'] is True
    assert init['qa_warning'] == ''
    assert init['qa_source_info'] == {'applied': True, 'source': 'auto', 'from_saved_process_data': False, 'warning': ''}
    sid = init['session_id']
    sess = api._load_sess(sid)
    assert sess['qa_applied'] is True
    proc = api._build_processor_from_sess(sess)
    assert proc.smooth_perimeter is False
    assert {round(r['中心线长度(mm)'], 4): r['壁厚(mm)'] for r in sess['perimeter_data']}[0.0] == pytest.approx(2.4)

    # 未完成确认保存第二套工程数据：扩口/压扁/压弯严格门禁拦截，绝不降级读原始数据。
    no_qa_sections, no_qa_rows = _canonical_tube(length=length, count=31,
        ry_fn=lambda _s: 0.0, rz_fn=lambda _s: 0.0, p_fn=lambda s: 80.0 + 20.0 * s / length)
    for section, row in zip(no_qa_sections, no_qa_rows):
        radius = float(row['外径周长(mm)']) / (2 * np.pi)
        section['outer_2d'] = _outline(radius, radius)
    result_noqa = {'sections_full': no_qa_sections, 'wall_thickness_data': no_qa_rows}
    with pytest.raises(ValueError, match='尚未在模型测量页完成确认并保存第二套工程数据'):
        api._init(result_noqa, 'flattening', design)


def test_rfm_api_flattening_defaults_precompute_and_invalid_blocking(tmp_path, monkeypatch):
    import api.rfm as api

    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()

    # 非法几何：A0 < D_eq，预计算 success=True/valid=False，process/generate 400。
    bad_sections, bad_rows = _canonical_tube(
        length=100.0, count=21, ry_fn=lambda _s: 5.0, rz_fn=lambda _s: 7.5,
        p_fn=lambda _s: 200.0,
    )
    bad_design = {'id': 41, 'source_file_name': 'BAD.stp', 'params': {'LL': 100.0, 'L1': 30.0}}
    bad_result = {
        'sections_full': bad_sections,
        'wall_thickness_data': bad_rows,
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': bad_rows, 'centerline_perimeter_data': bad_rows},
        'analysis_quality': {},
    }
    with app.test_request_context():
        init_bad = api._init(bad_result, 'flattening', bad_design).get_json()
    assert init_bad['success'] is True
    assert init_bad['flattening_defaults']['valid'] is False
    assert '报警' in init_bad['flattening_defaults']['warning']
    sid_bad = init_bad['session_id']

    pre_bad = client.post('/api/rfm/flattening-defaults', json={
        'session_id': sid_bad, 'perimeter_offset_mm': 2.0,
    })
    assert pre_bad.status_code == 200
    assert pre_bad.json['success'] is True and pre_bad.json['valid'] is False
    assert '报警' in pre_bad.json['warning']
    assert pre_bad.json['qa_applied'] is True and pre_bad.json['qa_warning'] == ''

    proc_bad = client.post('/api/rfm/process', json={
        'session_id': sid_bad, 'config': {'flattening_ratio': 1.0},
    })
    assert proc_bad.status_code == 400
    assert '报警' in proc_bad.json['message']
    gen_bad = client.post('/api/rfm/generate', json={'session_id': sid_bad})
    assert gen_bad.status_code == 400
    assert '报警' in gen_bad.json['message']

    # 合法几何：默认 ΔP=2.0 / 自动长轴 / K_default，可生成 4 面实体。
    length = 100.0
    valid_sections, valid_rows = _canonical_tube(
        length=length, count=101,
        ry_fn=lambda _s: 0.0, rz_fn=lambda _s: 0.0,
        p_fn=lambda s: 60.0 + 40.0 * s / length,
    )
    for section, row in zip(valid_sections, valid_rows):
        radius = float(row['外径周长(mm)']) / (2 * np.pi)
        section['outer_2d'] = _outline(radius, radius)
    valid_design = {'id': 42, 'source_file_name': 'GOOD.stp', 'params': {'LL': length, 'L1': 30.0}}
    valid_result = {
        'sections_full': valid_sections,
        'wall_thickness_data': valid_rows,
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': valid_rows, 'centerline_perimeter_data': valid_rows},
        'analysis_quality': {},
    }
    with app.test_request_context():
        init_good = api._init(valid_result, 'flattening', valid_design).get_json()
    defaults = init_good['flattening_defaults']
    assert init_good['success'] is True and defaults['valid'] is True
    assert init_good['config']['perimeter_offset_mm'] == pytest.approx(2.0)
    assert init_good['config']['flattening_allowance'] == pytest.approx(0.0)
    assert init_good['config']['flattening_ratio'] == pytest.approx(defaults['default_k'])
    assert init_good['config']['press_axis'] == defaults['press_axis'] == 'z'
    assert defaults['major_axis'] == 'y'
    assert defaults['fixed_major_axis_mm'] == pytest.approx(100.0 / np.pi + 3.0, rel=1e-6)
    sid_good = init_good['session_id']

    # 通过 design_id 路径实时预计算，默认增量 2.0 / 传入值 2.5 生效。
    monkeypatch.setattr(api, 'get_pp_design', lambda design_id, db: valid_design if int(design_id) == 42 else None)
    monkeypatch.setattr(api, 'get_full_analysis', lambda tube_id, db: {'id': 1, 'results': valid_result})
    pre_design = client.post('/api/rfm/flattening-defaults', json={'design_id': 42})
    assert pre_design.status_code == 200, pre_design.get_json()
    assert pre_design.json['success'] is True and pre_design.json['valid'] is True
    assert pre_design.json['perimeter_offset_mm'] == pytest.approx(2.0)
    assert pre_design.json['qa_applied'] is True and pre_design.json['qa_warning'] == ''
    assert pre_design.json['recommended_total_length_mm'] <= pre_design.json['effective_length_mm'] + 1e-9
    assert pre_design.json['recommended_flattening_length_mm'] <= pre_design.json['recommended_total_length_mm'] + 1e-9
    assert pre_design.json['recommended_transition_length_mm'] == pytest.approx(0.0)
    pre_more = client.post('/api/rfm/flattening-defaults', json={
        'design_id': 42, 'perimeter_offset_mm': 2.5,
    })
    assert pre_more.status_code == 200
    assert pre_more.json['perimeter_offset_mm'] == pytest.approx(2.5)
    assert pre_more.json['max_perimeter_adjusted_mm'] == pytest.approx(102.5, abs=1e-6)

    # 增量范围严格 1.0~8.0，越界 400。
    for bad_offset in (0.99, 8.01, True, 'bad'):
        bad_res = client.post('/api/rfm/flattening-defaults', json={
            'session_id': sid_good, 'perimeter_offset_mm': bad_offset,
        })
        assert bad_res.status_code == 400
    for good_offset in (1.0, 8.0):
        good_res = client.post('/api/rfm/flattening-defaults', json={
            'session_id': sid_good, 'perimeter_offset_mm': good_offset,
        })
        assert good_res.status_code == 200 and good_res.json['valid'] is True

    # 按目标 flattening_length=30.0 获取对应保周长允许范围
    fl_pre = client.post('/api/rfm/flattening-defaults', json={
        'session_id': sid_good, 'perimeter_offset_mm': 2.0, 'flattening_length': 30.0,
    })
    assert fl_pre.status_code == 200 and fl_pre.json['valid'] is True
    fl_defaults = fl_pre.json
    chosen_k = fl_defaults['default_k'] + 0.1
    # K 超出允许范围 -> process 400。
    bad_k = client.post('/api/rfm/process', json={
        'session_id': sid_good, 'config': {'flattening_length': 30.0, 'flattening_ratio': fl_defaults['k_max'] + 0.05},
    })
    assert bad_k.status_code == 400 and '允许范围' in bad_k.json['message']

    proc_res = client.post('/api/rfm/process', json={
        'session_id': sid_good,
        'config': {
            'flattening_ratio': chosen_k,
            'flattening_length': 30.0,
            'num_sections': 120,
        },
    })
    assert proc_res.status_code == 200, proc_res.get_json()
    assert proc_res.json['flattening_defaults']['valid'] is True
    assert proc_res.json['qa_warning'] == ''
    gen_res = client.post('/api/rfm/generate', json={'session_id': sid_good})
    assert gen_res.status_code == 200, gen_res.get_json()
    assert gen_res.json['entity']['faces'] == 3
    assert gen_res.json['entity']['solids'] == 1
    assert gen_res.json['entity']['free_edges'] == 0
    assert gen_res.json['entity']['parting_edges'] == 0
    assert gen_res.json['entity']['valid'] is True
    summary = gen_res.json['section_summary']
    assert summary['perimeter_offset_mm'] == pytest.approx(2.0)
    assert summary['flattening_ratio'] == pytest.approx(chosen_k)
    assert summary['default_k'] == pytest.approx(fl_defaults['default_k'])
    assert summary['major_axis'] == 'y'
    assert summary['fixed_major_axis_mm'] == pytest.approx(fl_defaults['fixed_major_axis_mm'])
    assert summary['end_major_axis_mm'] > summary['end_minor_axis_mm']
    assert gen_res.json['qa_applied'] is True
    assert gen_res.json['qa_warning'] == ''


def test_rfm_api_pure_bending_skips_offset_validation_and_uses_round_sections(tmp_path, monkeypatch):
    import api.rfm as api

    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()
    length = 80.0
    ss = np.linspace(0.0, length, 41)
    theta = np.linspace(0.0, 0.35, 41)
    rc = length / 0.35
    positions = np.column_stack((rc * np.sin(theta), rc * (1.0 - np.cos(theta)), np.zeros(41)))
    perimeter = 80.0
    sections = []
    rows = []
    for s_val, pos in zip(ss, positions):
        sections.append({
            'position': pos.tolist(),
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': _outline(perimeter / (2 * np.pi), perimeter / (2 * np.pi)),
            'cumulative_length': float(s_val),
            'perimeter': perimeter,
            'wall_thickness': 2.0,
        })
        rows.append({'中心线长度(mm)': float(s_val), '外径周长(mm)': perimeter, '壁厚(mm)': 2.0})
    design = {'id': 51, 'source_file_name': 'BEND.stp', 'params': {'LL': length, 'L1': 20.0}}
    with app.test_request_context():
        init = api._init(
            {
                'sections_full': sections,
                'wall_thickness_data': rows,
                'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': rows, 'centerline_perimeter_data': rows},
                'analysis_quality': {},
            },
            'bending',
            design,
        ).get_json()
    sid = init['session_id']
    # 纯圆管压弯：无需进行压扁默认值校验，且 offset 不在生成中生效。
    assert client.post('/api/rfm/process', json={
        'session_id': sid,
        'config': {'flattening_executed': False, 'flattening_ratio': 0.2, 'perimeter_offset_mm': 1.0},
    }).status_code == 200
    gen = client.post('/api/rfm/generate', json={'session_id': sid})
    assert gen.status_code == 200, gen.get_json()
    assert gen.json['section_summary']['perimeter_offset_mm'] == pytest.approx(0.0)
    assert gen.json['section_summary']['major_axis'] is None
    radius = perimeter / (2 * np.pi)
    # 纯压弯截面全部为不加增量的圆：通过下载 STEP 不易反查，直接校验 processor 生成轴。
    sess = api._load_sess(sid)
    proc = api._build_processor_from_sess(sess)
    proc.generate_model()
    assert proc.generated_axes == pytest.approx(np.tile([radius, radius], (len(proc.generated_axes), 1)), abs=1e-6)
    assert gen.json['entity']['faces'] == 3
    assert gen.json['entity']['parting_edges'] == 0


def test_flattening_rounding_tolerance_clamp_and_clear_overflow_error():
    from core.rfm.processors import FlatteningProcessor

    perimeter = 100.0
    length = 120.24
    ss = np.linspace(0.0, length, 25)
    sections = [{
        'position': [float(sv), 0.0, 0.0],
        'normal': [1.0, 0.0, 0.0],
        'basis_u': [0.0, 1.0, 0.0],
        'basis_v': [0.0, 0.0, 1.0],
        'outer_2d': _outline(perimeter / (2 * np.pi) + 1.0, perimeter / (2 * np.pi) - 1.0),
        'cumulative_length': float(sv),
        'perimeter': perimeter,
        'wall_thickness': 2.0,
    } for sv in ss]
    rows = [{'中心线长度(mm)': float(sv), '外径周长(mm)': perimeter, '壁厚(mm)': 2.0} for sv in ss]

    proc = FlatteningProcessor()
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    proc.exclude_large_end_straight = False
    proc.flattening_length = 40.0
    proc.transition_length = 30.0
    # 模拟显示舍入导致的 +0.08 mm 轻微超出（<= 0.15 mm）：应自动钳位不报错
    proc.total_length = length + 0.08
    grid, _per, total, fl, tl, _small = proc._ordered_perimeter_from_small_end()
    assert len(grid) > 2
    assert total == pytest.approx(length, abs=1e-6)
    assert fl == pytest.approx(40.0)
    assert tl == pytest.approx(0.0)

    # 真实超限 +2.0 mm：应抛出包含有效总长的清晰中文报错
    proc.total_length = length + 2.0
    with pytest.raises(ValueError, match='超出当前有效总长'):
        proc._ordered_perimeter_from_small_end()

    # 压扁段单独超出整管长度 > 0.15 mm：抛出清晰中文报错
    proc.total_length = length
    proc.flattening_length = length + 5.0
    with pytest.raises(ValueError, match='超出当前有效总长'):
        proc._ordered_perimeter_from_small_end()


def test_blackbox_enforces_major_under_4mm_and_all_stations_perimeter_under_10mm():
    """常规长过渡扩口扁管（模拟 H0A2Z3-DT）：长轴 +3mm <= 4mm，全管每站周长增量 [2, 10]mm，短轴递减、长轴递增。"""
    length = 631.0

    def p_curve(s_val):
        if s_val <= 527.0:
            return 145.0 + 6.0 * (s_val / 527.0)
        u = (s_val - 527.0) / (length - 527.0)
        return 151.0 + (212.77 - 151.0) * (u ** 1.15)

    sections, rows = _canonical_tube(
        length=length, count=160,
        ry_fn=lambda _s: 0.0, rz_fn=lambda _s: 0.0,
        p_fn=p_curve,
    )
    for section in sections:
        radius = p_curve(float(section['cumulative_length'])) / (2.0 * np.pi)
        section['outer_2d'] = _outline(radius, radius)
    sections[-1]['outer_2d'] = _outline(85.0 / 2.0, 50.0 / 2.0)

    proc = FlatteningProcessor()
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    proc.canonical_align = True
    proc.total_length = length
    proc.flattening_length = 200.0
    proc.num_sections = 200
    proc.perimeter_offset_mm = 2.0
    proc.flattening_ratio = None

    grid, dims = proc.canonical_section_dimensions()
    info = proc.flattening_info
    assert info['valid'] is True
    assert info['major_axis_raised_for_minor'] is False
    assert 0.0 < info['default_major_axis_mm'] - 85.0 <= 4.0
    assert info['default_major_axis_mm'] == pytest.approx(88.0, abs=1e-4)
    assert info['default_minor_axis_mm'] < info['start_circle_diameter_mm']

    _grid, per, total, fl, _tl, _small = proc._ordered_perimeter_from_small_end()
    x0 = total - fl
    margins = np.array([ellipse_perimeter(a, b) - float(pm) for (a, b), pm in zip(dims, per)])
    assert float(np.min(margins)) >= 2.0 - 1e-6
    assert float(np.max(margins)) <= 10.0 + 1e-6

    # 圆截面段严格正圆
    mask_circ = grid <= x0 + 1e-9
    assert np.max(np.abs(dims[mask_circ, 0] - dims[mask_circ, 1])) < 1e-8

    # 压扁段短轴严格单调递减，长轴单调不减
    mask_flat = grid >= x0 - 1e-9
    assert np.all(np.diff(dims[mask_flat, 1]) < 0.0)
    assert np.all(np.diff(dims[mask_flat, 0]) >= -1e-9)


def test_flattened_centerline_bending_preserves_exact_blackbox_axes_and_perimeter_bounds():
    """先压扁后沿中心线压弯：各站椭圆与前一道压扁 100% 同源，绝不被四线保凸器改写周长。"""
    from core.entity import checks as entity_checks

    length = 631.0
    n_pts = 160
    s_pts = np.linspace(0.0, length, n_pts)
    # 沿 xOy 平面光滑单向弯曲中心线（小端原点、起始切向 +X、拱起朝 +Y）
    theta = 0.22 * (s_pts / length) ** 1.6
    cx = np.r_[0.0, np.cumsum(np.cos(0.5 * (theta[:-1] + theta[1:])) * np.diff(s_pts))]
    cy = np.r_[0.0, np.cumsum(np.sin(0.5 * (theta[:-1] + theta[1:])) * np.diff(s_pts))]
    positions = np.column_stack([cx, cy, np.zeros_like(cx)])

    def p_curve(s_val):
        if s_val <= 527.0:
            return 145.0 + 6.0 * (s_val / 527.0)
        u = (s_val - 527.0) / (length - 527.0)
        return 151.0 + (212.77 - 151.0) * (u ** 1.15)

    sections = []
    rows = []
    for sv, pos in zip(s_pts, positions):
        pv = float(p_curve(float(sv)))
        rad = pv / (2.0 * np.pi)
        sections.append({
            'position': pos.tolist(),
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': _outline(rad, rad),
            'cumulative_length': float(sv),
            'perimeter': pv,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
        })
        rows.append({'中心线长度(mm)': float(sv), '外径周长(mm)': pv, '壁厚(mm)': 2.0})
    sections[-1]['outer_2d'] = _outline(85.0 / 2.0, 50.0 / 2.0)

    flat = FlatteningProcessor()
    flat.set_session_data(positions, rows)
    flat.set_sections(sections)
    flat.canonical_align = True
    flat.smooth_perimeter = False
    flat.total_length = length
    flat.flattening_length = 200.0
    flat.num_sections = 200
    flat.perimeter_offset_mm = 2.0
    f_grid, f_dims = flat.canonical_section_dimensions()

    bend = BendingProcessor()
    bend.set_session_data(positions, rows)
    bend.set_sections(sections)
    bend.true_centerline = positions
    bend.canonical_align = True
    bend.smooth_perimeter = False
    bend.bending_reference_mode = 'centerline'
    bend.smooth_large_end_isocline = True
    bend.trim_non_monotonic_bend = False
    bend.flattening_executed = True
    bend.flattening_length = 200.0
    bend.num_sections = 200
    bend.perimeter_offset_mm = 2.0
    bend.bend_percent = 100
    bend.generate_model()

    rec = entity_checks.inspect_shape(bend.shape)
    assert rec.faces == 3 and rec.solids == 1 and rec.free_edges == 0 and rec.valid is True
    assert bend.belling_inheritance_info['source'] == 'flattening_qa_perimeter'
    assert bend.isocline_fix_report['perimeter_preserved_for_flattening'] is True
    assert bend.isocline_fix_report['max_delta_p_mm'] == pytest.approx(0.0)

    # 末端长短轴与前一道压扁完全一致（误差 < 1e-3 mm），且保持 +3.00 mm <= 4 mm
    b_dims = np.asarray(bend.generated_axes, float)
    b_grid = np.asarray(bend.generated_stations, float)
    assert 2.0 * b_dims[-1, 0] == pytest.approx(2.0 * f_dims[-1, 0], abs=1e-3)
    assert 2.0 * b_dims[-1, 1] == pytest.approx(2.0 * f_dims[-1, 1], abs=1e-3)
    assert 0.0 < 2.0 * b_dims[-1, 0] - 85.0 <= 4.0

    # 全管每站椭圆周长严格在 [P_db + 2.0, P_db + 10.0] 内
    p_db = np.array([p_curve(float(x)) for x in b_grid])
    p_bend = np.array([ellipse_perimeter(a, b) for a, b in b_dims])
    dp = p_bend - p_db
    assert float(dp.min()) >= 2.0 - 1e-4
    assert float(dp.max()) <= 10.0 + 1e-4
