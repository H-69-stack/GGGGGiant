"""RFM (Rigid Film Forming) API."""
import os
import tempfile
import io
from flask import Blueprint, request, jsonify, send_file
import numpy as np
import trimesh
from core.rfm.processors import (
    get_processor, BellingProcessor, BendingProcessor,
    FlatteningProcessor, ShapingProcessor
)
from core.pp.thickness_db import list_database_tubes, get_full_analysis
from core.pp.design_db import get_design as get_pp_design
from config import PP_TUBE_DB, PP_DESIGN_DB, DATA_DIR

rfm_bp = Blueprint('rfm', __name__, url_prefix='/api/rfm')

# In-memory processor instances keyed by session_id
_processors = {}


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _get_or_raise(session_id, operation=None):
    """Return processor for session, or raise 400."""
    proc = _processors.get(session_id)
    if proc is None:
        raise ValueError(f"会话不存在: {session_id}")
    if operation and not isinstance(proc, PROCESSOR_MAP.get(operation, type(proproc))):
        raise ValueError(f"会话类型不匹配")
    return proc


def _load_design_record(design_id: int):
    """Load a complete design record from pp_design.db."""
    rec = get_pp_design(int(design_id), PP_DESIGN_DB)
    if rec is None:
        raise ValueError(f"工艺设计记录不存在: {design_id}")
    return rec


def _load_tube_analysis(source_tube_id: int):
    """Load tube analysis (mesh + centerline + perimeter) from tube_analysis.db."""
    record = get_full_analysis(int(source_tube_id), PP_TUBE_DB)
    if record is None:
        raise ValueError(f"管件分析记录不存在: {source_tube_id}")
    return record


def _load_from_pp_session(pp_session_id: str):
    """
    Fetch analysis data from a PP session (in-memory, from app.py's _pp_sessions).
    """
    try:
        from api.pp import _pp_sessions, _session_lock
        with _session_lock:
            sess = _pp_sessions.get(pp_session_id)
        if sess is None or not sess.get('results'):
            raise ValueError(f"PP会话不存在或未完成: {pp_session_id}")
        r = sess['results']
        return {
            'session_id': pp_session_id,
            'centerline': r.get('center_line', {}).get('points', []),
            'centerline_length': r.get('centerline_length', 0),
            'wall_thickness_data': r.get('wall_thickness_data', []),
            'sections_full': r.get('sections_full', []),
            'mesh_data': r.get('mesh_data'),
        }
    except (ImportError, AttributeError):
        raise ValueError("无法访问PP会话数据，请确认分析已完成")


# ─── Initialize from PP design record (NEW) ────────────────────────────────────

@rfm_bp.route('/init-from-design', methods=['POST'])
def init_from_design():
    """
    Initialize an RFM session from a pp_design.db design record.

    Loads BOTH:
      - Process design params (L1, T3, D1, etc.) from pp_design.db
      - Mesh + centerline + perimeter data from tube_analysis.db (via source_tube_id)

    Payload: { "design_id": 123, "operation": "belling" }
    """
    data = request.get_json() or {}
    design_id = data.get('design_id')
    operation = data.get('operation', 'belling')

    if not design_id:
        return jsonify({'success': False, 'message': '缺少 design_id'}), 400
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    try:
        # 1. Load design params from pp_design.db
        design = _load_design_record(design_id)
        design_params = design.get('params', {})
        pp_method = design.get('pp_method', '')
        vehicle_spec = design.get('vehicle_spec', '')
        tube_number = design.get('tube_number', '')

        # 2. Load tube analysis from tube_analysis.db (via source_tube_id)
        source_tube_id = design.get('source_tube_id')
        if not source_tube_id:
            return jsonify({'success': False, 'message': '工艺设计缺少关联的管件ID'}), 400

        tube = _load_tube_analysis(source_tube_id)

        # Extract analysis data
        tube_results = tube.get('results') or {}
        centerline_pts = tube_results.get('center_line', {}).get('points', [])
        centerline_length = float(tube_results.get('centerline_length', 0) or 0)
        wt_data = tube_results.get('wall_thickness_data', [])
        mesh_data = tube_results.get('mesh_data')

        # 3. Merge perimeter data from design record if available
        design_cp = design.get('centerline_perimeter_data', [])
        if design_cp and len(design_cp) > 0:
            # Prefer design's centerline_perimeter_data (includes x_length/y_length)
            wt_data = design_cp

        # Build perimeter data with x_length/y_length
        perimeter_data = []
        for row in wt_data:
            entry = {
                '中心线长度(mm)': float(row.get('中心线长度(mm)', 0)),
                '外径周长(mm)': float(row.get('外径周长(mm)', 0)),
            }
            if row.get('壁厚(mm)') is not None:
                entry['壁厚(mm)'] = float(row['壁厚(mm)'])
            for key in ('x_length', 'y_length'):
                if key in row and row[key] is not None:
                    entry[key] = float(row[key])
            perimeter_data.append(entry)

        # 4. Create processor
        processor = get_processor(operation)

        if isinstance(centerline_pts, list) and len(centerline_pts) > 0:
            centerline = np.array(centerline_pts)
        else:
            centerline = None

        if hasattr(processor, 'set_session_data'):
            processor.set_session_data(centerline, perimeter_data)

        # For shaping, also load mesh
        if isinstance(processor, ShapingProcessor):
            if mesh_data and isinstance(mesh_data, dict):
                verts = np.array(mesh_data.get('vertices', []), dtype=np.float64).reshape(-1, 3)
                faces = np.array(mesh_data.get('faces', []), dtype=np.int32).reshape(-1, 3)
                mesh = trimesh.Trimesh(vertices=verts, faces=faces)
                processor.set_mesh(mesh)
                processor.extract_sections(delta=5.0)

        session_id = f"rfm_design_{design_id}_{operation}"
        _processors[session_id] = {
            'processor': processor,
            'operation': operation,
            'config': {},
            'design_params': design_params,
            'pp_method': pp_method,
            'vehicle_spec': vehicle_spec,
            'tube_number': tube_number,
            'design_id': int(design_id),
        }

        return jsonify({
            'success': True,
            'session_id': session_id,
            'operation': operation,
            'design_params': design_params,
            'pp_method': pp_method,
            'vehicle_spec': vehicle_spec,
            'tube_number': tube_number,
            'num_sections': len(perimeter_data),
            'centerline_length': centerline_length,
            'wall_thickness_data_rows': len(perimeter_data),
        })

    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': f'加载失败: {e}'}), 500


# ─── Initialize from PP session (in-memory session, e.g. from upload) ──────────

@rfm_bp.route('/init-from-pp', methods=['POST'])
def init_from_pp():
    """
    Initialize an RFM session from an active PP session.
    Payload: { "pp_session_id": "...", "operation": "belling|bending|flattening|shaping" }
    Stores the analysis data in the RFM processor.
    """
    data = request.get_json() or {}
    pp_session_id = data.get('pp_session_id')
    operation = data.get('operation', 'belling')

    if not pp_session_id:
        return jsonify({'success': False, 'message': '缺少 pp_session_id'}), 400
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    try:
        pp_data = _load_from_pp_session(pp_session_id)
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception as e:
        return jsonify({'success': False, 'message': f'加载失败: {e}'}), 500

    try:
        processor = get_processor(operation)

        # Load centerline
        centerline_pts = pp_data.get('centerline', [])
        if isinstance(centerline_pts, list) and len(centerline_pts) > 0:
            centerline = np.array(centerline_pts)
        else:
            centerline = None

        # Load perimeter data
        wt_data = pp_data.get('wall_thickness_data', [])
        if not wt_data:
            return jsonify({'success': False, 'message': 'PP会话中无壁厚数据'}), 400

        perimeter_data = []
        for row in wt_data:
            entry = {
                '中心线长度(mm)': float(row.get('中心线长度(mm)', 0)),
                '外径周长(mm)': float(row.get('外径周长(mm)', 0)),
                '壁厚(mm)': float(row.get('壁厚(mm)', 0)) if row.get('壁厚(mm)') is not None else None,
            }
            # Include x_length/y_length if present
            for key in ('x_length', 'y_length'):
                if key in row and row[key] is not None:
                    entry[key] = float(row[key])
            perimeter_data.append(entry)

        # Configure processor
        if hasattr(processor, 'set_session_data'):
            processor.set_session_data(centerline, perimeter_data)

        # If shaping, also load the mesh
        if isinstance(processor, ShapingProcessor):
            mesh_data = pp_data.get('mesh_data')
            if mesh_data and isinstance(mesh_data, dict):
                verts = np.array(mesh_data.get('vertices', []), dtype=np.float64).reshape(-1, 3)
                faces = np.array(mesh_data.get('faces', []), dtype=np.int32).reshape(-1, 3)
                mesh = trimesh.Trimesh(vertices=verts, faces=faces)
                processor.set_mesh(mesh)
                processor.extract_sections(delta=5.0)

        session_id = f"pp_{pp_session_id}_{operation}"
        _processors[session_id] = {
            'processor': processor,
            'operation': operation,
            'config': {},
            'pp_session_id': pp_session_id,
        }

        return jsonify({
            'success': True,
            'session_id': session_id,
            'operation': operation,
            'num_sections': len(perimeter_data),
            'centerline_length': float(pp_data.get('centerline_length', 0)),
            'wall_thickness_data_rows': len(perimeter_data),
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Process + Generate ────────────────────────────────────────────────────

@rfm_bp.route('/process', methods=['POST'])
def process():
    """Set config / pre-process for an RFM operation."""
    data = request.get_json() or {}
    session_id = data.get('session_id')
    config = data.get('config', {})

    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = entry['processor']
    entry['config'] = config

    try:
        # Apply config to processor attributes
        op = entry['operation']
        if isinstance(processor, BellingProcessor):
            processor.belling_length = float(config.get('belling_length', 200.0))
            processor.wall_thickness = float(config.get('wall_thickness', 2.0))
            processor.length_allowance = float(config.get('length_allowance', 0.0))
        elif isinstance(processor, BendingProcessor):
            processor.flattening_executed = bool(config.get('flattening_executed', False))
            processor.num_sections = int(config.get('num_sections', 152))
        elif isinstance(processor, FlatteningProcessor):
            processor.flattening_length = float(config.get('flattening_length', 200.0))
            processor.flattening_allowance = float(config.get('flattening_allowance', 0.0))
            processor.transition_length = float(config.get('transition_length', 5.0))
        elif isinstance(processor, ShapingProcessor):
            pass  # no config needed for shaping

        return jsonify({'success': True, 'message': '配置已保存'})

    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/generate', methods=['POST'])
def generate():
    """Generate the 3D model for an RFM operation."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = entry['processor']
    config = entry.get('config', {})

    try:
        mesh = processor.generate_model()
        if mesh is None:
            return jsonify({'success': False, 'message': '模型生成失败'}), 500

        # Save to BytesIO and store path
        buf = io.BytesIO()
        mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)

        # Store mesh bytes in entry for download
        entry['mesh_bytes'] = buf.getvalue()
        entry['generated'] = True

        # Also save to disk for /download endpoint
        op = entry['operation']
        out_dir = os.path.join(DATA_DIR, f'rfm_{op}')
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f'{session_id}.stl')
        with open(out_path, 'wb') as f:
            f.write(entry['mesh_bytes'])

        return jsonify({
            'success': True,
            'stl_path': out_path,
            'vertices': len(mesh.vertices),
            'faces': len(mesh.faces),
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/generate-inner', methods=['POST'])
def generate_inner():
    """Generate the inner mold (only for Shaping operation)."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = entry['processor']
    if not isinstance(processor, ShapingProcessor):
        return jsonify({'success': False, 'message': '仅成型操作支持此接口'}), 400

    try:
        inner_mesh = processor.generate_inner_mold()
        buf = io.BytesIO()
        inner_mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        entry['inner_mesh_bytes'] = buf.getvalue()
        entry['inner_generated'] = True

        out_path = os.path.join(DATA_DIR, 'rfm_shaping', f'{session_id}_inner.stl')
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'wb') as f:
            f.write(entry['inner_mesh_bytes'])

        return jsonify({
            'success': True,
            'stl_path': out_path,
            'vertices': len(inner_mesh.vertices),
            'faces': len(inner_mesh.faces),
        })

    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Preview / Download ───────────────────────────────────────────────────────

@rfm_bp.route('/preview/<session_id>', methods=['GET'])
def preview_stl(session_id):
    """Download the generated STL for preview / download."""
    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 404

    if not entry.get('generated'):
        return jsonify({'success': False, 'message': '请先生成模型'}), 400

    buf = io.BytesIO(entry['mesh_bytes'])
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f'{session_id}.stl',
                     mimetype='application/octet-stream')


@rfm_bp.route('/download/<session_id>', methods=['GET'])
def download_stl(session_id):
    """Alias for preview_stl."""
    return preview_stl(session_id)


@rfm_bp.route('/preview-inner/<session_id>', methods=['GET'])
def preview_inner_stl(session_id):
    """Download the inner mold STL."""
    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not entry.get('inner_generated'):
        return jsonify({'success': False, 'message': '请先生成内模'}), 400

    buf = io.BytesIO(entry['inner_mesh_bytes'])
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f'{session_id}_inner.stl',
                     mimetype='application/octet-stream')


# ─── Save to database ───────────────────────────────────────────────────────

@rfm_bp.route('/save', methods=['POST'])
def save():
    """Save RFM session data to a JSON database file."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    entry = _processors.get(session_id)
    if not entry:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    try:
        op = entry['operation']
        out_dir = os.path.join(DATA_DIR, f'rfm_{op}')
        os.makedirs(out_dir, exist_ok=True)
        db_path = os.path.join(out_dir, f'{op}_database.json')

        import json
        db = {}
        if os.path.exists(db_path):
            try:
                with open(db_path, 'r', encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        db = json.loads(content)
            except Exception:
                db = {}

        record = {
            'session_id': session_id,
            'operation': op,
            'config': entry.get('config', {}),
            'generated': entry.get('generated', False),
        }
        db[session_id] = record

        with open(db_path, 'w', encoding='utf-8') as f:
            json.dump(db, f, ensure_ascii=False, indent=2)

        return jsonify({'success': True, 'message': '保存成功'})

    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Legacy / backward-compat endpoints ──────────────────────────────────────

PROCESSOR_MAP = {
    'belling':    BellingProcessor,
    'bending':    BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping':    ShapingProcessor,
}


@rfm_bp.route('/db-tubes', methods=['GET'])
def list_db_tubes():
    """List tubes from tube_analysis.db (for backward compat)."""
    try:
        df = list_database_tubes(PP_TUBE_DB)
        tubes = []
        for _, row in df.iterrows():
            import pandas as pd
            tubes.append({
                'id': int(row['ID']),
                'display_name': str(row.get('显示名称', row.get('文件名', ''))),
                'file_name': str(row.get('文件名', '')),
                'centerline_length': float(row.get('中心线长度(mm)', 0)) if pd.notna(row.get('中心线长度(mm)', 0)) else 0,
            })
        return jsonify({'success': True, 'tubes': tubes})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/db-tubes/load', methods=['POST'])
def load_db_tube():
    """Load a tube from tube_analysis.db (legacy, reconstructs mesh)."""
    data = request.get_json(silent=True) or {}
    tube_id = data.get('tube_id')
    operation = data.get('operation', 'flattening')

    if not tube_id:
        return jsonify({'success': False, 'message': '缺少tube_id'}), 400

    try:
        record = get_full_analysis(int(tube_id), PP_TUBE_DB)
        if record is None:
            return jsonify({'success': False, 'message': '未找到管件记录'}), 404

        results = record.get('results') or {}
        mesh_data = results.get('mesh_data')
        if not mesh_data or not isinstance(mesh_data, dict):
            return jsonify({'success': False, 'message': '该记录缺少mesh_data'}), 400

        vertices = np.array(mesh_data.get('vertices', []), dtype=np.float64)
        faces = np.array(mesh_data.get('faces', []), dtype=np.int32)
        if vertices.size % 3 != 0:
            vertices = vertices.reshape(-1, 3)
        if faces.size % 3 != 0:
            faces = faces.reshape(-1, 3)
        mesh = trimesh.Trimesh(vertices=vertices, faces=faces)

        processor = get_processor(operation)
        if isinstance(processor, ShapingProcessor):
            processor.set_mesh(mesh)
            processor.extract_sections(delta=5.0)
        elif hasattr(processor, 'set_mesh'):
            processor.set_mesh(mesh)
        elif hasattr(processor, 'load_stl'):
            with tempfile.NamedTemporaryFile(suffix='.stl', delete=False) as tmp:
                mesh.export(tmp.name)
                processor.load_stl(tmp.name)

        session_id = f"db_{tube_id}_{operation}"
        _processors[session_id] = {
            'processor': processor,
            'operation': operation,
            'config': {},
            'pp_session_id': f"db_{tube_id}",
        }

        wt_data = results.get('wall_thickness_data', [])
        centerline = results.get('center_line', {}).get('points', [])

        return jsonify({
            'success': True,
            'session_id': session_id,
            'tube_id': int(tube_id),
            'display_name': record.get('display_name', ''),
            'centerline_length': float(record.get('centerline_length', 0)),
            'num_sections': len(wt_data),
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/upload', methods=['POST'])
def upload_stl():
    """Upload STL file for RFM processing (legacy compat)."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    operation = request.form.get('operation', 'belling')
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    file = request.files['file']
    if not file.filename.lower().endswith('.stl'):
        return jsonify({'success': False, 'message': '请上传STL文件'}), 400

    with tempfile.NamedTemporaryFile(suffix='.stl', delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        processor = get_processor(operation)
        processor.load_stl(tmp_path)
        session_id = os.path.basename(tmp_path).replace('.stl', '')
        _processors[session_id] = {
            'processor': processor,
            'operation': operation,
            'config': {},
        }

        return jsonify({
            'success': True,
            'session_id': session_id,
            'operation': operation,
            'filename': file.filename,
        })
    except Exception as e:
        os.unlink(tmp_path)
        return jsonify({'success': False, 'message': str(e)}), 500
