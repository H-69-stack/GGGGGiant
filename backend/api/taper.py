"""Taper Mold API."""
import os
import uuid
import tempfile
from flask import Blueprint, request, jsonify, send_file
import pandas as pd
from core.taper.taper import TaperCalculator, TAPER_MOLDS
from core.normal.tube_model import TubeModelClass
from core.common.db import MoldDB

taper_bp = Blueprint('taper', __name__)

# Session-based calculator storage
_taper_sessions = {}


@taper_bp.route('/mold-options', methods=['GET'])
def get_mold_options():
    """Get available Taper mold configurations."""
    return jsonify({'success': True, 'molds': TAPER_MOLDS})


@taper_bp.route('/load', methods=['POST'])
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
            'params_table': df_params.to_dict(orient='records') if df_params is not None else []
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        os.unlink(tmp_path)


@taper_bp.route('/calculate', methods=['POST'])
def calculate():
    """Calculate Taper mold parameters."""
    data = request.get_json()
    tube_params = data.get('tube_params')
    user_name = data.get('user_name', '/')
    machine_type = data.get('machine_type', 'EC0120')
    mold_list = data.get('mold_list', [])
    tp_length = data.get('tp_length', 0)
    line_data = data.get('line_data', None)
    session_id = data.get('session_id')

    if not tube_params or not mold_list:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        df = pd.DataFrame(tube_params)
        calc = TaperCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(user_name, machine_type, mold_list, tp_length, line_data)
        summary = calc.get_molds_params_summary()

        # Store session
        if not session_id:
            session_id = str(uuid.uuid4())
        _taper_sessions[session_id] = calc

        return jsonify({'success': True, 'molds': summary, 'session_id': session_id})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@taper_bp.route('/modify', methods=['POST'])
def modify_parameter():
    """Modify a calculated mold parameter."""
    data = request.get_json()
    session_id = data.get('session_id')
    mold_name = data.get('mold_name')
    key = data.get('key')
    value = data.get('value')

    if not session_id or session_id not in _taper_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400
    if not mold_name or not key:
        return jsonify({'success': False, 'message': '缺少参数'}), 400

    try:
        calc = _taper_sessions[session_id]
        calc.modify_parameter(mold_name, key, value)
        summary = calc.get_molds_params_summary()
        return jsonify({'success': True, 'molds': summary, 'message': '参数已修改'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@taper_bp.route('/save', methods=['POST'])
def save_all():
    """Save all parameters to database."""
    data = request.get_json()
    session_id = data.get('session_id')

    if not session_id or session_id not in _taper_sessions:
        return jsonify({'success': False, 'message': '会话不存在，请重新计算'}), 400

    try:
        calc = _taper_sessions[session_id]
        calc.save_all()
        return jsonify({'success': True, 'message': '所有参数已保存到数据库'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@taper_bp.route('/export', methods=['POST'])
def export():
    """Export results as ZIP."""
    data = request.get_json()
    session_id = data.get('session_id')

    # Try to use existing session first
    if session_id and session_id in _taper_sessions:
        try:
            calc = _taper_sessions[session_id]
            zip_path = calc.export_zip()
            return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
        except Exception as e:
            return jsonify({'success': False, 'message': str(e)}), 500

    # Fallback: recalculate from params
    try:
        df = pd.DataFrame(data.get('tube_params', []))
        calc = TaperCalculator()
        calc.load_tube_from_params(df)
        calc.calculate(
            data.get('user_name', '/'),
            data.get('machine_type', 'EC0120'),
            data.get('mold_list', []),
            data.get('tp_length', 0),
            data.get('line_data', None)
        )
        zip_path = calc.export_zip()
        return send_file(zip_path, as_attachment=True, download_name=os.path.basename(zip_path))
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@taper_bp.route('/search', methods=['GET'])
def search():
    """Search Taper mold data."""
    machine_type = request.args.get('machine_type', 'EC0120')
    mold_type = request.args.get('mold_type', 'B000')
    db = MoldDB('taper')
    df = db.query(machine_type, mold_type)
    if df.empty:
        return jsonify({'success': True, 'data': [], 'message': '未找到数据'})
    return jsonify({'success': True, 'data': df.to_dict(orient='records')})
