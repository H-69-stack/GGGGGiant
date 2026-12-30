"""Belling mandrel and cavity tests:
- Cavity remains native 3-face smooth revolution in canonical X-axis.
- Mandrel is derived full-length directly from the cavity curve (strictly equal length, no trimming/extension/fillet).
- Every cross-section satisfies D_mandrel(x) = D_cavity(x) - 2 * t(x) for both:
  * Case 1 (constant): uniform working-section wall thickness (auto-default: data big-end/L1 -> T1 -> T3 -> 2.0)
  * Case 2 (data): Figure-1 per-station wall thickness (no secondary platform regularization; validation-only diagnostic).
"""
import sys
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.rfm.processors import (
    BellingProcessor,
    detect_large_end_straight,
    smooth_perimeter_series,
)
from core.common.solid_geometry import bounds, volume, valid_solid
from core.entity import checks as entity_checks
from core.pp.tube.brep_sections import read_shape
from core.rfm.quality import inspect_solid


def _face_surface_types(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineSurface, GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    types = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        surf_type = BRepAdaptor_Surface(TopoDS.Face_s(exp.Current())).GetType()
        types.append(surf_type)
        exp.Next()
    return types, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_BSplineSurface


def _max_revolution_internal_knot_mult(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineCurve, GeomAbs_SurfaceOfRevolution
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    max_mult = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        surf = BRepAdaptor_Surface(TopoDS.Face_s(exp.Current()))
        if surf.GetType() == GeomAbs_SurfaceOfRevolution:
            basis = surf.BasisCurve()
            if basis.GetType() == GeomAbs_BSplineCurve:
                bs = basis.BSpline()
                for i in range(2, bs.NbKnots()):
                    max_mult = max(max_mult, int(bs.Multiplicity(i)))
        exp.Next()
    return max_mult


def _section_diameter_at_x(shape, x_pos):
    """用 OCCT 垂直 X 轴平面切片实测回转体在 x_pos 处的精确直径。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    pln = gp_Pln(gp_Pnt(float(x_pos), 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0))
    sec = BRepAlgoAPI_Section(shape, pln)
    sec.Build()
    assert sec.IsDone(), f'section failed at x={x_pos}'
    radii = []
    exp = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while exp.More():
        edge = TopoDS.Edge_s(exp.Current())
        curve = BRepAdaptor_Curve(edge)
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        for u in np.linspace(u0, u1, 25):
            pt = curve.Value(float(u))
            radii.append(float(np.hypot(pt.Y(), pt.Z())))
        exp.Next()
    assert radii, f'no section points at x={x_pos}'
    return 2.0 * float(np.median(radii))


def profile():
    # s=0 large end (r_out=20, t=2.0), s=60 small end (r_out=14, t=2.6)
    return [
        {'中心线长度(mm)': s, '外径周长(mm)': 2 * np.pi * (20 - 0.1 * s), '壁厚(mm)': 2 + 0.01 * s}
        for s in (0.0, 10.0, 20.0, 60.0)
    ]


def test_mandrel_derived_full_length_from_cavity_data_mode(tmp_path):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    assert p.wall_thickness_source == 'data'
    assert p.regularize_wall_thickness is False
    assert p.exclude_large_end_straight is False
    # 即使外部赋值旧参数，也必须基于扩口型腔全长生成
    p.belling_length = 15.35
    p.length_allowance = 12.0
    p.match_cavity_length = False
    p.generate_mandrel()
    p.generate_cavity_model()

    # 小端 x=0: r_out=14, t=2.6 -> r_in=11.4; 大端 x=60: r_out=20, t=2.0 -> r_in=18.0
    r_small, r_large = 11.4, 18.0
    assert volume(p.shape) == pytest.approx(np.pi * 60.0 * (r_small**2 + r_small * r_large + r_large**2) / 3.0, rel=1e-7)
    lo_m, hi_m = bounds(p.shape)
    lo_c, hi_c = bounds(p.cavity_shape)
    assert lo_m[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_m[0] == pytest.approx(60.0)
    assert lo_c[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_c[0] == pytest.approx(60.0)

    info = p.mandrel_profile
    assert info['derived_from_cavity'] is True
    assert info['match_cavity_length'] is True
    assert info['profile_interval_mm'] == pytest.approx([0.0, 60.0])
    assert info['model_length_mm'] == pytest.approx(60.0)
    assert info['extension_length_mm'] == pytest.approx(0.0)
    assert info['transition_length_mm'] == pytest.approx(0.0)
    assert info['extended_end'] is None
    assert info['diameters_mm'][0] == pytest.approx(2.0 * r_small)
    assert info['diameters_mm'][-1] == pytest.approx(2.0 * r_large)

    # 芯轴与型腔均为严格 3 面实体
    m_types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(m_types) == 3 and m_types.count(geom_plane) == 2
    rec_c = entity_checks.inspect_shape(p.cavity_shape)
    assert rec_c.faces == 3 and rec_c.solids == 1 and rec_c.valid is True
    assert rec_c.free_edges == 0 and rec_c.parting_edges == 0
    assert inspect_solid(p.cavity_shape)['status'] == 'ok'

    # 导出回读后任意截面满足 D_cavity(x) - D_mandrel(x) == 2 * t(x)
    m_path = tmp_path / 'mandrel.step'
    c_path = tmp_path / 'cavity.step'
    m_path.write_bytes(p.get_step_bytes())
    c_path.write_bytes(p.get_cavity_step_bytes())
    m_solid = valid_solid(read_shape(m_path))
    c_solid = valid_solid(read_shape(c_path))
    assert volume(m_solid) == pytest.approx(volume(p.shape), rel=1e-7)
    for x in (0.5, 10.0, 25.0, 40.0, 59.5):
        s_orig = 60.0 - x
        t_exp = 2.0 + 0.01 * s_orig
        d_cav = _section_diameter_at_x(c_solid, x)
        d_man = _section_diameter_at_x(m_solid, x)
        assert abs((d_cav - d_man) - 2.0 * t_exp) < 1e-4


def test_mandrel_constant_wall_exact_radial_offset_on_curved_cavity(tmp_path):
    """情况1（统一壁厚）：曲线型腔回读后任意截面满足 |D_cav(x) - D_man(x) - 2*t0| < 1e-4 mm。"""
    rows = []
    for s in np.arange(0.0, 241.0, 2.0):
        r = 38.0 - 0.08 * s + 1.8 * np.sin(s / 240.0 * np.pi)
        rows.append({'中心线长度(mm)': float(s), '外径周长(mm)': float(2.0 * np.pi * r), '壁厚(mm)': 2.4 - 0.002 * s})
    t0 = 1.85

    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.wall_thickness_source = 'constant'
    p.wall_thickness = t0
    p.belling_length = 40.0  # 应被忽略，全长等长
    p.length_allowance = 30.0
    p.match_cavity_length = False
    p.generate_mandrel()
    p.generate_cavity_model()

    info = p.mandrel_profile
    assert info['derived_from_cavity'] is True
    assert info['model_length_mm'] == pytest.approx(p.cavity_profile['model_length_mm'])
    assert info['extension_length_mm'] == pytest.approx(0.0)
    assert info['transition_length_mm'] == pytest.approx(0.0)
    assert info['wall_thickness_source'] == 'constant'

    m_types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(m_types) == 3 and m_types.count(geom_plane) == 2
    assert _max_revolution_internal_knot_mult(p.shape) <= 1

    m_path = tmp_path / 'mandrel_const.step'
    c_path = tmp_path / 'cavity_const.step'
    m_path.write_bytes(p.get_step_bytes())
    c_path.write_bytes(p.get_cavity_step_bytes())
    m_solid = valid_solid(read_shape(m_path))
    c_solid = valid_solid(read_shape(c_path))
    total_len = bounds(c_solid)[1][0]
    assert bounds(m_solid)[1][0] == pytest.approx(total_len, abs=1e-5)

    for frac in (0.01, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99):
        x = total_len * frac
        d_cav = _section_diameter_at_x(c_solid, x)
        d_man = _section_diameter_at_x(m_solid, x)
        assert abs((d_cav - d_man) - 2.0 * t0) < 1e-4, f'x={x}: d_cav={d_cav}, d_man={d_man}, diff={d_cav - d_man}'


def test_mandrel_reversed_small_end_keeps_full_length_and_three_faces(tmp_path):
    # 小端位于 s=0（r_out=14），大端位于 s=80（r_out=22）
    rev_rows = [
        {'中心线长度(mm)': 0.0, '外径周长(mm)': 2 * np.pi * 14.0, '壁厚(mm)': 1.5},
        {'中心线长度(mm)': 20.0, '外径周长(mm)': 2 * np.pi * 18.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 80.0, '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.5},
    ]
    p = BellingProcessor()
    p.set_session_data(None, rev_rows)
    p.wall_thickness_source = 'data'
    p.generate_mandrel()
    p.generate_cavity_model()
    valid_solid(p.shape)
    assert bounds(p.shape)[0][0] == pytest.approx(0.0, abs=1e-6)
    assert bounds(p.shape)[1][0] == pytest.approx(80.0)
    assert bounds(p.cavity_shape)[1][0] == pytest.approx(80.0)
    info = p.mandrel_profile
    assert info['diameters_mm'][0] == pytest.approx(2.0 * (14.0 - 1.5))
    assert info['diameters_mm'][-1] == pytest.approx(2.0 * (22.0 - 2.5))
    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3 and types.count(geom_plane) == 2

    m_path = tmp_path / 'mandrel_rev.step'
    c_path = tmp_path / 'cavity_rev.step'
    m_path.write_bytes(p.get_step_bytes())
    c_path.write_bytes(p.get_cavity_step_bytes())
    m_solid = valid_solid(read_shape(m_path))
    c_solid = valid_solid(read_shape(c_path))
    assert abs((_section_diameter_at_x(c_solid, 20.0) - _section_diameter_at_x(m_solid, 20.0)) - 4.0) < 1e-4


def test_belling_excludes_large_end_straight_from_metadata_marker_and_geometric():
    # 0~10 mm 为大径等截面直管段（OD=44, t=2），10~60 mm 逐渐缩径到 OD=32, t=2
    rows = []
    for s in np.arange(0.0, 61.0, 2.0):
        od = 44.0 if s <= 10.0 else 44.0 - 12.0 * ((s - 10.0) / 50.0)
        rows.append({'中心线长度(mm)': float(s), '外径周长(mm)': float(np.pi * od), '壁厚(mm)': 2.0})

    ls_geo, src_geo = detect_large_end_straight(rows)
    assert src_geo == 'geometric' and ls_geo == pytest.approx(10.0)

    marked_rows = [dict(r, end_straight_segment=(r['中心线长度(mm)'] <= 10.0)) for r in rows]
    ls_mk, src_mk = detect_large_end_straight(marked_rows)
    assert src_mk == 'marker' and ls_mk == pytest.approx(10.0)

    ls_md, src_md = detect_large_end_straight(rows, end_straight_segments={'large_end': {'detected': True, 'length_mm': 8.375}})
    assert src_md == 'metadata' and ls_md == pytest.approx(8.375)

    # 开启剔除：芯轴与型腔严格等长 50 mm
    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.exclude_large_end_straight = True
    p.belling_length = 25.0  # 忽略旧截短参数
    p.generate_mandrel()
    p.generate_cavity_model()
    assert p.mandrel_profile['large_end_straight_mm'] == pytest.approx(10.0)
    assert p.mandrel_profile['model_length_mm'] == pytest.approx(50.0)
    assert p.cavity_profile['model_length_mm'] == pytest.approx(50.0)
    assert bounds(p.shape)[1][0] == pytest.approx(50.0)
    assert bounds(p.cavity_shape)[1][0] == pytest.approx(50.0)

    # 关闭剔除：芯轴与型腔严格等长 60 mm
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.exclude_large_end_straight = False
    q.generate_mandrel()
    q.generate_cavity_model()
    assert q.mandrel_profile['large_end_straight_mm'] == pytest.approx(0.0)
    assert q.mandrel_profile['model_length_mm'] == pytest.approx(60.0)
    assert q.cavity_profile['model_length_mm'] == pytest.approx(60.0)


def test_smooth_perimeter_preserves_endpoints_and_bounds_radial_deviation():
    s = np.arange(0.0, 101.0, 1.0)
    r_true = 20.0 - 0.05 * s + 0.0002 * s * s
    p_exact = 2.0 * np.pi * r_true
    assert np.allclose(smooth_perimeter_series(s, p_exact), p_exact, atol=1e-9)

    rng = np.random.default_rng(42)
    noise = rng.normal(0.0, 0.06, size=s.shape)
    noise[0] = 0.0
    noise[-1] = 0.0
    p_noisy = 2.0 * np.pi * (r_true + noise)
    p_sm = smooth_perimeter_series(s, p_noisy, max_radial_dev_mm=0.03)
    assert p_sm[0] == pytest.approx(p_noisy[0])
    assert p_sm[-1] == pytest.approx(p_noisy[-1])
    radial_diff = np.abs(p_sm - p_noisy) / (2.0 * np.pi)
    assert float(np.max(radial_diff)) <= 0.03 + 1e-12
    assert float(np.std(np.diff(p_sm, 2))) < float(np.std(np.diff(p_noisy, 2)))


def test_missing_wall_cannot_silently_create_solid_tube_outer_form_as_mandrel():
    rows = profile()
    rows[1]['壁厚(mm)'] = None
    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.wall_thickness_source = 'data'
    with pytest.raises(ValueError, match='壁厚'):
        p.generate_mandrel()
    p.wall_thickness_source = 'constant'
    p.wall_thickness = 100
    with pytest.raises(ValueError, match='半径'):
        p.generate_mandrel()


def _saved_data(rows, choice='auto'):
    return {
        'version': 1,
        'profile_choice': choice,
        'centerline_perimeter_data': [dict(r) for r in rows],
        'wall_thickness_data': [dict(r) for r in rows],
    }


@pytest.mark.parametrize('mold_enabled', [False, True])
def test_all_belling_outputs_survive_generation_download_save_and_reload(tmp_path, monkeypatch, mold_enabled):
    import api.rfm as api
    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()
    rows_prof = profile()
    with app.test_request_context():
        init = api._init({'centerline_perimeter_data': rows_prof, 'saved_process_data': _saved_data(rows_prof)}, 'belling').get_json()
    sid = init['session_id']
    assert init['config']['wall_thickness_source'] == 'data'
    assert init['config']['match_cavity_length'] is True
    assert init['config']['exclude_large_end_straight'] is False
    assert init['default_entity_route'] == 'native'
    # 传入旧字段 belling_length / match_cavity_length / length_allowance 应兼容 200 不报错
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'belling_length': 15.35, 'match_cavity_length': False, 'length_allowance': 10.0,
        'mold_enabled': mold_enabled, 'mold_margin': 8}}).status_code == 200
    main = client.post('/api/rfm/generate', json={'session_id': sid})
    assert main.status_code == 200, main.json
    assert main.json['model_kind'] == ('mold' if mold_enabled else 'mandrel')
    if not mold_enabled:
        assert main.json['entity']['route'] == 'native'
        assert main.json['entity']['faces'] == 3
        assert client.get('/api/rfm/download-mandrel/' + sid).status_code == 200
    mandrel = client.post('/api/rfm/generate-mandrel', json={'session_id': sid})
    assert mandrel.status_code == 200, mandrel.json
    assert mandrel.json['model_kind'] == 'mandrel'
    assert mandrel.json['mold_info'] is None
    assert mandrel.json['entity']['route'] == 'native'
    assert mandrel.json['entity']['faces'] == 3

    before_path = api._load_sess(sid)['mandrel_step_path']
    before_bytes = Path(before_path).read_bytes()
    cavity = client.post('/api/rfm/generate-cavity', json={'session_id': sid})
    assert cavity.status_code == 200, cavity.json
    assert cavity.json['entity']['route'] == 'native'
    assert cavity.json['entity']['faces'] == 3
    assert cavity.json['entity']['parting_edges'] == 0
    assert cavity.json['entity']['free_edges'] == 0
    persisted = api._load_sess(sid)
    assert Path(persisted['mandrel_step_path']).read_bytes() == before_bytes

    for kind in ('mandrel', 'cavity'):
        downloaded = client.get('/api/rfm/download-' + kind + '/' + sid)
        assert downloaded.status_code == 200
        path = tmp_path / (kind + '.step')
        path.write_bytes(downloaded.data)
        solid = valid_solid(read_shape(path))
        assert bounds(solid)[1][0] == pytest.approx(60.0)
        assert client.get('/api/rfm/preview-' + kind + '/' + sid).status_code == 200

    assert client.post('/api/rfm/save', json={'session_id': sid}).status_code == 200
    assert client.get('/api/rfm/download/' + sid).status_code == 200
    # 修改参数使原产物失效
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'wall_thickness_source': 'constant', 'wall_thickness': 1.8}}).status_code == 200
    for route in ('download/', 'download-mandrel/', 'download-cavity/'):
        assert client.get('/api/rfm/' + route + sid).status_code == 400
    const_mandrel = client.post('/api/rfm/generate-mandrel', json={'session_id': sid})
    assert const_mandrel.status_code == 200, const_mandrel.json
    assert const_mandrel.json['belling_profile']['wall_thickness_source'] == 'constant'
    const_dl = client.get('/api/rfm/download-mandrel/' + sid)
    assert const_dl.status_code == 200
    const_path = tmp_path / 'mandrel_const.step'
    const_path.write_bytes(const_dl.data)
    assert bounds(valid_solid(read_shape(const_path)))[1][0] == pytest.approx(60.0)


def test_design_modified_wall_thickness_and_working_wall_priority(tmp_path, monkeypatch):
    import api.pp as pp_api
    import api.rfm as rfm_api

    monkeypatch.setattr(rfm_api, '_SESS_DIR', str(tmp_path))
    cp = [
        {'中心线长度(mm)': 0.0, '外径周长(mm)': 2 * np.pi * 20.0, '壁厚(mm)': 1.2, 'x_length': 40.0},
        {'中心线长度(mm)': 20.0, '外径周长(mm)': 2 * np.pi * 18.0, '壁厚(mm)': 1.2, 'x_length': 36.0},
        {'中心线长度(mm)': 60.0, '外径周长(mm)': 2 * np.pi * 16.0, '壁厚(mm)': 1.2, 'x_length': 32.0},
    ]
    mod_wt = [
        {'中心线长度(mm)': 0.0, '壁厚(mm)': 1.2, '修改后壁厚(mm)': 1.85, '外径周长(mm)': 2 * np.pi * 20.0},
        {'中心线长度(mm)': 20.0, '壁厚(mm)': 1.2, '修改后壁厚(mm)': 1.45, '外径周长(mm)': 2 * np.pi * 18.0},
        {'中心线长度(mm)': 60.0, '壁厚(mm)': 1.2, '修改后壁厚(mm)': 1.20, '外径周长(mm)': 2 * np.pi * 16.0},
    ]
    merged = pp_api._merge_modified_wt_into_cp(cp, mod_wt)
    assert merged[0]['壁厚(mm)'] == pytest.approx(1.85)
    assert merged[0]['原始壁厚(mm)'] == pytest.approx(1.2)
    assert merged[0]['x_length'] == pytest.approx(40.0)

    app = Flask(__name__)
    app.register_blueprint(rfm_api.rfm_bp)
    with app.test_request_context():
        legacy_design = {
            'id': 9,
            'centerline_perimeter_data': cp,
            'params': {'T1': 1.5, 'T3': 1.6, 'L1': 15.0, '壁厚数据': mod_wt},
        }
        init = rfm_api._init({'centerline_perimeter_data': cp, 'saved_process_data': _saved_data(cp)}, 'belling', legacy_design).get_json()
    assert init['config']['wall_thickness_source'] == 'data'
    # 优先级 1：图1装配并覆盖修改后壁厚的大径端 L1 工作段值 1.85（而非 T1=1.5 或 T3=1.6）
    assert init['config']['wall_thickness'] == pytest.approx(1.85)
    assert init['default_working_wall_thickness'] == pytest.approx(1.85)
    sess = rfm_api._load_sess(init['session_id'])
    assert sess['perimeter_data'][0]['壁厚(mm)'] == pytest.approx(1.85)

    # 优先级 2：无逐站壁厚时优先取 T1
    no_wall_cp = [{'中心线长度(mm)': 0.0, '外径周长(mm)': 120.0}, {'中心线长度(mm)': 40.0, '外径周长(mm)': 100.0}]
    with app.test_request_context():
        init_t1 = rfm_api._init(
            {'centerline_perimeter_data': no_wall_cp, 'saved_process_data': _saved_data(no_wall_cp)},
            'belling',
            {'params': {'T1': 1.45, 'T3': 1.6}},
        ).get_json()
    assert init_t1['config']['wall_thickness_source'] == 'constant'
    assert init_t1['config']['wall_thickness'] == pytest.approx(1.45)

    # 优先级 3：无逐站壁厚且无 T1 时回退 T3
    with app.test_request_context():
        init_t3 = rfm_api._init(
            {'centerline_perimeter_data': no_wall_cp, 'saved_process_data': _saved_data(no_wall_cp)},
            'belling',
            {'params': {'T3': 1.6}},
        ).get_json()
    assert init_t3['config']['wall_thickness'] == pytest.approx(1.6)

    # 优先级 4：均无时兜底 2.0
    assert rfm_api._resolve_belling_working_wall_thickness(no_wall_cp, {'params': {}}) == pytest.approx(2.0)

    with pytest.raises(ValueError, match='壁厚来源'):
        rfm_api._config({'wall_thickness_source': 'unknown'})


def test_data_mandrel_skips_platform_regularization_and_records_validation(tmp_path):
    """情况2：关闭二次平台规整，直接使用图1逐站壁厚；规整结果仅写入 wall_thickness_validation。"""
    rows = []
    for index in range(458):
        s = float(index)
        if s <= 125.0:
            thickness = 1.241
        elif s < 262.0:
            thickness = 1.241 + (0.94 - 1.241) * (s - 125.0) / 137.0
        else:
            thickness = 0.94
        outer_radius = 30.0 - 0.03 * s
        rows.append({
            '中心线长度(mm)': s,
            '外径周长(mm)': float(2.0 * np.pi * outer_radius),
            '壁厚(mm)': float(thickness),
        })
    raw_snapshot = [row['壁厚(mm)'] for row in rows]

    p = BellingProcessor()
    p.set_session_data(None, rows)
    assert p.wall_thickness_source == 'data'
    assert p.regularize_wall_thickness is False
    p.generate_mandrel()
    p.generate_cavity_model()
    info = p.mandrel_profile

    assert info['wall_thickness_regularization'] is None
    assert info['wall_thickness_validation'] is not None
    assert info['wall_thickness_validation']['mode'] == 'validation_only'
    assert info['wall_thickness_validation']['applied_to_geometry'] is False
    assert info['wall_thickness_validation']['regularization_available'] is True
    assert info['wall_thickness_validation']['max_abs_diff_mm'] > 0.02

    # 输入行未改动，建模实际使用的壁厚严格等于图1逐站壁厚（未被拉平到 T1=1.2/T2=0.9）
    assert [row['壁厚(mm)'] for row in rows] == raw_snapshot
    stations = np.asarray(info['stations_mm'], float)
    cavity_len = info['cavity_length_mm']
    expected_wall = np.interp(cavity_len - stations, np.arange(len(rows)), raw_snapshot)
    assert np.allclose(info['wall_thickness_mm'], expected_wall, atol=1e-9)

    # 导出回读 STEP 多截面核验 D_cavity(x) - D_mandrel(x) == 2 * t_raw(x)
    m_path = tmp_path / 'mandrel_var_wall.step'
    c_path = tmp_path / 'cavity_var_wall.step'
    m_path.write_bytes(p.get_step_bytes())
    c_path.write_bytes(p.get_cavity_step_bytes())
    m_solid = valid_solid(read_shape(m_path))
    c_solid = valid_solid(read_shape(c_path))
    assert bounds(m_solid)[1][0] == pytest.approx(bounds(c_solid)[1][0], abs=1e-5)
    for x in (5.0, 100.0, 220.0, 350.0, 450.0):
        t_exp = float(np.interp(cavity_len - x, np.arange(len(rows)), raw_snapshot))
        d_cav = _section_diameter_at_x(c_solid, x)
        d_man = _section_diameter_at_x(m_solid, x)
        assert abs((d_cav - d_man) - 2.0 * t_exp) <= 0.02, f'x={x}: diff={d_cav - d_man}, expected={2.0 * t_exp}'

    # 若外部显式打开兼容开关，则仍可应用规整
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.regularize_wall_thickness = True
    q.generate_mandrel()
    assert q.mandrel_profile['wall_thickness_regularization']['applied'] is True
    assert volume(p.shape) != pytest.approx(volume(q.shape))


def test_rfm_bridge_rejects_volume_explosion(tmp_path, monkeypatch):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from core.common.solid_geometry import step_bytes
    from core.entity import rfm_bridge

    small = BRepPrimAPI_MakeCylinder(10.0, 50.0).Shape()
    huge = BRepPrimAPI_MakeCylinder(50.0, 50.0).Shape()
    huge_step = tmp_path / 'huge.step'
    huge_step.write_bytes(step_bytes(huge))

    def fake_pipe(*_args, **_kwargs):
        raise RuntimeError('mock pipe fail')

    def fake_selfref(_src, out_step, *_args, **_kwargs):
        Path(out_step).write_bytes(huge_step.read_bytes())
        return {
            'info': {'route': 'selfref', 'faces': 4, 'edges': 12, 'solids': 1, 'free_edges': 0, 'parting_edges': 2, 'valid': True, 'volume_after': volume(huge)},
            'step': out_step,
        }

    monkeypatch.setattr(rfm_bridge, '_build_pipe', fake_pipe)
    monkeypatch.setattr(rfm_bridge, '_build_selfref', fake_selfref)
    with pytest.raises(RuntimeError, match='体积严重失真'):
        rfm_bridge.convert_shape(small, 'belling', kind='mandrel', keep_dir=str(tmp_path))
