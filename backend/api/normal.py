"""Normal Shrink Tube API."""
import os
import uuid
import tempfile
from flask import Blueprint, request, jsonify, send_file
import pandas as pd
from core.normal.shrink_tube import ShrinkTubeCalculator, MOLDS
from core.common.db import MoldDB
from core.common.license_check import require_license

normal_bp = Blueprint('normal', __name__)

# Session-based calculator storage
_normal_sessions = {}


@normal_bp.route('/mold-options', methods=['GET'])
def get_mold_options():
    """Get available mold configurations."""
    return jsonify({'success': True, 'molds': MOLDS})


@normal_bp.route('/load', methods=['POST'])
def load_tube():
    """Load tube parameters from uploaded DXF file."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    file = request.files['file']
    if not file.filename.endswith('.dxf'):
        return jsonify({'success': False, 'message': '请上传DXF文件'}), 400

    # Save temp file
    with tempfile.NamedTemporaryFile(suffix='.dxf', delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        calc = ShrinkTubeCalculator()
        calc.load_tube_from_file(tmp_path)
        params = calc.get_tube_params()
        params_df = calc.get_tube_params_df()
        return jsonify({
            'success': True,
            'params': params,
            'params_table': params_df.to_dict(orient='records') if not params_df.empty else []
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        os.unlink(tmp_path)


@normal_bp.route('/calculate', methods=['POST'])
@require_license
def calculate():
    """Calculate mold parameters."""
    data = request.get_json()
    tube_params = data.get('tube_params')
    user_name = data.get('user_name', '/')
    normal_add = data.get('normal_add', False)
    mold_list = data.get('mold_list', [])
    machine_type = data.get('machine_type', 'DC0124')
    session_id = data.get('session_id')

    if not tube_params or not mold_list:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        df = pd.DataFrame(tube_params)
        calc = ShrinkTubeCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(user_name, normal_add, mold_list, machine_type)
        summary = calc.get_molds_params_summary()

        # Store session
        if not session_id:
            session_id = str(uuid.uuid4())
        _normal_sessions[session_id] = calc

        return jsonify({'success': True, 'molds': summary, 'session_id': session_id})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@normal_bp.route('/modify', methods=['POST'])
def modify_parameter():
    """Modify a calculated mold parameter."""
    data = request.get_json()
    session_id = data.get('session_id')
    mold_name = data.get('mold_name')
    key = data.get('key')
    value = data.get('value')

    if not session_id or session_id not in _normal_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400
    if not mold_name or not key:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        calc = _normal_sessions[session_id]
        calc.modify_parameter(mold_name, key, value)
        summary = calc.get_molds_params_summary()
        return jsonify({'success': True, 'molds': summary, 'message': '参数已修改'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@normal_bp.route('/save', methods=['POST'])
def save_all():
    """Save all parameters to database."""
    data = request.get_json()
    session_id = data.get('session_id')

    if not session_id or session_id not in _normal_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400

    try:
        calc = _normal_sessions[session_id]
        calc.save_all()
        return jsonify({'success': True, 'message': '所有参数已保存到数据库'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@normal_bp.route('/export', methods=['POST'])
def export():
    """Export DXF and Excel as ZIP."""
    data = request.get_json()
    session_id = data.get('session_id')

    # Try to use existing session first
    if session_id and session_id in _normal_sessions:
        try:
            calc = _normal_sessions[session_id]
            zip_path = calc.export_zip()
            return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
        except Exception as e:
            return jsonify({'success': False, 'message': str(e)}), 500

    # Fallback: recalculate from params
    try:
        tube_params = data.get('tube_params')
        df = pd.DataFrame(tube_params)
        calc = ShrinkTubeCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(
            data.get('user_name', '/'),
            data.get('normal_add', False),
            data.get('mold_list', []),
            data.get('machine_type', 'DC0124')
        )
        zip_path = calc.export_zip()
        return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@normal_bp.route('/search', methods=['GET'])
def search():
    """Search mold data in database."""
    machine_type = request.args.get('machine_type', 'DC0124')
    mold_type = request.args.get('mold_type', 'AD03')

    db = MoldDB('normal')
    df = db.query(machine_type, mold_type)
    if df.empty:
        return jsonify({'success': True, 'data': [], 'message': '未找到数据'})
    return jsonify({'success': True, 'data': df.to_dict(orient='records')})
