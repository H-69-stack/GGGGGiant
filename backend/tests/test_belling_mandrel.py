"""Belling mandrel and cavity share one profile but remain independent outputs."""
import sys
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.rfm.processors import BellingProcessor
from core.common.solid_geometry import bounds, volume, valid_solid
from core.pp.tube.brep_sections import read_shape


def _face_surface_types(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    types = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        surf_type = BRepAdaptor_Surface(TopoDS.Face_s(exp.Current())).GetType()
        types.append(surf_type)
        exp.Next()
    return types, GeomAbs_Cylinder, GeomAbs_Plane


def profile():
    # Deliberately sparse: the fractional end must be interpolated, not snapped.
    return [{'中心线长度(mm)': s, '外径周长(mm)': 2*np.pi*(20-.1*s), '壁厚(mm)': 2+.01*s}
            for s in (0., 10., 20., 60.)]


def test_mandrel_default_uses_selected_interval_and_short_three_face_solid(tmp_path):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    assert p.match_cavity_length is False
    p.belling_length = 15.35
    p.wall_thickness_source = 'data'
    p.generate_mandrel()
    p.generate_cavity_model()
    r0, r1 = 18., 18.-.11*15.35
    assert volume(p.shape) == pytest.approx(np.pi*15.35*(r0*r0+r0*r1+r1*r1)/3, rel=1e-8)
    assert bounds(p.shape)[1][2] == pytest.approx(15.35)
    assert bounds(p.cavity_shape)[1][2] == pytest.approx(60)
    assert p.mandrel_profile['match_cavity_length'] is False
    assert p.mandrel_profile['extended_end'] is None
    assert p.mandrel_profile['stations_mm'] == [0., 10., 15.35]
    assert p.mandrel_profile['diameters_mm'][-1] == pytest.approx(2*r1)
    types, _, geom_plane = _face_surface_types(p.shape)
    assert len(types) == 3
    assert types.count(geom_plane) == 2
    for s, di, do, t in zip(p.mandrel_profile['stations_mm'], p.mandrel_profile['diameters_mm'],
                            p.mandrel_profile['outer_diameters_mm'], p.mandrel_profile['wall_thickness_mm']):
        assert do == pytest.approx(2*(20-.1*s))
        assert (do-di)/2 == pytest.approx(t)
    path = tmp_path/'mandrel.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert volume(reread) == pytest.approx(volume(p.shape), rel=1e-8)


def test_mandrel_constant_wall_and_allowance_straight_cylinder_extension():
    p = BellingProcessor(); p.set_session_data(None, profile())
    p.belling_length = 15.35; p.length_allowance = 3.2; p.wall_thickness = 1.5
    p.generate_mandrel()
    info = p.mandrel_profile
    assert info['match_cavity_length'] is False
    assert info['profile_interval_mm'] == [0., 15.35]
    assert info['model_length_mm'] == pytest.approx(18.55)
    assert info['extended_end'] == 'end'
    assert info['transition_length_mm'] == pytest.approx(0.0)
    assert info['end_slope_dr_dz'] == pytest.approx(0.0)
    assert info['diameters_mm'][-1] == info['diameters_mm'][-2]
    assert info['diameters_mm'][0] == pytest.approx(37.)
    types, geom_cyl, geom_plane = _face_surface_types(p.shape)
    assert len(types) == 4
    assert types.count(geom_cyl) == 1
    assert types.count(geom_plane) == 2


def test_mandrel_match_cavity_length_straight_cylinder_from_end_no_slope_smoothing(tmp_path):
    p = BellingProcessor()
    p.set_session_data(None, profile())
    p.belling_length = 15.35
    p.wall_thickness_source = 'data'
    p.match_cavity_length = True
    p.generate_mandrel()
    p.generate_cavity_model()
    assert bounds(p.shape)[1][2] == pytest.approx(60.0)
    assert bounds(p.cavity_shape)[1][2] == pytest.approx(60.0)
    info = p.mandrel_profile
    assert info['match_cavity_length'] is True
    assert info['cavity_length_mm'] == pytest.approx(60.0)
    assert info['model_length_mm'] == pytest.approx(60.0)
    assert info['transition_length_mm'] == pytest.approx(0.0)
    assert info['end_slope_dr_dz'] == pytest.approx(0.0)
    assert info['extended_end'] == 'end'
    assert info['extension_length_mm'] == pytest.approx(60.0 - 15.35)
    r0, r1 = 18.0, 18.0 - 0.11 * 15.35
    assert info['extension_diameter_mm'] == pytest.approx(2.0 * r1)
    assert info['diameters_mm'][-1] == pytest.approx(2.0 * r1)
    # 任意延伸站位直径严格等于小端口面直径，无缩径平滑过渡
    stations = np.array(info['stations_mm'])
    diams = np.array(info['diameters_mm'])
    assert np.allclose(diams[stations >= 15.35 - 1e-9], 2.0 * r1, atol=1e-9)
    # 精确解析体积 = 圆台 + 直圆柱
    expected_vol = (np.pi * 15.35 * (r0 * r0 + r0 * r1 + r1 * r1) / 3.0) + (np.pi * r1 * r1 * (60.0 - 15.35))
    assert volume(p.shape) == pytest.approx(expected_vol, rel=1e-8)
    types, geom_cyl, geom_plane = _face_surface_types(p.shape)
    assert len(types) == 4
    assert types.count(geom_cyl) == 1
    assert types.count(geom_plane) == 2

    path = tmp_path / 'mandrel_extended.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert bounds(reread)[1][2] == pytest.approx(60.0)
    assert volume(reread) == pytest.approx(volume(p.shape), rel=1e-6)


def test_mandrel_match_cavity_length_allowance_and_zero_or_positive_slope():
    flat_rows = [{'中心线长度(mm)': s, '外径周长(mm)': 2 * np.pi * 20.0, '壁厚(mm)': 2.0}
                 for s in (0., 10., 20., 60.)]
    p = BellingProcessor()
    p.set_session_data(None, flat_rows)
    p.belling_length = 15.0
    p.length_allowance = 5.0
    p.wall_thickness = 2.0
    p.match_cavity_length = True
    p.generate_mandrel()
    assert bounds(p.shape)[1][2] == pytest.approx(65.0)
    assert p.mandrel_profile['transition_length_mm'] == pytest.approx(0.0)
    assert p.mandrel_profile['extended_end'] == 'end'
    assert p.mandrel_profile['diameters_mm'][-1] == pytest.approx(36.0)

    # 局部轻微起伏但总趋势从大到小（s=0 更大）：仍从较小的末端面 s=15 拉伸
    rising_rows = [
        {'中心线长度(mm)': 0., '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 10., '外径周长(mm)': 2 * np.pi * 20.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 15., '外径周长(mm)': 2 * np.pi * 20.3, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 60., '外径周长(mm)': 2 * np.pi * 18.0, '壁厚(mm)': 2.0},
    ]
    q = BellingProcessor()
    q.set_session_data(None, rising_rows)
    q.belling_length = 15.0
    q.wall_thickness = 2.0
    q.match_cavity_length = True
    q.generate_mandrel()
    assert bounds(q.shape)[1][2] == pytest.approx(60.0)
    assert q.mandrel_profile['end_slope_dr_dz'] == 0.0
    assert q.mandrel_profile['transition_length_mm'] == pytest.approx(0.0)
    assert q.mandrel_profile['extended_end'] == 'end'
    assert q.mandrel_profile['diameters_mm'][-1] == pytest.approx(2 * 18.3)


def test_mandrel_reversed_small_end_at_s0_extends_and_shifts_to_cavity_span(tmp_path):
    # 小端位于 s=0（r_inner = 12），大端位于 s=20（r_inner = 20），全长 80 mm
    rev_rows = [
        {'中心线长度(mm)': 0., '外径周长(mm)': 2 * np.pi * 14.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 10., '外径周长(mm)': 2 * np.pi * 17.5, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 20., '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.0},
        {'中心线长度(mm)': 80., '外径周长(mm)': 2 * np.pi * 22.0, '壁厚(mm)': 2.0},
    ]
    p = BellingProcessor()
    p.set_session_data(None, rev_rows)
    p.belling_length = 20.0
    p.wall_thickness = 2.0
    p.match_cavity_length = True
    p.generate_mandrel()
    valid_solid(p.shape)
    lo, hi = bounds(p.shape)
    assert lo[2] == pytest.approx(0.0, abs=1e-6)
    assert hi[2] == pytest.approx(80.0)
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
    types, geom_cyl, geom_plane = _face_surface_types(p.shape)
    assert len(types) == 4
    assert types.count(geom_cyl) == 1
    assert types.count(geom_plane) == 2

    path = tmp_path / 'mandrel_reversed.step'
    path.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(path))
    assert volume(reread) == pytest.approx(volume(p.shape), rel=1e-6)


@pytest.mark.parametrize('length', [0, 61])
def test_mandrel_invalid_length_fails(length):
    p = BellingProcessor(); p.set_session_data(None, profile()); p.belling_length = length
    with pytest.raises(ValueError, match='扩口长度'): p.generate_mandrel()


def test_missing_wall_cannot_silently_create_solid_tube_outer_form_as_mandrel():
    rows = profile(); rows[1]['壁厚(mm)'] = None
    p = BellingProcessor(); p.set_session_data(None, rows); p.belling_length = 15
    p.wall_thickness_source = 'data'
    with pytest.raises(ValueError, match='壁厚'): p.generate_mandrel()
    p.wall_thickness_source = 'constant'; p.wall_thickness = 100
    with pytest.raises(ValueError, match='半径'): p.generate_mandrel()


@pytest.mark.parametrize('mold_enabled', [False, True])
def test_all_belling_outputs_survive_generation_download_save_and_reload(tmp_path, monkeypatch, mold_enabled):
    import api.rfm as api
    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__); app.register_blueprint(api.rfm_bp); client = app.test_client()
    with app.test_request_context():
        init = api._init({'centerline_perimeter_data': profile()}, 'belling').get_json()
    sid = init['session_id']
    assert init['config']['wall_thickness_source'] == 'data'
    assert init['config']['match_cavity_length'] is False
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'belling_length': 15.35, 'mold_enabled': mold_enabled, 'mold_margin': 8}}).status_code == 200
    main = client.post('/api/rfm/generate', json={'session_id': sid})
    assert main.status_code == 200, main.json
    assert main.json['model_kind'] == ('mold' if mold_enabled else 'mandrel')
    if not mold_enabled:
        assert main.json['entity']['route'] == 'native'
        assert main.json['entity']['faces'] == 3
        assert client.get('/api/rfm/download-mandrel/'+sid).status_code == 200
    mandrel = client.post('/api/rfm/generate-mandrel', json={'session_id': sid})
    assert mandrel.status_code == 200, mandrel.json
    assert mandrel.json['model_kind'] == 'mandrel'
    assert mandrel.json['mold_info'] is None
    assert mandrel.json['entity']['route'] == 'native'
    assert mandrel.json['entity']['faces'] == 3
    before = api._load_sess(sid)['mandrel_step_bytes_b64']
    assert client.post('/api/rfm/generate-cavity', json={'session_id': sid}).status_code == 200
    persisted = api._load_sess(sid)
    assert persisted['mandrel_step_bytes_b64'] == before
    for kind, length in [('mandrel', 15.35), ('cavity', 60.)]:
        downloaded = client.get('/api/rfm/download-'+kind+'/'+sid)
        assert downloaded.status_code == 200
        path = tmp_path/(kind+'.step'); path.write_bytes(downloaded.data)
        solid = valid_solid(read_shape(path))
        assert bounds(solid)[1][2] == pytest.approx(length)
        assert client.get('/api/rfm/preview-'+kind+'/'+sid).status_code == 200
    assert client.post('/api/rfm/save', json={'session_id': sid}).status_code == 200
    assert client.get('/api/rfm/download/'+sid).status_code == 200
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'belling_length': 20.5}}).status_code == 200
    for route in ('download/', 'download-mandrel/', 'download-cavity/'):
        assert client.get('/api/rfm/'+route+sid).status_code == 400
    persisted['analysis_quality'] = {'review_station_count': 1}
    api._save_sess(sid, persisted)
    assert client.post('/api/rfm/generate-mandrel', json={'session_id': sid}).status_code == 200
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'belling_length': 15.35, 'match_cavity_length': True}}).status_code == 200
    ext_mandrel = client.post('/api/rfm/generate-mandrel', json={'session_id': sid})
    assert ext_mandrel.status_code == 200, ext_mandrel.json
    assert ext_mandrel.json['entity']['route'] == 'native'
    assert ext_mandrel.json['entity']['faces'] == 4
    ext_dl = client.get('/api/rfm/download-mandrel/'+sid)
    assert ext_dl.status_code == 200
    ext_path = tmp_path/'mandrel_extended.step'; ext_path.write_bytes(ext_dl.data)
    assert bounds(valid_solid(read_shape(ext_path)))[1][2] == pytest.approx(60.0)


def test_design_wall_default_is_authoritative_and_bad_source_rejected(tmp_path, monkeypatch):
    import api.rfm as api
    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    app = Flask(__name__); app.register_blueprint(api.rfm_bp)
    with app.test_request_context():
        body = api._init({'centerline_perimeter_data': profile()}, 'belling', {'params': {'T3': 1.6}}).get_json()
    assert body['config']['wall_thickness_source'] == 'constant'
    assert body['config']['wall_thickness'] == 1.6
    with pytest.raises(ValueError, match='壁厚来源'):
        api._config({'wall_thickness_source': 'unknown'})


def test_mandrel_curved_flare_long_straight_extension_has_four_faces_and_exact_volume(tmp_path):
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
    types, geom_cyl, geom_plane = _face_surface_types(p.shape)
    assert len(types) == 4
    assert types.count(geom_cyl) == 1
    assert types.count(geom_plane) == 2

    raw_vol = volume(p.shape)
    out_step = tmp_path / 'mandrel_long_curved.step'
    out_step.write_bytes(p.get_step_bytes())
    reread = valid_solid(read_shape(out_step))
    assert bounds(reread)[1][2] == pytest.approx(764.0)
    assert abs(volume(reread) - raw_vol) / raw_vol < 1e-6

    # match_cavity_length=False with allowance must also keep 4 faces and exact straight tail
    q = BellingProcessor()
    q.set_session_data(None, rows)
    q.belling_length = 89.0
    q.length_allowance = 80.0
    q.wall_thickness_source = 'data'
    q.match_cavity_length = False
    q.generate_mandrel()
    q_types, q_cyl, q_plane = _face_surface_types(q.shape)
    assert len(q_types) == 4
    assert q_types.count(q_cyl) == 1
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
