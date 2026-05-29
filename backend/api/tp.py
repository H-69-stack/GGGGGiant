"""TP Shrink Tube API."""
import os
import uuid
import json
import tempfile
import io
import base64
from flask import Blueprint, request, jsonify, send_file
import pandas as pd
from core.tp.shrink_tube import TPShrinkTubeCalculator, TP_MOLDS
from core.normal.tube_model import TubeModelClass
from core.common.db import MoldDB
from core.common.license_check import require_license
from core.common.display_params import normalize_params_table, format_mold_summary
from core.common.profile_compute import compute_tp_profile
from core.pp.design_db import list_designs, get_design

tp_bp = Blueprint('tp', __name__)

# Session-based calculator storage
_tp_sessions = {}
_tp_stl_analyzers = {}  # session_id -> STLAnalyzer instance for 3D preview
_tp_profile_data = {}   # session_id -> profile_data list for export


def _format_calc_response(calc: TPShrinkTubeCalculator) -> dict:
    return format_mold_summary(
        calc.get_molds_params_summary(),
        calc.param_description,
        calc.param_calc_method,
    )


def _profile_payload(centerline_data, params_table):
    if not centerline_data:
        return {}
    result = compute_tp_profile(centerline_data, params_table)
    if not result.get('success'):
        return {'profile_error': result.get('message')}
    return {
        'profile_ready': True,
        'profile_data': result.get('profile_data', []),
        'T_D_length': result.get('T_D_length'),
        'D_length': result.get('D_length'),
    }


def _tp_params_from_design(design: dict) -> list[dict]:
    """Map 工艺设计参数 -> TP模块 tube_params."""
    params = design.get('params') or {}

    def f(key: str, default: float = 0.0) -> float:
        try:
            return float(params.get(key) or default)
        except Exception:
            return default

    vehicle = str(params.get('车种规格') or design.get('vehicle_spec') or '/')
    mapped = [
        {'参数': 'T_D', '值': f('D0')},
        {'参数': 'T1', '值': f('T1')},
        {'参数': 'T2', '值': f('T2')},
        {'参数': 'T3', '值': f('T3')},
        {'参数': 'L1', '值': f('TL1')},
        {'参数': 'L2', '值': f('TL2')},
        {'参数': 'L3', '值': f('TL3')},
        {'参数': 'M1', '值': f('TLM1')},
        {'参数': 'M2', '值': f('TLM2')},
        {'参数': 'L', '值': f('LL')},
        {'参数': 'D', '值': f('D2')},
        {'参数': 'T_LR', '值': f('LL1')},
        {'参数': 'T_L', '值': f('L2')},
        {'参数': '车种规格', '值': vehicle},
    ]
    return mapped


@tp_bp.route('/mold-options', methods=['GET'])
def get_mold_options():
    """Get available TP mold configurations."""
    return jsonify({'success': True, 'molds': TP_MOLDS})


@tp_bp.route('/design-options', methods=['GET'])
def design_options():
    """List usable 工艺设计 records for TP."""
    rows = list_designs()
    usable = [r for r in rows if 'TP抽' in str(r.get('pp_method', ''))]
    return jsonify({'success': True, 'designs': usable})


@tp_bp.route('/load-design', methods=['POST'])
def load_design():
    """Load tube params from 工艺设计数据库."""
    data = request.get_json(silent=True) or {}
    design_id = data.get('design_id')
    if not design_id:
        return jsonify({'success': False, 'message': '缺少design_id'}), 400
    design = get_design(int(design_id))
    if not design:
        return jsonify({'success': False, 'message': '设计不存在'}), 404

    params_table = _tp_params_from_design(design)
    params = {row['参数']: row['值'] for row in params_table}
    payload = {
        'success': True,
        'design': {
            'id': design.get('id'),
            'display_name': design.get('display_name'),
            'pp_method': design.get('pp_method'),
            'vehicle_spec': design.get('vehicle_spec'),
            'tube_number': design.get('tube_number'),
        },
        'params': params,
        'params_table': normalize_params_table(params_table),
        'centerline_perimeter_data': design.get('centerline_perimeter_data') or [],
    }
    payload.update(_profile_payload(payload['centerline_perimeter_data'], params_table))
    return jsonify(payload)


@tp_bp.route('/load', methods=['POST'])
def load_tube():
    """Load tube parameters from uploaded DXF file."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    file = request.files['file']
    if not file.filename.endswith('.dxf'):
        return jsonify({'success': False, 'message': '请上传DXF文件'}), 400

    with tempfile.NamedTemporaryFile(suffix='.dxf', delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        tube = TubeModelClass(tmp_path)
        df_params = tube.get_params()
        params_dict = {}
        if df_params is not None and not df_params.empty:
            for _, row in df_params.iterrows():
                params_dict[row.iloc[0]] = row.iloc[1]
        return jsonify({
            'success': True,
            'params': params_dict,
            'params_table': normalize_params_table(
                df_params.to_dict(orient='records') if df_params is not None else []
            ),
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        os.unlink(tmp_path)


@tp_bp.route('/compute-profile', methods=['POST'])
def compute_profile():
    """Compute TP profile from centerline-perimeter data."""
    data = request.get_json(silent=True) or {}
    centerline_data = data.get('centerline_perimeter_data') or []
    tube_params = data.get('tube_params') or []
    if not centerline_data:
        return jsonify({'success': False, 'message': '缺少中心线周长数据'}), 400
    result = compute_tp_profile(centerline_data, tube_params)
    if not result.get('success'):
        return jsonify({'success': False, 'message': result.get('message', '形线计算失败')}), 400
    return jsonify({
        'success': True,
        'profile_ready': True,
        'profile_data': result.get('profile_data', []),
        'T_D_length': result.get('T_D_length'),
        'D_length': result.get('D_length'),
    })


@tp_bp.route('/analyze-stl', methods=['POST'])
def analyze_stl():
    """Analyze uploaded STL and compute TP profile."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传STL文件'}), 400
    tube_params_raw = request.form.get('tube_params', '[]')
    session_id = request.form.get('session_id', None)
    if not session_id:
        session_id = str(uuid.uuid4())
    try:
        tube_params = json.loads(tube_params_raw)
    except json.JSONDecodeError:
        tube_params = []

    file = request.files['file']
    suffix = '.stl' if file.filename.lower().endswith('.stl') else '.stl'
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        from core.pp.verify.stl_analyzer import STLAnalyzer
        analyzer = STLAnalyzer(subdivision_level=2)
        results = analyzer.analyze_stl_comprehensive(tmp_path, sample_interval_mm=1.0)
        if results.get('error'):
            return jsonify({'success': False, 'message': results['error']}), 500

        # Compute profile
        centerline_data = results.get('centerline_perimeter_data') or []
        profile = compute_tp_profile(centerline_data, tube_params)
        if not profile.get('success'):
            return jsonify({'success': False, 'message': profile.get('message', '形线计算失败')}), 400

        # Store analyzer and profile_data for 3D preview and export
        if session_id:
            _tp_stl_analyzers[session_id] = analyzer
            _tp_profile_data[session_id] = profile.get('profile_data', [])

        return jsonify({
            'success': True,
            'session_id': session_id,
            'centerline_perimeter_data': centerline_data,
            'profile_ready': True,
            'profile_data': profile.get('profile_data', []),
            'T_D_length': profile.get('T_D_length'),
            'D_length': profile.get('D_length'),
        })
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500
    finally:
        os.unlink(tmp_path)


@tp_bp.route('/viz-3d', methods=['GET'])
def viz_3d():
    """Return interactive 3D STL preview as HTML string (embedded iframe)."""
    session_id = request.args.get('session_id')
    if not session_id or session_id not in _tp_stl_analyzers:
        return jsonify({'success': False, 'message': '无3D预览数据，请重新上传STL'}), 404
    try:
        analyzer = _tp_stl_analyzers[session_id]
        fig = analyzer.create_3d_visualization(max_faces=15000)
        html = fig.to_html(full_html=False, include_plotlyjs='cdn')
        return jsonify({'success': True, 'html': html})
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500


@tp_bp.route('/calculate', methods=['POST'])
@require_license
def calculate():
    """Calculate TP mold parameters."""
    data = request.get_json()
    tube_params = data.get('tube_params')
    user_name = data.get('user_name', '/')
    apply_taper = data.get('apply_taper', False)
    mold_list = data.get('mold_list', [])
    special_thickness = data.get('special_thickness', False)
    interference_length = data.get('interference_length', 0)
    profile_data = data.get('profile_data', [])
    session_id = data.get('session_id')

    if not tube_params or not mold_list:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        df = pd.DataFrame(tube_params)
        calc = TPShrinkTubeCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(user_name, apply_taper, mold_list, special_thickness, interference_length)
        summary = _format_calc_response(calc)

        # Store session
        if not session_id:
            session_id = str(uuid.uuid4())
        _tp_sessions[session_id] = calc

        return jsonify({'success': True, 'molds': summary, 'session_id': session_id})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@tp_bp.route('/modify', methods=['POST'])
def modify_parameter():
    """Modify a calculated mold parameter."""
    data = request.get_json()
    session_id = data.get('session_id')
    mold_name = data.get('mold_name')
    key = data.get('key')
    value = data.get('value')

    if not session_id or session_id not in _tp_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400
    if not mold_name or not key:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        calc = _tp_sessions[session_id]
        calc.modify_parameter(mold_name, key, value)
        summary = _format_calc_response(calc)
        return jsonify({'success': True, 'molds': summary, 'message': '参数已修改'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@tp_bp.route('/save', methods=['POST'])
def save_all():
    """Save all parameters to database."""
    data = request.get_json()
    session_id = data.get('session_id')

    if not session_id or session_id not in _tp_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400

    try:
        calc = _tp_sessions[session_id]
        calc.save_all()
        return jsonify({'success': True, 'message': '所有参数已保存到数据库'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@tp_bp.route('/export', methods=['POST'])
def export():
    """Export results as ZIP."""
    data = request.get_json()
    session_id = data.get('session_id')

    # Try to use existing session first
    if session_id and session_id in _tp_sessions:
        try:
            calc = _tp_sessions[session_id]
            profile_data = _tp_profile_data.get(session_id, data.get('profile_data', []))
            zip_path = calc.export_zip(profile_data=profile_data)
            return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
        except Exception as e:
            return jsonify({'success': False, 'message': str(e)}), 500

    # Fallback: recalculate from params
    try:
        df = pd.DataFrame(data.get('tube_params', []))
        calc = TPShrinkTubeCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(
            data.get('user_name', '/'),
            data.get('apply_taper', False),
            data.get('mold_list', []),
            data.get('special_thickness', False),
            data.get('interference_length', 0)
        )
        zip_path = calc.export_zip(profile_data=data.get('profile_data', []))
        return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@tp_bp.route('/search', methods=['GET'])
def search():
    """Search TP mold data."""
    mold_type = request.args.get('mold_type', 'AD01')
    db = MoldDB('tp')
    df = db.query('DC0128', mold_type)
    if df.empty:
        return jsonify({'success': True, 'data': [], 'message': '未找到数据'})
    return jsonify({'success': True, 'data': df.to_dict(orient='records')})
