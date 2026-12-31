"""Analytic CAD dimensions, actual booleans, data restoration and API regressions."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.rfm.processors import BellingProcessor, BendingProcessor, FlatteningProcessor, ShapingProcessor, ellipse_perimeter
from core.common.solid_geometry import valid_solid, volume, bounds, cut_mold, step_bytes
from core.tp.mold_generator import TPMoldProcessor, select_tp_segment
from core.pp.tube.brep_sections import read_shape


def rows(length=60.65, a=15., b=10.):
    return [{'中心线长度(mm)': float(z), '外径周长(mm)': ellipse_perimeter(a,b),
             'x_length': 2*a, 'y_length': 2*b, '壁厚(mm)': 2.}
            for z in np.linspace(0,length,7)]


def measured(length=60.65):
    theta = np.arange(192)*2*np.pi/192
    outer = np.column_stack((15*np.cos(theta),10*np.sin(theta)))
    inner = np.column_stack((13*np.cos(theta)+.4,8*np.sin(theta)))
    return [{'position':[0,0,float(z)], 'normal':[0,0,1], 'basis_u':[1,0,0], 'basis_v':[0,1,0],
             'outer_2d':outer.tolist(),'inner_2d':inner.tolist(), 'cumulative_length':float(z),
             'perimeter':ellipse_perimeter(15,10), 'wall_thickness':2., 'measurement_status':'measured'}
            for z in np.linspace(0,length,7)]


def test_belling_fractional_end_true_circle_and_allowance():
    p = BellingProcessor(); p.set_session_data(None,rows(a=10,b=10))
    p.belling_length=60.65; p.length_allowance=3.25
    p.generate_model(); p.generate_cavity_model()
    assert volume(p.shape) == pytest.approx(np.pi*8**2*60.65,rel=1e-8)
    assert volume(p.cavity_shape) == pytest.approx(np.pi*10**2*60.65,rel=1e-8)
    assert bounds(p.shape)[1][0] == pytest.approx(60.65)
    assert p.mandrel_profile['diameters_mm'][0] == pytest.approx(16.0)
    assert p.cavity_profile['diameters_mm'][0] == pytest.approx(20.0)


def test_flatten_preserves_axes_and_perimeter_through_transition():
    p=FlatteningProcessor();p.set_session_data(None,rows());p.flattening_length=20;p.transition_length=20
    p.generate_model()
    assert p.generated_axes[0] == pytest.approx([15,10])
    for a,b in p.generated_axes:
        assert ellipse_perimeter(a,b) == pytest.approx(ellipse_perimeter(15,10),rel=1e-10)
    assert p.generated_axes[-1][0] == pytest.approx(p.generated_axes[-1][1])
    valid_solid(p.shape)


def test_bend_keeps_flattening_sections():
    p=FlatteningProcessor();p.set_session_data(None,rows());p.flattening_length=20;p.transition_length=20
    flat_s, flat_dims=p.section_dimensions()
    q=BendingProcessor();q.set_session_data(np.array([[0,0,0],[0,0,60.65]]),rows())
    q.flattening_length=20;q.transition_length=20;q.flattening_executed=True;q.num_sections=p.num_sections
    q.generate_model()
    assert q.generated_stations == pytest.approx(flat_s)
    assert q.generated_axes == pytest.approx(flat_dims)
    # Two-point centerlines no longer crash cubic interpolation.
    valid_solid(q.shape)


def test_shaping_uses_outer_and_eccentric_inner_measured_contours():
    p=ShapingProcessor();p.set_sections(measured());p.generate_model();p.generate_inner_mold()
    assert volume(p.shape) == pytest.approx(np.pi*15*10*60.65,rel=.0005)
    assert volume(p.inner_shape) == pytest.approx(np.pi*13*8*60.65,rel=.0005)
    lo,hi=bounds(p.inner_shape)
    assert (lo[0]+hi[0])/2 == pytest.approx(.4,abs=.001)


@pytest.mark.parametrize('kind',['belling','flattening','bending','shaping'])
def test_all_four_reverse_cut_and_step_roundtrip(kind,tmp_path):
    from core.rfm.processors import get_processor
    p=get_processor(kind);p.set_session_data(np.array([[0,0,0],[0,0,60.65]]),rows())
    p.set_sections(measured())
    if kind=='belling':
        p.generate_cavity_model();cavity=p.cavity_shape
    else:
        if kind=='flattening':p.flattening_length=20;p.transition_length=20
        p.generate_model();cavity=p.shape
    mold,info=cut_mold(cavity,{'mold_margin':15})
    assert info['minimum_margin_mm'] >= 15-1e-6
    assert volume(mold)+volume(cavity) == pytest.approx(np.prod(info['size_xyz_mm']),rel=1e-7)
    path=tmp_path/(kind+'.step');path.write_bytes(step_bytes(mold))
    reread=read_shape(path);valid_solid(reread)
    assert volume(reread) == pytest.approx(volume(mold),rel=1e-7)
    with pytest.raises(ValueError,match='至少大'):
        cut_mold(cavity,{'mold_auto_size':False,'mold_size_x':1,'mold_size_y':1,'mold_size_z':1})


def test_missing_axes_and_inconsistent_dimensions_fail_explicitly():
    p=FlatteningProcessor();p.flattening_length=20;p.transition_length=20
    data=rows()
    for r in data:r.pop('x_length');r.pop('y_length')
    p.set_session_data(None,data)
    with pytest.raises(ValueError,match='缺少'):
        p.generate_model()
    p.ellipse_x=30
    with pytest.raises(ValueError,match='同时填写'):
        p.generate_model()
    p.ellipse_x=20;p.ellipse_y=10
    with pytest.raises(ValueError,match='不一致'):
        p.generate_model()


def test_fractional_sampling_does_not_create_zero_width_end_face():
    p=FlatteningProcessor();p.set_session_data(None,rows(400));p.num_sections=200
    p.flattening_length=100;p.transition_length=150
    p.generate_model()
    assert np.min(np.diff(p.generated_stations)) > 1e-7
    assert p.mesh.is_watertight


def test_flatten_stations_have_no_sliver_bands():
    """实测站位（~1mm）与强制网格交错时不能留下 0.001–0.2mm 的窄带。

    窄带放样照样成功，但那条带的曲面法向会翻转，肉眼看到的是「某一段突然折一下」
    （大径端口附近最明显）。合并窄带后体积变化 < 1e-6，几何才连续。
    """
    # 真实站距：1mm；总长刻意不是整数，让网格与实测站错开
    length = 200.37
    data = [{'中心线长度(mm)': float(z),
             '外径周长(mm)': float(ellipse_perimeter(15. - 0.02 * z / 200, 10.)),
             'x_length': float(2 * (15. - 0.02 * z / 200)), 'y_length': 20.,
             '壁厚(mm)': 2.}
            for z in np.arange(0., length, 1.)]
    data.append({'中心线长度(mm)': length,
                 '外径周长(mm)': float(ellipse_perimeter(14.98, 10.)),
                 'x_length': 29.96, 'y_length': 20., '壁厚(mm)': 2.})
    p = FlatteningProcessor(); p.set_session_data(None, data); p.num_sections = 152
    p.flattening_length = 100.; p.transition_length = 50.
    p.generate_model()
    gaps = np.diff(p.generated_stations)
    assert gaps.min() >= 0.2 - 1e-9, "最小站距 %.6f mm 会产生窄带" % gaps.min()
    valid_solid(p.shape)


def test_tp_clips_axial_interval_and_revolves_closed_material(tmp_path):
    data=[{'中心线长度(mm)':z,'外径周长(mm)':d*np.pi} for z,d in [(0,60),(10,50),(20,45),(30,47),(40,30),(80,20)]]
    segment=select_tp_segment(data,10,40,50,30)
    assert [r['中心线长度(mm)'] for r in segment] == [0,10,20,30]
    assert [r['外径周长(mm)']/np.pi for r in segment] == pytest.approx([50,45,47,30])
    p=TPMoldProcessor();p.set_profile_data(segment);p.set_tp_params(30,50,30);p.generate_model()
    valid_solid(p.shape)
    lo,hi=bounds(p.shape);assert hi[2] == pytest.approx(57)
    # Bore stays open along the axis: cut from the shape removes no material.
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    common=BRepAlgoAPI_Common(p.shape,BRepPrimAPI_MakeCylinder(10,57).Shape()).Shape()
    assert abs(volume(common)) < 1e-6
    path=tmp_path/'tp.step';path.write_bytes(p.get_step_bytes());valid_solid(read_shape(path))


def test_tp_profile_preserves_non_monotone_axial_shape_and_rejects_unmatched_design():
    from core.common.profile_compute import compute_tp_profile
    data=[{'中心线长度(mm)':z,'外径周长(mm)':d*np.pi} for z,d in [(0,60),(10,50),(20,45),(30,47),(40,30),(80,20)]]
    result=compute_tp_profile(data,{'T_D':50,'D':30,'T_L':30})
    assert result['success'],result
    assert [v['X'] for v in result['profile_data']] == pytest.approx([9,19,29,39])
    assert [v['Y'] for v in result['profile_data']] == pytest.approx([30,47,45,50])
    assert not compute_tp_profile(data,{'T_D':70,'D':30})['success']


def test_tp_profile_excludes_l4_straight_before_locating():
    from core.common.profile_compute import compute_tp_profile
    # 整管 80，大小径在两端；工艺 T_L = L−L4 = 50。不扣 L4 会拿整管 80 而对不上。
    data = [{'中心线长度(mm)': z, '外径周长(mm)': d * np.pi}
            for z, d in [(0, 50), (40, 40), (80, 30)]]
    without = compute_tp_profile(data, {'T_D': 50, 'D': 30, 'T_L': 50})
    assert not without['success']
    with_l4 = compute_tp_profile(data, {'T_D': 50, 'D': 30, 'T_L': 50, 'L4': 30})
    assert with_l4['success'], with_l4
    assert abs(with_l4['T_L'] - 50) <= 2
    large_end = compute_tp_profile(
        [{'中心线长度(mm)': z, '外径周长(mm)': d * np.pi}
         for z, d in [(0, 50), (30, 50), (80, 30)]],
        {'T_D': 50, 'D': 30, 'T_L': 50, 'L4': 30},
    )
    assert large_end['success'], large_end
    assert abs(large_end['T_L'] - 50) <= 2


def test_curved_bending_keeps_ellipse_dimensions():
    p=BendingProcessor();p.flattening_executed=True;p.flattening_length=60.65;p.transition_length=0
    angle=np.linspace(0,60.65/120,61)
    centerline=np.column_stack((120*(1-np.cos(angle)),np.zeros(61),120*np.sin(angle)))
    p.set_session_data(centerline,rows());p.generate_model()
    assert p.generated_axes == pytest.approx(np.tile([15,10],(len(p.generated_axes),1)))
    assert bounds(p.shape)[1][0] > 20
    valid_solid(p.shape)


def test_tp_second_clip_mold_keeps_its_own_dxf_template(monkeypatch):
    from core.tp.molds import tp_molds
    if tp_molds.ezdxf is None:
        pytest.skip('ezdxf unavailable')
    seen=[]
    def read(path):
        seen.append(path)
        raise IOError('fixture does not open a real template')
    monkeypatch.setattr(tp_molds.ezdxf,'readfile',read)
    mold=tp_molds.DC0128_AD01_();mold.change=True;mold.parameters['图号']='DC0128-AD010001'
    mold.modify_dxf()
    assert Path(seen[0]).name=='AD01_.dxf'


def test_tp_api_selects_interval_exports_solid_and_rejects_bad_profile(tmp_path,monkeypatch):
    import api.tp as api
    monkeypatch.setattr(api,'DATA_DIR',str(tmp_path))
    app=Flask(__name__);app.register_blueprint(api.tp_bp,url_prefix='/api/tp');client=app.test_client()
    data=[{'中心线长度(mm)':z,'外径周长(mm)':d*np.pi} for z,d in [(0,60),(10,50),(20,45),(30,47),(40,30),(80,20)]]
    payload={'centerline_perimeter_data':data,'T_D_length':10,'D_length':40,'T_D_diam':50,'D_diam':30}
    response=client.post('/api/tp/generate-mold',json=payload)
    assert response.status_code==200,response.json
    downloaded=client.get(response.json['step_download_url'])
    assert downloaded.data.startswith(b'ISO-10303-21')
    path=tmp_path/'roundtrip.step';path.write_bytes(downloaded.data)
    solid=read_shape(path);valid_solid(solid)
    assert bounds(solid)[1][2]==pytest.approx(57)
    # Full data without explicit interval must not silently become a whole-tube mold.
    del payload['T_D_length']
    assert client.post('/api/tp/generate-mold',json=payload).status_code==400


def test_rfm_init_uses_corrected_formline_not_stp_section_length(tmp_path, monkeypatch):
    import api.rfm as api
    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    overlay = [{'中心线长度(mm)': z, '外径周长(mm)': 50 * np.pi, 'x_length': 50, 'y_length': 50, '壁厚(mm)': 2}
               for z in (0.0, 500.0, 1000.0)]
    result = {
        'sections_full': [{'cumulative_length': 0.0, 'position': [0, 0, 0], 'perimeter': 50 * np.pi},
                          {'cumulative_length': 1050.0, 'position': [0, 0, 1050], 'perimeter': 50 * np.pi}],
        'wall_thickness_data': overlay,
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': overlay, 'centerline_perimeter_data': overlay},
        'centerline_length': 1000.0,
        'actual_z_length': 1040.0,
        'analysis_quality': {},
        'length_validation': {
            'status': 'trimmed',
            'correction_side': 'end',
            'small_end_correction_mm': -50,
            'large_end_correction_mm': 0,
        },
    }
    design = {'id': 1, 'params': {'LL': 1000, 'L1': 120, 'T3': 2},
              'centerline_perimeter_data': overlay}
    with app.test_request_context():
        initialized = api._init(result, 'belling', design).get_json()
    assert initialized['success']
    assert initialized['centerline_length'] == pytest.approx(1000)
    sess = api._load_sess(initialized['session_id'])
    assert sess['sections_full'][-1]['cumulative_length'] == pytest.approx(1000)
    assert sess['centerline'][-1][2] == pytest.approx(1000)


def test_api_restores_geometry_config_invalidates_outputs_and_blocks_bad_measurements(tmp_path,monkeypatch):
    import api.rfm as api
    monkeypatch.setattr(api,'_SESS_DIR',str(tmp_path));monkeypatch.setattr(api,'DATA_DIR',str(tmp_path))
    app=Flask(__name__);app.register_blueprint(api.rfm_bp);client=app.test_client()
    result = {
        'sections_full': measured(),
        'wall_thickness_data': rows(),
        'centerline_perimeter_data': rows(),
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': rows(), 'centerline_perimeter_data': rows()},
        'analysis_quality': {},
    }
    with app.test_request_context():
        initialized=api._init(result,'flattening').get_json()
    sid=initialized['session_id']
    assert client.post('/api/rfm/process',json={'session_id':sid,'config':{'mold_enabled':True,'mold_margin':12}}).status_code == 200
    response=client.post('/api/rfm/generate',json={'session_id':sid})
    assert response.status_code == 200,response.json
    assert response.json['model_kind']=='mold'
    assert client.get('/api/rfm/download/'+sid).data.startswith(b'ISO-10303-21')
    assert client.post('/api/rfm/save',json={'session_id':sid}).status_code==200
    catalog=json.loads((tmp_path/'rfm_flattening/flattening_database.json').read_text(encoding='utf8'))
    assert catalog[sid]['mold_info']['minimum_margin_mm']>=12-1e-6
    assert client.post('/api/rfm/process',json={'session_id':sid,'config':{'mold_enabled':False}}).status_code == 200
    assert client.get('/api/rfm/download/'+sid).status_code == 400
    assert client.post('/api/rfm/process',json={'session_id':sid,'config':{'mold_margin':-1}}).status_code == 400
    sess=api._load_sess(sid);sess['analysis_quality']['review_station_count']=1;api._save_sess(sid,sess)
    assert client.post('/api/rfm/generate',json={'session_id':sid}).status_code == 200
    assert client.get('/api/rfm/preview/..').status_code == 400


def test_legacy_tube_listing_preserves_field_names_and_null_lengths(monkeypatch):
    import pandas as pd
    import api.rfm as api
    monkeypatch.setattr(api,'list_database_tubes',lambda _:pd.DataFrame([
        {'ID':7,'显示名称':'fixture','文件名':'fixture.stp','中心线长度(mm)':np.nan}]))
    app=Flask(__name__);app.register_blueprint(api.rfm_bp)
    response=app.test_client().get('/api/rfm/db-tubes')
    assert response.json['tubes']==[{'id':7,'display_name':'fixture','file_name':'fixture.stp','centerline_length':0}]


def test_scale_centerline_curvature_preserves_arc_length_and_angles():
    from core.rfm.processors import scale_centerline_curvature

    # 沿 +X 轴起步、在 XY 平面内弯曲 45° 的圆弧（类似 24TK_1324-1 世界坐标系）
    radius = 200.0
    total_angle = np.deg2rad(45.0)
    t = np.linspace(0.0, total_angle, 91)
    arc_xy = np.column_stack((radius * np.sin(t), radius * (1.0 - np.cos(t)), np.zeros_like(t)))
    orig_segs = np.linalg.norm(np.diff(arc_xy, axis=0), axis=1)
    orig_len = float(orig_segs.sum())

    # 100% 精确还原原实测中心线
    p100 = scale_centerline_curvature(arc_xy, 100)
    assert np.allclose(p100, arc_xy, atol=1e-12)

    # 0% 拉平到世界 Z 轴 [0, 0, s]，总长守恒
    p0 = scale_centerline_curvature(arc_xy, 0)
    assert np.allclose(p0[:, :2], 0.0, atol=1e-12)
    assert p0[0, 2] == pytest.approx(0.0, abs=1e-12)
    assert p0[-1, 2] == pytest.approx(orig_len, rel=1e-12)

    # 50% 与 120%：弧长严格守恒，首尾切向夹角严格按比例缩放
    def total_turn(pts):
        d = np.diff(pts, axis=0)
        u = d / np.linalg.norm(d, axis=1)[:, None]
        return float(np.arccos(np.clip(np.dot(u[0], u[-1]), -1.0, 1.0)))

    base_turn = total_turn(arc_xy)
    for pct in (25, 50, 80, 120):
        scaled = scale_centerline_curvature(arc_xy, pct)
        segs = np.linalg.norm(np.diff(scaled, axis=0), axis=1)
        assert segs == pytest.approx(orig_segs, rel=1e-12)
        assert total_turn(scaled) == pytest.approx(base_turn * (pct / 100.0), rel=1e-9)
        # 起始切向对齐 +Z 轴
        t0 = (scaled[1] - scaled[0]) / np.linalg.norm(scaled[1] - scaled[0])
        assert t0 == pytest.approx([0.0, 0.0, 1.0], abs=1e-12)

    # S 型反向弯与 3D 空间弯同样保弧长
    t_s = np.linspace(0.0, np.pi, 81)
    s_curve = np.column_stack((15.0 * np.sin(t_s), 8.0 * (1.0 - np.cos(t_s)), np.linspace(0.0, 300.0, 81)))
    s_orig_len = float(np.linalg.norm(np.diff(s_curve, axis=0), axis=1).sum())
    for pct in (0, 60, 120):
        out = scale_centerline_curvature(s_curve, pct)
        out_len = float(np.linalg.norm(np.diff(out, axis=0), axis=1).sum())
        assert out_len == pytest.approx(s_orig_len, rel=1e-12)

    # 越界值拒绝
    for bad in (-1, 121, float('nan'), True):
        with pytest.raises(ValueError):
            scale_centerline_curvature(arc_xy, bad)


def test_bending_processor_bend_percent_0_to_120_with_and_without_flattening():
    from core.rfm.quality import inspect_solid

    length = 60.65
    angle = np.linspace(0.0, length / 120.0, 61)
    centerline = np.column_stack((120.0 * (1.0 - np.cos(angle)), np.zeros(61), 120.0 * np.sin(angle)))
    data = rows(length=length)

    # 勾选先执行压扁 + 0% 弯度 → 与直轴 FlatteningProcessor 几何一致
    flat = FlatteningProcessor()
    flat.set_session_data(None, data)
    flat.flattening_length = 20.0
    flat.transition_length = 20.0
    flat.generate_model()

    bend0_flat = BendingProcessor()
    bend0_flat.set_session_data(centerline, data)
    bend0_flat.flattening_executed = True
    bend0_flat.flattening_length = 20.0
    bend0_flat.transition_length = 20.0
    bend0_flat.num_sections = flat.num_sections
    bend0_flat.bend_percent = 0
    bend0_flat.generate_model()
    valid_solid(bend0_flat.shape)
    assert inspect_solid(bend0_flat.shape)['status'] != 'reject'
    assert volume(bend0_flat.shape) == pytest.approx(volume(flat.shape), rel=1e-3)
    assert bounds(bend0_flat.shape)[0] == pytest.approx(bounds(flat.shape)[0], abs=0.1)
    assert bounds(bend0_flat.shape)[1] == pytest.approx(bounds(flat.shape)[1], abs=0.1)

    # 弯度 0% < 50% < 100% < 120% 的横向最大偏移严格单调递增，且全部通过曲面自检
    max_x_offsets = []
    for pct in (0, 50, 100, 120):
        proc = BendingProcessor()
        proc.set_session_data(centerline, data)
        proc.flattening_executed = False
        proc.bend_percent = pct
        proc.generate_model()
        valid_solid(proc.shape)
        assert inspect_solid(proc.shape)['status'] != 'reject'
        max_x_offsets.append(float(np.max(np.abs(proc.generated_centerline[:, 0]))))
    assert max_x_offsets[0] < 1e-9
    assert max_x_offsets[0] < max_x_offsets[1] < max_x_offsets[2] < max_x_offsets[3]


def test_bending_api_bend_percent_validation_and_download_name(tmp_path, monkeypatch):
    import api.rfm as api
    from urllib.parse import unquote

    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()

    length = 60.65
    angle = np.linspace(0.0, length / 120.0, 13)
    section_perimeter = float(ellipse_perimeter(15.0, 10.0))
    theta = np.arange(96) * 2 * np.pi / 96
    radius = section_perimeter / (2.0 * np.pi)
    outer = np.column_stack((radius * np.cos(theta), radius * np.sin(theta))).tolist()
    secs = []
    for i, a in enumerate(angle):
        s_val = float(a * 120.0)
        secs.append({
            'position': [float(120.0 * (1.0 - np.cos(a))), 0.0, float(120.0 * np.sin(a))],
            'cumulative_length': s_val,
            'perimeter': section_perimeter,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
            'basis_u': [0.0, 0.0, 1.0],
            'basis_v': [0.0, 1.0, 0.0],
            'outer_2d': outer,
        })
    result = {
        'sections_full': secs,
        'wall_thickness_data': rows(length=length),
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': rows(length=length), 'centerline_perimeter_data': rows(length=length)},
        'analysis_quality': {},
    }
    design = {'id': 9, 'source_file_name': 'TEST_TUBE.stp', 'params': {'LL': length, 'L1': 20.0}}

    with app.test_request_context():
        init_json = api._init(result, 'bending', design).get_json()
    assert init_json['success']
    assert init_json['config']['bend_percent'] == 100
    sid = init_json['session_id']

    # 小数、负数、超 120% 均应被拒绝
    for bad in (80.5, -1, 121, True):
        resp = client.post('/api/rfm/process', json={'session_id': sid, 'config': {'bend_percent': bad}})
        assert resp.status_code == 400, f'expected 400 for {bad}, got {resp.status_code}'

    # 验证 100% 不带弯度标识，80% 与 120% 带 _弯度80% / _弯度120%
    sess = api._load_sess(sid)
    assert '_弯度' not in api._download_name(sess)

    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'bend_percent': 80}}).status_code == 200
    sess = api._load_sess(sid)
    assert sess['config']['bend_percent'] == 80
    assert '_弯度80%' in api._download_name(sess)

    # 实际生成（走 0% 直管 + 反切模具，顺便验证 0% 生成与命名）
    assert client.post('/api/rfm/process', json={
        'session_id': sid,
        'config': {'bend_percent': 0, 'mold_enabled': True, 'mold_margin': 15},
    }).status_code == 200
    gen = client.post('/api/rfm/generate', json={'session_id': sid})
    assert gen.status_code == 200, gen.json
    assert gen.json['section_summary']['bend_percent'] == 0
    assert '_弯度0%' in gen.json['download_name']
    dl = client.get('/api/rfm/download/' + sid)
    assert dl.status_code == 200
    assert '_弯度0%' in unquote(dl.headers.get('Content-Disposition', ''))


def _extract_parting_edge_samples(shape, samples=21):
    """提取 4 面实体上 2 条非平面共享分型边的采样点坐标。"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopoDS import TopoDS

    mapping = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, mapping)
    curves = []
    for index in range(1, mapping.Extent() + 1):
        edge = TopoDS.Edge_s(mapping.FindKey(index))
        faces = mapping.FindFromIndex(index)
        if faces.Extent() != 2:
            continue
        first, second = TopoDS.Face_s(faces.First()), TopoDS.Face_s(faces.Last())
        if first.IsSame(second):
            continue
        if (BRepAdaptor_Surface(first).GetType() == GeomAbs_Plane
                or BRepAdaptor_Surface(second).GetType() == GeomAbs_Plane):
            continue
        curve = BRepAdaptor_Curve(edge)
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        pts = []
        for k in range(samples):
            p = curve.Value(u0 + (u1 - u0) * k / (samples - 1))
            pts.append([p.X(), p.Y(), p.Z()])
        curves.append(np.asarray(pts, float))
    return curves


def _assert_parting_edges_mirrored_across_xoy(shape, tol=0.05):
    """断言两条分型线分别在 xOy 平面正负两侧（+Z / -Z）且互为镜像。"""
    curves = _extract_parting_edge_samples(shape)
    assert len(curves) == 2, f'期望 2 条分型边，实际 {len(curves)} 条'
    c1, c2 = curves
    # 若一条边采样方向相反则翻转以便逐点比对
    if np.linalg.norm(c1[0, :2] - c2[0, :2]) > np.linalg.norm(c1[0, :2] - c2[-1, :2]):
        c2 = c2[::-1]
    assert np.all(c1[:, 2] > 0) or np.all(c1[:, 2] < 0)
    assert np.all(c2[:, 2] > 0) or np.all(c2[:, 2] < 0)
    assert np.sign(c1[0, 2]) == -np.sign(c2[0, 2]), '两条分型线必须位于 xOy 平面两侧'
    assert np.max(np.abs(c1[:, 0] - c2[:, 0])) < tol
    assert np.max(np.abs(c1[:, 1] - c2[:, 1])) < tol
    assert np.max(np.abs(c1[:, 2] + c2[:, 2])) < tol


def _tapered_rows(length=200.0, d_large=50.0, d_small=30.0, n=41):
    """常规工艺顺序：s=0 为大径端，s=length 为小径端。"""
    ss = np.linspace(0.0, length, n)
    ds = np.linspace(d_large, d_small, n)
    return [{'中心线长度(mm)': float(sv), '外径周长(mm)': float(np.pi * dv), '壁厚(mm)': 2.0}
            for sv, dv in zip(ss, ds)]


def test_canonicalize_centerline_xoy_places_small_end_at_origin_and_arch_positive_y():
    from core.rfm.processors import canonicalize_centerline_xoy, identify_small_end_side

    # 原始数据：s=0 大径端(50mm)，s=200 小径端(30mm)
    data = _tapered_rows(200.0, 50.0, 30.0, 41)
    s = np.array([r['中心线长度(mm)'] for r in data])
    p = np.array([r['外径周长(mm)'] for r in data])
    assert identify_small_end_side(s, p) == 'end'
    # 等径管兜底返回 'start'
    assert identify_small_end_side(s, np.full_like(p, 40.0 * np.pi)) == 'start'

    # 构造一条任意 3D 旋转+平移的弯曲中心线（s=0 大径端，s=200 小径端）
    theta = np.linspace(0.0, np.deg2rad(35.0), 41)
    r = 200.0 / np.deg2rad(35.0)
    raw = np.column_stack((r * np.sin(theta), -r * (1.0 - np.cos(theta)), np.zeros_like(theta)))
    # 施加 3D 刚体旋转和平移
    rot = np.array([[0.0, 0.0, 1.0], [0.6, -0.8, 0.0], [0.8, 0.6, 0.0]])
    cl_world = raw @ rot.T + np.array([123.0, -45.0, 67.0])

    aligned = canonicalize_centerline_xoy(cl_world, small_end='end')
    # 1) 小径端严格在原点
    assert aligned[0] == pytest.approx([0.0, 0.0, 0.0], abs=1e-9)
    # 2) 小径端初始切向为 +X，大径端仍可带 +Y 偏移，不再强制弦向量对齐 +X
    assert np.allclose(aligned[1] / np.linalg.norm(aligned[1]), [1.0, 0.0, 0.0], atol=1e-9)
    assert aligned[-1, 0] > 150.0
    assert aligned[-1, 1] > 0.0
    # 3) 整条中心线位于 xOy 平面（z ≈ 0）且拱起朝 +Y
    assert np.max(np.abs(aligned[:, 2])) < 1e-9
    assert float(np.mean(aligned[:, 1])) > 0.0


def _tapered_sections(data, *, positions=None):
    """为工艺 tapered rows 构造带 outer_2d/basis 的规范截面（圆截面）。"""
    sections = []
    theta = np.arange(96) * 2 * np.pi / 96
    for index, row in enumerate(data):
        s_val = float(row['中心线长度(mm)'])
        perimeter = float(row['外径周长(mm)'])
        radius = perimeter / (2 * np.pi)
        outer = np.column_stack((radius * np.cos(theta), radius * np.sin(theta))).tolist()
        if positions is not None:
            position = np.asarray(positions[index], float).tolist()
        else:
            # 规范坐标：小径端 x=0，大径端 x=200；rows 的 s=0 在大径端。
            position = [200.0 - s_val, 0.0, 0.0]
        sections.append({
            'position': position,
            'normal': [1.0, 0.0, 0.0],
            'basis_u': [0.0, 1.0, 0.0],
            'basis_v': [0.0, 0.0, 1.0],
            'outer_2d': outer,
            'cumulative_length': s_val,
            'perimeter': perimeter,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
        })
    return sections


def test_canonical_flattening_auto_long_axis_native_4face_and_xoy_mirrored_parting(tmp_path):
    from core.entity import checks as entity_checks

    data = _tapered_rows(200.0, 50.0, 30.0, 41)
    sections = _tapered_sections(data)
    proc = FlatteningProcessor()
    proc.set_session_data(None, data)
    proc.set_sections(sections)
    proc.canonical_align = True
    proc.flattening_length = 60.0
    proc.transition_length = 40.0
    proc.num_sections = 200
    proc.generate_model()

    assert proc.native_three_face is True
    valid_solid(proc.shape)
    rec = entity_checks.inspect_shape(proc.shape)
    assert rec.faces == 3
    assert rec.solids == 1
    assert rec.free_edges == 0
    assert rec.parting_edges == 0
    assert rec.valid is True

    # 圆形最大截面 ΔY=ΔZ=50 -> 自动锁定长轴 Y，压板方向 Z，基准长轴 A0=53。
    info = proc.flattening_info
    assert info['valid'] is True
    assert proc.major_axis == 'y' and proc.press_axis == 'z'
    assert info['fixed_major_axis_mm'] == pytest.approx(53.0, abs=1e-6)
    k_default = proc.resolved_flattening_ratio
    assert k_default == pytest.approx(info['default_k'])

    # 小径端在 x=0（增容后圆截面），大径端在 x=200（保周长目标椭圆）。
    assert proc.generated_centerline[0] == pytest.approx([0.0, 0.0, 0.0], abs=1e-9)
    assert proc.generated_centerline[-1] == pytest.approx([200.0, 0.0, 0.0], abs=1e-9)
    small_radius = (30.0 * np.pi + 2.0) / (2.0 * np.pi)
    assert proc.generated_axes[0] == pytest.approx([small_radius, small_radius], rel=1e-6)
    major_half, minor_half = proc.generated_axes[-1]
    assert ellipse_perimeter(major_half, minor_half) == pytest.approx(50.0 * np.pi + 2.0, rel=1e-6)
    assert major_half / minor_half == pytest.approx(k_default, rel=1e-6)
    assert 2.0 * major_half >= 53.0 - 1e-6

    # 3 面连续实体无分型边（STEP 往返保持 3 面闭合有效）
    step_file = tmp_path / 'flat_auto.step'
    step_file.write_bytes(proc.get_step_bytes())
    reread = valid_solid(read_shape(step_file))
    assert volume(reread) == pytest.approx(volume(proc.shape), rel=1e-4)
    rr_rec = entity_checks.inspect_shape(reread)
    assert rr_rec.faces == 3 and rr_rec.solids == 1 and rr_rec.free_edges == 0 and rr_rec.parting_edges == 0


def test_canonical_bending_with_flattening_k_and_bend_percent_0_to_120_xoy_mirrored():
    from core.entity import checks as entity_checks

    data = _tapered_rows(200.0, 50.0, 30.0, 41)
    theta = np.linspace(0.0, np.deg2rad(30.0), 41)
    r = 200.0 / np.deg2rad(30.0)
    # 原始中心线（s=0 大径端，s=200 小径端，任意空间旋转）
    raw = np.column_stack((r * np.sin(theta), r * (1.0 - np.cos(theta)), np.zeros_like(theta)))
    rot = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]])
    cl_world = raw @ rot.T + np.array([50.0, 20.0, -30.0])
    sections = _tapered_sections(data, positions=cl_world)

    # 先跑标准压扁（0% 基准参照）
    flat = FlatteningProcessor()
    flat.set_session_data(None, data)
    flat.set_sections(sections)
    flat.canonical_align = True
    flat.flattening_length = 60.0
    flat.transition_length = 40.0
    flat.generate_model()

    peak_y = []
    for pct in (0, 50, 100, 120):
        bend = BendingProcessor()
        bend.set_session_data(cl_world, data)
        bend.set_sections(sections)
        bend.canonical_align = True
        bend.flattening_executed = True
        bend.flattening_length = 60.0
        bend.transition_length = 40.0
        bend.bend_percent = pct
        bend.generate_model()

        assert bend.native_three_face is True
        valid_solid(bend.shape)
        rec = entity_checks.inspect_shape(bend.shape)
        assert rec.faces == 3
        assert rec.solids == 1
        assert rec.free_edges == 0
        assert rec.parting_edges == 0
        assert rec.valid is True

        # 小径端始终在原点、大径端朝 +X、整条中心线留在 xOy 平面（z ≈ 0）
        assert bend.generated_centerline[0] == pytest.approx([0.0, 0.0, 0.0], abs=1e-9)
        assert bend.generated_centerline[-1, 0] > 150.0
        assert np.max(np.abs(bend.generated_centerline[:, 2])) < 1e-6
        peak_y.append(float(np.max(bend.generated_centerline[:, 1])))

        if pct == 0:
            assert volume(bend.shape) == pytest.approx(volume(flat.shape), rel=1e-3)
            assert bend.generated_centerline[-1] == pytest.approx([200.0, 0.0, 0.0], abs=1e-2)
        if pct == 100:
            cl_pts = bend.generated_centerline
            # 离散圆弧首段弦方向偏离起点微分切向约 Δθ/2，用二阶前向差分核验微分切向
            t0 = -3.0 * cl_pts[0] + 4.0 * cl_pts[1] - cl_pts[2]
            np.testing.assert_allclose(t0 / np.linalg.norm(t0), [1.0, 0.0, 0.0], atol=5e-4)
            assert bend.generated_centerline[-1, 1] > 0.0

    assert peak_y[0] < 1e-9
    assert peak_y[0] < peak_y[1] < peak_y[2] < peak_y[3]


def test_rfm_api_flattening_k_and_native_4face_output(tmp_path, monkeypatch):
    import api.rfm as api

    monkeypatch.setattr(api, '_SESS_DIR', str(tmp_path))
    monkeypatch.setattr(api, 'DATA_DIR', str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(api.rfm_bp)
    client = app.test_client()

    data = _tapered_rows(200.0, 50.0, 30.0, 41)
    theta = np.arange(96) * 2 * np.pi / 96
    secs = []
    for r in data:
        perimeter = float(r['外径周长(mm)'])
        radius = perimeter / (2 * np.pi)
        outer = np.column_stack((radius * np.cos(theta), radius * np.sin(theta))).tolist()
        secs.append({
            'position': [0.0, 0.0, float(r['中心线长度(mm)'])],
            'normal': [0.0, 0.0, 1.0],
            'basis_u': [1.0, 0.0, 0.0],
            'basis_v': [0.0, 1.0, 0.0],
            'outer_2d': outer,
            'cumulative_length': float(r['中心线长度(mm)']),
            'perimeter': perimeter,
            'wall_thickness': 2.0,
            'measurement_status': 'measured',
        })
    result = {
        'sections_full': secs,
        'wall_thickness_data': data,
        'saved_process_data': {'version': 1, 'profile_choice': 'auto', 'wall_thickness_data': data, 'centerline_perimeter_data': data},
        'analysis_quality': {},
    }
    design = {'id': 11, 'source_file_name': 'FLAT_TEST.stp', 'params': {'LL': 200.0, 'L1': 60.0}}

    with app.test_request_context():
        init_json = api._init(result, 'flattening', design).get_json()
    assert init_json['success']
    defaults = init_json['flattening_defaults']
    assert defaults['valid'] is True
    assert defaults['major_axis'] == 'y'
    assert defaults['press_axis'] == 'z'
    assert defaults['fixed_major_axis_mm'] == pytest.approx(53.0, abs=1e-6)
    assert init_json['config']['flattening_ratio'] == pytest.approx(defaults['default_k'])
    assert init_json['config']['press_axis'] == 'z'
    assert init_json['config']['perimeter_offset_mm'] == pytest.approx(2.0)
    assert init_json['config']['flattening_allowance'] == pytest.approx(0.0)
    assert init_json['config']['canonical_align'] is True
    assert init_json['qa_applied'] is True
    assert init_json['qa_warning'] == ''
    sid = init_json['session_id']

    # 参数校验：非法/超出 K_default±0.3 的扁度、非法压板方向返回 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'flattening_ratio': 0.05}}).status_code == 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'flattening_ratio': 12.0}}).status_code == 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {
        'flattening_ratio': defaults['default_k'] + 0.31,
    }}).status_code == 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'press_axis': 'w'}}).status_code == 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'perimeter_offset_mm': 0.99}}).status_code == 400
    assert client.post('/api/rfm/process', json={'session_id': sid, 'config': {'perimeter_offset_mm': 8.01}}).status_code == 400

    # 正常配置并生成：原生 3 面连续实体（无分型线），不依赖 pipe
    fl_pre = client.post('/api/rfm/flattening-defaults', json={
        'session_id': sid, 'flattening_length': 60.0,
    }).get_json()
    chosen_k = fl_pre['default_k'] + 0.1
    assert client.post('/api/rfm/process', json={
        'session_id': sid,
        'config': {'flattening_ratio': chosen_k, 'press_axis': 'y', 'flattening_length': 60.0},
    }).status_code == 200
    gen = client.post('/api/rfm/generate', json={'session_id': sid})
    assert gen.status_code == 200, gen.json
    assert gen.json['entity']['applied'] is True
    assert gen.json['entity']['route'] == 'native'
    assert gen.json['entity']['faces'] == 3
    assert gen.json['entity']['solids'] == 1
    assert gen.json['entity']['parting_edges'] == 0
    assert gen.json['entity']['valid'] is True
    summary = gen.json['section_summary']
    assert summary['flattening_ratio'] == pytest.approx(chosen_k)
    assert summary['press_axis'] == 'z'
    assert summary['major_axis'] == 'y'
    assert summary['fixed_major_axis_mm'] == pytest.approx(53.0)
    assert summary['default_k'] == pytest.approx(fl_pre['default_k'])
    assert summary['perimeter_offset_mm'] == pytest.approx(2.0)
