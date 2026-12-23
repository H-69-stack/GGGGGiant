"""Belling mandrel and cavity: 3-face mandrel, 4-face native cavity, canonical X-axis,
large-end straight trimming, junction fillet, perimeter smoothing, and modified wall-thickness flow.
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


def profile():
    # Deliberately sparse: the fractional end must be interpolated, not snapped.
    return [
        {'中心线长度(mm)': s, '外径周长(mm)': 2 * np.pi * (20 - 0.1 * s), '壁厚(mm)': 2 + 0.01 * s}
        for s in (0.0, 10.0, 20.0, 60.0)
    ]


def test_mandrel_default_uses_canonical_x_and_short_three_face_solid(tmp_path):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    assert p.match_cavity_length is False
    assert p.exclude_large_end_straight is True
    assert p.wall_thickness_source == 'data'
    p.belling_length = 15.35
    p.generate_mandrel()
    p.generate_cavity_model()

    r0, r1 = 18.0, 18.0 - 0.11 * 15.35
    assert volume(p.shape) == pytest.approx(np.pi * 15.35 * (r0 * r0 + r0 * r1 + r1 * r1) / 3.0, rel=1e-7)
    lo_m, hi_m = bounds(p.shape)
    lo_c, hi_c = bounds(p.cavity_shape)
    assert lo_m[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_m[0] == pytest.approx(15.35)
    assert lo_c[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_c[0] == pytest.approx(60.0)

    # 小端在 x=0，大端在 x=+L；短芯轴 3 面，型腔原生 4 面
    assert p.mandrel_profile['coordinates'] == 'canonical_x'
    assert p.mandrel_profile['match_cavity_length'] is False
    assert p.mandrel_profile['extended_end'] is None
    assert p.mandrel_profile['diameters_mm'][0] == pytest.approx(2.0 * r1)
    assert p.mandrel_profile['diameters_mm'][-1] == pytest.approx(2.0 * r0)

    m_types, _, geom_plane, geom_bspline = _face_surface_types(p.shape)
    assert len(m_types) == 3
    assert m_types.count(geom_plane) == 2

    rec_c = entity_checks.inspect_shape(p.cavity_shape)
    assert rec_c.faces == 3
    assert rec_c.solids == 1
    assert rec_c.valid is True
    assert rec_c.free_edges == 0
    assert rec_c.parting_edges == 0
    c_types, _, c_plane, _ = _face_surface_types(p.cavity_shape)
    assert len(c_types) == 3
    assert c_types.count(c_plane) == 2
    q_c = inspect_solid(p.cavity_shape)
    assert q_c['status'] == 'ok'
    assert q_c['max_lateral_seam_deg'] == pytest.approx(0.0, abs=1e-6)

    path = tmp_path / 'mandrel.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert volume(reread) == pytest.approx(volume(p.shape), rel=1e-7)

    cpath = tmp_path / 'cavity.step'
    cav_bytes = p.get_cavity_step_bytes()
    cpath.write_bytes(cav_bytes)
    assert any(tok in cav_bytes for tok in (b'SURFACE_OF_REVOLUTION', b'CONICAL_SURFACE', b'CYLINDRICAL_SURFACE'))
    reread_c = entity_checks.inspect_shape(read_shape(cpath))
    assert reread_c.faces == 3 and reread_c.solids == 1 and reread_c.free_edges == 0 and reread_c.parting_edges == 0


def test_mandrel_constant_wall_and_allowance_keeps_three_faces():
    p = BellingProcessor()
    p.set_session_data(None, profile())
    p.belling_length = 15.35
    p.length_allowance = 3.2
    p.wall_thickness_source = 'constant'
    p.wall_thickness = 1.5
    p.generate_mandrel()
    info = p.mandrel_profile
    assert info['match_cavity_length'] is False
    assert info['profile_interval_mm'] == pytest.approx([3.2, 18.55])
    assert info['model_length_mm'] == pytest.approx(18.55)
    assert info['extended_end'] == 'end'
    # 延伸后仍然保持严格 3 面实体（1 侧面 + 2 平面端盖）且母线全内部节点 mult <= 1
    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2
    assert _max_revolution_internal_knot_mult(p.shape) <= 1
    assert info['diameters_mm'][0] == pytest.approx(info['diameters_mm'][1])
    assert info['diameters_mm'][-1] == pytest.approx(37.0)


def test_mandrel_match_cavity_length_straight_extension_three_face_with_fillet(tmp_path):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    p.belling_length = 15.35
    p.wall_thickness_source = 'data'
    p.match_cavity_length = True
    p.generate_mandrel()
    p.generate_cavity_model()
    lo_m, hi_m = bounds(p.shape)
    lo_c, hi_c = bounds(p.cavity_shape)
    assert lo_m[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_m[0] == pytest.approx(60.0)
    assert lo_c[0] == pytest.approx(0.0, abs=1e-6)
    assert hi_c[0] == pytest.approx(60.0)

    info = p.mandrel_profile
    assert info['match_cavity_length'] is True
    assert info['cavity_length_mm'] == pytest.approx(60.0)
    assert info['model_length_mm'] == pytest.approx(60.0)
    assert info['extended_end'] == 'end'
    assert info['extension_length_mm'] == pytest.approx(60.0 - 15.35)
    assert 0.2 <= info['transition_length_mm'] <= 4.0 + 1e-6

    r0, r1 = 18.0, 18.0 - 0.11 * 15.35
    assert info['extension_diameter_mm'] == pytest.approx(2.0 * r1)
    stations = np.array(info['stations_mm'])
    diams = np.array(info['diameters_mm'])
    assert np.allclose(diams[stations <= 60.0 - 15.35 + 1e-9], 2.0 * r1, atol=1e-9)

    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2
    assert _max_revolution_internal_knot_mult(p.shape) <= 1

    # 解析直线圆台+圆柱体积与含 4 mm 极短圆角体积偏差极小（< 0.05%）
    analytical_vol = (np.pi * 15.35 * (r0 * r0 + r0 * r1 + r1 * r1) / 3.0) + (np.pi * r1 * r1 * (60.0 - 15.35))
    assert abs(volume(p.shape) - analytical_vol) / analytical_vol < 5e-4

    path = tmp_path / 'mandrel_extended.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert bounds(reread)[1][0] == pytest.approx(60.0)
    assert abs(volume(reread) - volume(p.shape)) / volume(p.shape) < 1e-6
    assert _max_revolution_internal_knot_mult(reread) <= 1


def test_mandrel_match_cavity_length_allowance_and_reversed_small_end(tmp_path):
    # 小端位于 s=0（r_inner = 12），大端位于 s=20（r_inner = 20），全长 80 mm
    rev_rows = [
        {'中心线长度(mm)': 0.0, '外径周长(mm)': 2 * np.pi * 14.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 10.0, '外径周长(mm)': 2 * np.pi * 17.5, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 20.0, '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 80.0, '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.0},
    ]
    p = BellingProcessor()
    p.set_session_data(None, rev_rows)
    p.belling_length = 20.0
    p.wall_thickness_source = 'constant'
    p.wall_thickness = 2.0
    p.match_cavity_length = True
    p.generate_mandrel()
    valid_solid(p.shape)
    lo, hi = bounds(p.shape)
    assert lo[0] == pytest.approx(0.0, abs=1e-6)
    assert hi[0] == pytest.approx(80.0)

    info = p.mandrel_profile
    assert info['extended_end'] == 'start'
    assert info['extension_length_mm'] == pytest.approx(60.0)
    assert info['extension_diameter_mm'] == pytest.approx(24.0)
    assert info['profile_interval_mm'] == pytest.approx([60.0, 80.0])
    assert info['diameters_mm'][0] == pytest.approx(24.0)
    assert info['diameters_mm'][-1] == pytest.approx(40.0)
    stations = np.array(info['stations_mm'])
    diams = np.array(info['diameters_mm'])
    assert np.allclose(diams[stations <= 60.0 + 1e-9], 24.0, atol=1e-9)

    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2
    assert _max_revolution_internal_knot_mult(p.shape) <= 1

    path = tmp_path / 'mandrel_reversed.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert abs(volume(reread) - volume(p.shape)) / volume(p.shape) < 1e-6
    assert _max_revolution_internal_knot_mult(reread) <= 1


def test_belling_excludes_large_end_straight_from_metadata_marker_and_geometric():
    # 构造 0~10 mm 为大径等截面直管段（OD=44, t=2），10~60 mm 逐渐缩径到 OD=32, t=2
    rows = []
    for s in np.arange(0.0, 61.0, 2.0):
        od = 44.0 if s <= 10.0 else 44.0 - 12.0 * ((s - 10.0) / 50.0)
        rows.append({'中心线长度(mm)': float(s), '外径周长(mm)': float(np.pi * od), '壁厚(mm)': 2.0})

    # 1) geometric 兜底
    ls_geo, src_geo = detect_large_end_straight(rows)
    assert src_geo == 'geometric'
    assert ls_geo == pytest.approx(10.0)

    # 2) marker 标记优先
    marked_rows = [dict(r, end_straight_segment=(r['中心线长度(mm)'] <= 10.0)) for r in rows]
    ls_mk, src_mk = detect_large_end_straight(marked_rows)
    assert src_mk == 'marker'
    assert ls_mk == pytest.approx(10.0)

    # 3) metadata 最高优先（例如精确 8.375 mm）
    ls_md, src_md = detect_large_end_straight(rows, end_straight_segments={'large_end': {'detected': True, 'length_mm': 8.375}})
    assert src_md == 'metadata'
    assert ls_md == pytest.approx(8.375)

    # 4) 默认开启剔除：总长 60 - 10 = 50 mm，扩口段 25 - 10 = 15 mm
    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.belling_length = 25.0
    p.match_cavity_length = False
    p.generate_mandrel()
    p.generate_cavity_model()
    assert p.mandrel_profile['large_end_straight_mm'] == pytest.approx(10.0)
    assert p.mandrel_profile['model_length_mm'] == pytest.approx(15.0)
    assert p.cavity_profile['model_length_mm'] == pytest.approx(50.0)
    assert bounds(p.shape)[1][0] == pytest.approx(15.0)
    assert bounds(p.cavity_shape)[1][0] == pytest.approx(50.0)

    # 5) 关闭开关后保留全部长度 25 / 60 mm
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.belling_length = 25.0
    q.exclude_large_end_straight = False
    q.generate_mandrel()
    q.generate_cavity_model()
    assert q.mandrel_profile['large_end_straight_mm'] == pytest.approx(0.0)
    assert q.mandrel_profile['model_length_mm'] == pytest.approx(25.0)
    assert q.cavity_profile['model_length_mm'] == pytest.approx(60.0)


def test_smooth_perimeter_preserves_endpoints_and_bounds_radial_deviation():
    s = np.arange(0.0, 101.0, 1.0)
    r_true = 20.0 - 0.05 * s + 0.0002 * s * s
    p_exact = 2.0 * np.pi * r_true
    # 二次光滑曲线应零失真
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
    # 高频锯齿明显下降
    assert float(np.std(np.diff(p_sm, 2))) < float(np.std(np.diff(p_noisy, 2)))


@pytest.mark.parametrize('length', [0, 61])
def test_mandrel_invalid_length_fails(length):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    p.belling_length = length
    with pytest.raises(ValueError, match='扩口长度'):
        p.generate_mandrel()


def test_missing_wall_cannot_silently_create_solid_tube_outer_form_as_mandrel():
    rows = profile()
    rows[1]['壁厚(mm)'] = None
    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.belling_length = 15
    p.wall_thickness_source = 'data'
    with pytest.raises(ValueError, match='壁厚'):
        p.generate_mandrel()
    p.wall_thickness_source = 'constant'
    p.wall_thickness = 100
    with pytest.raises(ValueError, match='半径'):
        p.generate_mandrel()


@pytest.mark.parametrize('mold_enabled', [False, True])
def test_all_belling_outputs_survive_generation_download_save_and_reload(tmp_path, monkeypatch, mold_enabled):
    import api.rfm as api
    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()
    with app.test_request_context():
        init = api._init({'centerline_perimeter_data': profile()}, 'belling').get_json()
    sid = init['session_id']
    assert init['config']['wall_thickness_source'] == 'data'
    assert init['config']['match_cavity_length'] is False
    assert init['config']['exclude_large_end_straight'] is True
    assert init['default_entity_route'] == 'native'
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'belling_length': 15.35, 'mold_enabled': mold_enabled, 'mold_margin': 8}}).status_code == 200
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

    before = api._load_sess(sid)['mandrel_step_bytes_b64']
    cavity = client.post('/api/rfm/generate-cavity', json={'session_id': sid})
    assert cavity.status_code == 200, cavity.json
    assert cavity.json['entity']['route'] == 'native'
    assert cavity.json['entity']['faces'] == 3
    assert cavity.json['entity']['parting_edges'] == 0
    assert cavity.json['entity']['free_edges'] == 0
    persisted = api._load_sess(sid)
    assert persisted['mandrel_step_bytes_b64'] == before

    for kind, length in [('mandrel', 15.35), ('cavity', 60.0)]:
        downloaded = client.get('/api/rfm/download-' + kind + '/' + sid)
        assert downloaded.status_code == 200
        path = tmp_path / (kind + '.step')
        path.write_bytes(downloaded.data)
        solid = valid_solid(read_shape(path))
        assert bounds(solid)[1][0] == pytest.approx(length)
        assert client.get('/api/rfm/preview-' + kind + '/' + sid).status_code == 200

    assert client.post('/api/rfm/save', json={'session_id': sid}).status_code == 200
    assert client.get('/api/rfm/download/' + sid).status_code == 200
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'belling_length': 20.5}}).status_code == 200
    for route in ('download/', 'download-mandrel/', 'download-cavity/'):
        assert client.get('/api/rfm/' + route + sid).status_code == 400
    persisted['analysis_quality'] = {'review_station_count': 1}
    api._save_sess(sid, persisted)
    assert client.post('/api/rfm/generate-mandrel', json={'session_id': sid}).status_code == 200
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'belling_length': 15.35, 'match_cavity_length': True}}).status_code == 200
    ext_mandrel = client.post('/api/rfm/generate-mandrel', json={'session_id': sid})
    assert ext_mandrel.status_code == 200, ext_mandrel.json
    assert ext_mandrel.json['entity']['route'] == 'native'
    assert ext_mandrel.json['entity']['faces'] == 3
    ext_dl = client.get('/api/rfm/download-mandrel/' + sid)
    assert ext_dl.status_code == 200
    ext_path = tmp_path / 'mandrel_extended.step'
    ext_path.write_bytes(ext_dl.data)
    assert bounds(valid_solid(read_shape(ext_path)))[1][0] == pytest.approx(60.0)


def test_design_modified_wall_thickness_flows_into_rfm_belling(tmp_path, monkeypatch):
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
        # 即便是未重写 cp 的旧设计记录，也能从 params['壁厚数据'] 的修改后壁厚覆写
        legacy_design = {
            'id': 9,
            'centerline_perimeter_data': cp,
            'params': {'T3': 1.6, 'L1': 20.0, '壁厚数据': mod_wt},
        }
        init = rfm_api._init({'centerline_perimeter_data': cp}, 'belling', legacy_design).get_json()
    assert init['config']['wall_thickness_source'] == 'data'
    assert init['config']['wall_thickness'] == pytest.approx(1.6)
    sess = rfm_api._load_sess(init['session_id'])
    assert sess['perimeter_data'][0]['壁厚(mm)'] == pytest.approx(1.85)

    with app.test_request_context():
        no_wall_cp = [{'中心线长度(mm)': 0.0, '外径周长(mm)': 120.0}, {'中心线长度(mm)': 40.0, '外径周长(mm)': 100.0}]
        init_fb = rfm_api._init({'centerline_perimeter_data': no_wall_cp}, 'belling', {'params': {'T3': 1.6}}).get_json()
    assert init_fb['config']['wall_thickness_source'] == 'constant'
    assert init_fb['config']['wall_thickness'] == pytest.approx(1.6)
    with pytest.raises(ValueError, match='壁厚来源'):
        rfm_api._config({'wall_thickness_source': 'unknown'})


def test_mandrel_curved_flare_long_straight_extension_keeps_three_faces_and_exact_volume(tmp_path):
    # Simulate 24TK_1324-2 scale: 89 mm curved flare + 675 mm straight cylinder extension
    rows = []
    for s in np.arange(0.0, 765.0, 1.0):
        if s <= 89.0:
            r = 51.1 - 0.17 * s + 1.2 * np.sin(s / 89.0 * np.pi)
        else:
            r = max(31.6, 51.1 - 0.17 * 89.0 - 0.04 * (s - 89.0))
        rows.append({'中心线长度(mm)': float(s), '外径周长(mm)': float(2.0 * np.pi * r), '壁厚(mm)': 2.5})

    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.belling_length = 89.0
    p.wall_thickness_source = 'data'
    p.match_cavity_length = True
    p.generate_mandrel()
    p.generate_cavity_model()
    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2

    # 密集 765 站轮廓经低节点 C2 B 样条逼近后，控制点应显著低于原始站位数
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    exp_m = TopExp_Explorer(p.shape, TopAbs_FACE)
    while exp_m.More():
        ad = BRepAdaptor_Surface(TopoDS.Face_s(exp_m.Current()))
        if ad.GetType() != geom_plane:
            bc = ad.BasisCurve().BSpline()
            assert bc.NbPoles() < 200
            assert _max_revolution_internal_knot_mult(p.shape) <= 1
            break
        exp_m.Next()

    raw_vol = volume(p.shape)
    out_step = tmp_path / 'mandrel_long_curved.step'
    out_step.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(out_step))
    assert bounds(reread)[1][0] == pytest.approx(764.0)
    assert abs(volume(reread) - raw_vol) / raw_vol < 1e-5

    cav_types, _, cav_plane, _ = _face_surface_types(p.cavity_shape)
    assert len(cav_types) == 3
    assert cav_types.count(cav_plane) == 2
    cav_bytes = p.get_cavity_step_bytes()
    assert any(tok in cav_bytes for tok in (b'SURFACE_OF_REVOLUTION', b'CONICAL_SURFACE', b'CYLINDRICAL_SURFACE'))
    cav_step = tmp_path / 'cavity_long_curved.step'
    cav_step.write_bytes(cav_bytes)
    reread_cav = valid_solid(read_shape(cav_step))
    assert abs(volume(reread_cav) - volume(p.cavity_shape)) / volume(p.cavity_shape) < 1e-5

    # match_cavity_length=False with allowance must also keep 3 faces and exact straight head
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.belling_length = 89.0
    q.length_allowance = 80.0
    q.wall_thickness_source = 'data'
    q.match_cavity_length = False
    q.generate_mandrel()
    q_types, _, q_plane, _ = _face_surface_types(q.shape)
    assert len(q_types) == 3
    assert q_types.count(q_plane) == 2
    assert q.mandrel_profile['model_length_mm'] == pytest.approx(169.0)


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


def test_data_mandrel_uses_platform_regularized_wall_by_default():
    """正式几何口径：data 壁厚必须先按平台/过渡段规整；实测原值只读不改。"""
    from core.pp.wall_thickness_segments import analyze_uploaded_wall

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
    p.belling_length = 200.0
    p.match_cavity_length = False
    assert p.wall_thickness_source == 'data'
    assert p.regularize_wall_thickness is True
    p.generate_mandrel()
    info = p.mandrel_profile
    assert info['wall_thickness_regularization']['applied'] is True
    assert info['wall_thickness_regularization']['fields']['T1'] == pytest.approx(1.2)
    assert info['wall_thickness_regularization']['fields']['T2'] == pytest.approx(0.9)
    assert info['wall_thickness_regularization']['fields']['TLM1'] > 100

    # 输入实测行未被改写
    assert [row['壁厚(mm)'] for row in rows] == raw_snapshot

    # 旋转到标准 X 轴后，x = 200 - s；逐站壁厚应等于平台规整曲线
    analysis = analyze_uploaded_wall([
        {'cumulative_length': float(row['中心线长度(mm)']), 'wall_thickness': row['壁厚(mm)']}
        for row in rows
    ])
    curve_s = np.asarray([pt['cumulative_length'] for pt in analysis['curve']], float)
    curve_t = np.asarray([pt['wall_thickness'] for pt in analysis['curve']], float)
    stations = np.asarray(info['stations_mm'], float)
    expected_wall = np.interp(200.0 - stations, curve_s, curve_t)
    assert np.allclose(info['wall_thickness_mm'], expected_wall, atol=1e-9)
    assert np.max(np.abs(np.asarray(info['wall_thickness_mm']) - np.interp(200.0 - stations, np.arange(len(rows)), raw_snapshot))) > 0.02
    assert volume(p.shape) != pytest.approx(0.0)

    # 原始实测仅用于对照的单次开关仍可用
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.belling_length = 200.0
    q.match_cavity_length = False
    q.regularize_wall_thickness = False
    q.generate_mandrel()
    assert q.mandrel_profile['wall_thickness_regularization'] is None
    raw_wall = np.interp(200.0 - np.asarray(q.mandrel_profile['stations_mm'], float), np.arange(len(rows)), raw_snapshot)
    assert np.allclose(q.mandrel_profile['wall_thickness_mm'], raw_wall, atol=1e-9)
    assert volume(p.shape) > volume(q.shape)


def test_long_mandrel_enforces_4mm_junction_fillet_even_for_near_zero_slope():
    """硬性口径：只要存在小端直圆柱延伸，交界4 mm过渡必须生效，不受起始斜率阈值影响。"""
    # 母线起始斜率仅 2e-6（旧逻辑 >1e-5 阈值会跳过圆角）
    rows = [
        {'中心线长度(mm)': float(s), '外径周长(mm)': float(2.0 * np.pi * (30.0 - 2e-6 * s)), '壁厚(mm)': 2.0}
        for s in range(301)
    ]
    p = BellingProcessor()
    p.set_session_data(None, rows)
    p.belling_length = 200.0
    p.wall_thickness_source = 'constant'
    p.wall_thickness = 2.0
    p.match_cavity_length = True
    p.junction_fillet_mm = 4.0
    p.generate_mandrel()
    info = p.mandrel_profile
    assert info['extension_length_mm'] == pytest.approx(100.0)
    assert info['transition_length_mm'] == pytest.approx(4.0)
    assert info['diameters_mm'][0] == pytest.approx(2.0 * (30.0 - 2e-6 * 200.0 - 2.0), abs=1e-6)
    types, _, geom_plane, _ = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2
    assert _max_revolution_internal_knot_mult(p.shape) <= 1

    # 显式关闭时才允许回到直角交界（仅用于对照，不是正式默认）
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.belling_length = 200.0
    q.wall_thickness_source = 'constant'
    q.wall_thickness = 2.0
    q.match_cavity_length = True
    q.junction_fillet_mm = 0.0
    q.generate_mandrel()
    assert q.mandrel_profile['extension_length_mm'] == pytest.approx(100.0)
    assert q.mandrel_profile['transition_length_mm'] == pytest.approx(0.0)
