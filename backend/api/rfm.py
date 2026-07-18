"""RFM (Rigid Film Forming) API."""
import os
import io
import json
import tempfile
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

# ─── Session persistence on disk ──────────────────────────────────────────────
_SESS_DIR = os.path.join(DATA_DIR, 'rfm_sessions')
os.makedirs(_SESS_DIR, exist_ok=True)

def _sess_file(sid: str) -> str:
    """Path to the session JSON file."""
    return os.path.join(_SESS_DIR, f'{sid}.json')

def _load_sess(sid: str) -> dict | None:
    """Load session data from disk. Returns None if not found."""
    path = _sess_file(sid)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)

def _save_sess(sid: str, data: dict):
    """Persist session data to disk."""
    with open(_sess_file(sid), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, default=str)

def _del_sess(sid: str):
    """Delete session from disk."""
    path = _sess_file(sid)
    if os.path.exists(path):
        os.remove(path)


# ─── Config parsing helpers ──────────────────────────────────────────────────

def _coerce_float(value, default=None):
    """Coerce to float; return None if value missing or non-numeric.

    - None / ""  → default (or None when default omitted)
    - Numeric str → float (otherwise None)
    - bool counts as int 0/1
    """
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        f = float(value)
        if not np.isfinite(f):
            return default
        return f
    if isinstance(value, str):
        try:
            f = float(value.strip())
        except (TypeError, ValueError):
            return default
        return f if np.isfinite(f) else default
    return default


def _positive_or_none(value, *, lo=0.0, hi=1e6):
    """Return a clamped positive float in [lo, hi], or None when out of range.

    - value missing / non-numeric  → None
    - value outside [lo, hi]       → None (caller can fall back)
    """
    f = _coerce_float(value)
    if f is None:
        return None
    if f < lo or f > hi:
        return None
    return f


def _apply_flattening_config(processor, config: dict) -> None:
    """Set FlatteningProcessor fields from a config dict, with sane defaults
    and soft validation. Invalid / out-of-range user values are ignored so
    a bad request never crashes geometry generation."""
    processor.flattening_length = _coerce_float(
        config.get('flattening_length'), default=200.0) or 200.0
    processor.flattening_allowance = _coerce_float(
        config.get('flattening_allowance'), default=0.0) or 0.0
    processor.transition_length = _coerce_float(
        config.get('transition_length'), default=150.0) or 150.0
    processor.num_sections = int(_coerce_float(
        config.get('num_sections'), default=200) or 200)
    processor.section_points = int(_coerce_float(
        config.get('section_points'), default=96) or 96)
    processor.loft_axial_subdiv = int(_coerce_float(
        config.get('loft_axial_subdiv'), default=2) or 2)
    # user-overridable total length; absence / invalid → None ⇒ legacy behavior
    processor.total_length = _positive_or_none(
        config.get('total_length'), lo=0.0, hi=1e6)


# ─── Processor cache (in-process, rebuilt from disk on demand) ────────────────

# In-memory cache: session_id → processor instance (rebuilt from disk on first access)
_processor_cache: dict = {}

def _get_proc(sid: str, op: str = None):
    """
    Get (or lazily rebuild) a processor for session `sid`.
    Raises ValueError if session not found.
    """
    proc = _processor_cache.get(sid)
    if proc is not None:
        if op and not isinstance(proc, PROCESSOR_MAP.get(op, type(proc))):
            raise ValueError("会话类型不匹配")
        return proc

    # Rebuild from disk
    sess = _load_sess(sid)
    if sess is None:
        raise ValueError(f"会话不存在: {sid}")
    if op and sess.get('operation') != op:
        raise ValueError("会话类型不匹配")

    proc = _build_processor_from_sess(sess)
    _processor_cache[sid] = proc
    return proc

def _build_processor_from_sess(sess: dict):
    """Reconstruct a processor from persisted session data."""
    op = sess.get('operation', 'belling')
    proc = get_processor(op)

    # Restore centerline / perimeter data
    if hasattr(proc, 'set_session_data'):
        cl = sess.get('centerline')
        pd = sess.get('perimeter_data', [])
        centerline = np.array(cl) if cl and len(cl) > 0 else None
        if centerline is not None or pd:
            proc.set_session_data(centerline, pd)

    # Rebuild shaping mesh from stored STL path
    if isinstance(proc, ShapingProcessor):
        stl_p = sess.get('stl_path', '')
        if stl_p and os.path.exists(stl_p):
            algorithm = sess.get('algorithm', 'A')
            proc.set_stl_path(stl_p, algorithm=algorithm)
        elif sess.get('mesh_data'):
            md = sess.get('mesh_data')
            verts = np.array(md.get('vertices', []), dtype=np.float64).reshape(-1, 3)
            faces = np.array(md.get('faces', []), dtype=np.int32).reshape(-1, 3)
            proc.set_mesh(trimesh.Trimesh(vertices=verts, faces=faces))
            proc.extract_sections(delta=5.0)
        elif hasattr(proc, 'set_mesh') and sess.get('mesh_vertices'):
            # Legacy fallback
            verts = np.array(sess.get('mesh_vertices', []), dtype=np.float64).reshape(-1, 3)
            faces = np.array(sess.get('mesh_faces', []), dtype=np.int32).reshape(-1, 3)
            proc.set_mesh(trimesh.Trimesh(vertices=verts, faces=faces))
            proc.extract_sections(delta=5.0)

    # Restore config
    cfg = sess.get('config', {})
    if isinstance(proc, BellingProcessor):
        proc.belling_length = float(cfg.get('belling_length', 200.0))
        proc.wall_thickness = float(cfg.get('wall_thickness', 2.0))
        proc.length_allowance = float(cfg.get('length_allowance', 0.0))
    elif isinstance(proc, BendingProcessor):
        proc.flattening_executed = bool(cfg.get('flattening_executed', False))
        proc.num_sections = int(cfg.get('num_sections', 152))
    elif isinstance(proc, FlatteningProcessor):
        _apply_flattening_config(proc, cfg)

    # Restore generated mesh bytes if available
    if sess.get('mesh_bytes_b64'):
        import base64
        proc._cached_mesh_bytes = base64.b64decode(sess['mesh_bytes_b64'])
    if sess.get('inner_mesh_bytes_b64'):
        import base64
        proc._cached_inner_bytes = base64.b64decode(sess['inner_mesh_bytes_b64'])
    if sess.get('cavity_mesh_bytes_b64'):
        import base64
        proc._cached_cavity_bytes = base64.b64decode(sess['cavity_mesh_bytes_b64'])

    return proc


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _load_design_record(design_id: int):
    """Load a complete design record from pp_design.db."""
    rec = get_pp_design(int(design_id), PP_DESIGN_DB)
    if rec is None:
        raise ValueError(f"工艺设计记录不存在: {design_id}")
    return rec


def _load_tube_analysis(source_tube_id: int):
    """Load tube analysis from tube_analysis.db."""
    record = get_full_analysis(int(source_tube_id), PP_TUBE_DB)
    if record is None:
        raise ValueError(f"管件分析记录不存在: {source_tube_id}")
    return record


def _load_from_pp_session(pp_session_id: str):
    """Fetch analysis data from a PP session (in-memory, from app.py's _pp_sessions)."""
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
            'file_path': sess.get('file_path', ''),
            'algorithm': sess.get('algorithm', 'A'),
        }
    except (ImportError, AttributeError):
        raise ValueError("无法访问PP会话数据，请确认分析已完成")


# ─── Initialize from PP design record ────────────────────────────────────────

@rfm_bp.route('/init-from-design', methods=['POST'])
def init_from_design():
    """
    Initialize an RFM session from a pp_design.db design record.
    Session is persisted to disk so it survives across all workers.
    """
    data = request.get_json() or {}
    design_id = data.get('design_id')
    operation = data.get('operation', 'belling')

    if not design_id:
        return jsonify({'success': False, 'message': '缺少 design_id'}), 400
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    try:
        design = _load_design_record(design_id)
        design_params = design.get('params', {})
        pp_method = design.get('pp_method', '')
        vehicle_spec = design.get('vehicle_spec', '')
        tube_number = design.get('tube_number', '')

        source_tube_id = design.get('source_tube_id')
        if not source_tube_id:
            return jsonify({'success': False, 'message': '工艺设计缺少关联的管件ID'}), 400

        tube = _load_tube_analysis(source_tube_id)
        tube_results = tube.get('results') or {}
        centerline_pts = tube_results.get('center_line', {}).get('points', [])
        centerline_length = float(tube_results.get('centerline_length', 0) or 0)
        wt_data = tube_results.get('wall_thickness_data', [])
        mesh_data = tube_results.get('mesh_data')
        stl_path = tube.get('source_file_path', '')

        # Prefer design's perimeter data if available
        design_cp = design.get('centerline_perimeter_data', [])
        if design_cp and len(design_cp) > 0:
            wt_data = design_cp

        perimeter_data = []
        for row in wt_data:
            entry = {
                '中心线长度(mm)': float(row.get('中心线长度(mm)', 0)),
                '外径周长(mm)': float(row.get('外径周长(mm)', 0)),
            }
            wall_thickness = row.get('修改后壁厚(mm)')
            if wall_thickness is None:
                wall_thickness = row.get('壁厚(mm)')
            if wall_thickness is not None:
                entry['壁厚(mm)'] = float(wall_thickness)
            for key in ('x_length', 'y_length'):
                if key in row and row[key] is not None:
                    entry[key] = float(row[key])
            perimeter_data.append(entry)

        # Create processor
        processor = get_processor(operation)
        algorithm = tube_results.get('algorithm', 'A')

        if isinstance(centerline_pts, list) and len(centerline_pts) > 0:
            centerline = np.array(centerline_pts)
        else:
            centerline = None

        if hasattr(processor, 'set_session_data'):
            processor.set_session_data(centerline, perimeter_data)

        # For shaping: load mesh from stl_path or mesh_data
        stl_path_used = ''
        if isinstance(processor, ShapingProcessor):
            if mesh_data and isinstance(mesh_data, dict) and mesh_data.get('vertices'):
                # mesh_data from analysis engine is preferred — already processed STEP→mesh
                verts = np.array(mesh_data.get('vertices', []), dtype=np.float64).reshape(-1, 3)
                faces = np.array(mesh_data.get('faces', []), dtype=np.int32).reshape(-1, 3)
                processor.set_mesh(trimesh.Trimesh(vertices=verts, faces=faces))
                processor.extract_sections(delta=5.0)
            elif stl_path and os.path.exists(stl_path):
                processor.set_stl_path(stl_path, algorithm=algorithm)
                stl_path_used = stl_path
            else:
                return jsonify({'success': False, 'message': '工艺设计缺少3D模型数据，请重新上传并分析管件'}), 400

        session_id = f"rfm_design_{design_id}_{operation}"

        # Persist session to disk
        sess_data = {
            'operation': operation,
            'config': {},
            'design_params': design_params,
            'pp_method': pp_method,
            'vehicle_spec': vehicle_spec,
            'tube_number': tube_number,
            'design_id': int(design_id),
            'centerline': centerline.tolist() if centerline is not None else [],
            'perimeter_data': perimeter_data,
            'stl_path': stl_path_used,
            'algorithm': algorithm,
            'mesh_data': mesh_data,
            'generated': False,
            'inner_generated': False,
            'cavity_generated': False,
        }
        _save_sess(session_id, sess_data)
        _processor_cache[session_id] = processor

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
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': f'加载失败: {e}'}), 500


# ─── Initialize from PP session ─────────────────────────────────────────────

@rfm_bp.route('/init-from-pp', methods=['POST'])
def init_from_pp():
    """Initialize an RFM session from an active PP session."""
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
        centerline_pts = pp_data.get('centerline', [])
        if isinstance(centerline_pts, list) and len(centerline_pts) > 0:
            centerline = np.array(centerline_pts)
        else:
            centerline = None

        wt_data = pp_data.get('wall_thickness_data', [])
        if not wt_data:
            return jsonify({'success': False, 'message': 'PP会话中无壁厚数据'}), 400

        perimeter_data = []
        for row in wt_data:
            entry = {
                '中心线长度(mm)': float(row.get('中心线长度(mm)', 0)),
                '外径周长(mm)': float(row.get('外径周长(mm)', 0)),
            }
            wall_thickness = row.get('修改后壁厚(mm)')
            if wall_thickness is None:
                wall_thickness = row.get('壁厚(mm)')
            entry['壁厚(mm)'] = float(wall_thickness) if wall_thickness is not None else None
            for key in ('x_length', 'y_length'):
                if key in row and row[key] is not None:
                    entry[key] = float(row[key])
            perimeter_data.append(entry)

        if hasattr(processor, 'set_session_data'):
            processor.set_session_data(centerline, perimeter_data)

        stl_path = pp_data.get('file_path', '')
        algorithm = pp_data.get('algorithm', 'A')
        stl_path_used = ''
        if isinstance(processor, ShapingProcessor):
            if pp_data.get('mesh_data'):
                md = pp_data['mesh_data']
                verts = np.array(md.get('vertices', []), dtype=np.float64).reshape(-1, 3)
                faces = np.array(md.get('faces', []), dtype=np.int32).reshape(-1, 3)
                processor.set_mesh(trimesh.Trimesh(vertices=verts, faces=faces))
                processor.extract_sections(delta=5.0)
            elif stl_path and os.path.exists(stl_path):
                processor.set_stl_path(stl_path, algorithm=algorithm)
                stl_path_used = stl_path
            else:
                return jsonify({'success': False, 'message': 'PP会话中无3D模型数据'}), 400

        session_id = f"pp_{pp_session_id}_{operation}"
        sess_data = {
            'operation': operation,
            'config': {},
            'pp_session_id': pp_session_id,
            'centerline': centerline.tolist() if centerline is not None else [],
            'perimeter_data': perimeter_data,
            'stl_path': stl_path_used,
            'algorithm': algorithm,
            'mesh_data': pp_data.get('mesh_data'),
            'generated': False,
            'inner_generated': False,
            'cavity_generated': False,
        }
        _save_sess(session_id, sess_data)
        _processor_cache[session_id] = processor

        return jsonify({
            'success': True,
            'session_id': session_id,
            'operation': operation,
            'num_sections': len(perimeter_data),
            'centerline_length': float(pp_data.get('centerline_length', 0)),
            'wall_thickness_data_rows': len(perimeter_data),
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Process + Generate ────────────────────────────────────────────────────────

@rfm_bp.route('/process', methods=['POST'])
def process():
    """Set config / pre-process for an RFM operation."""
    if not request.is_json:
        return jsonify({'success': False, 'message': '请求必须是 application/json'}), 400
    try:
        data = request.get_json(silent=False) or {}
    except Exception:
        return jsonify({'success': False, 'message': 'JSON 解析失败'}), 400
    if not isinstance(data, dict):
        return jsonify({'success': False, 'message': '请求体格式错误'}), 400
    session_id = data.get('session_id')
    config = data.get('config', {})
    if not isinstance(config, dict):
        return jsonify({'success': False, 'message': 'config 字段必须是对象'}), 400

    try:
        sess = _load_sess(session_id)
        if sess is None:
            return jsonify({'success': False, 'message': f'会话不存在: {session_id}'}), 400
        processor = _get_proc(session_id, op=sess.get('operation'))
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400

    sess['config'] = config
    _save_sess(session_id, sess)

    # Update processor attributes
    if isinstance(processor, BellingProcessor):
        processor.belling_length = float(config.get('belling_length', 200.0))
        processor.wall_thickness = float(config.get('wall_thickness', 2.0))
        processor.length_allowance = float(config.get('length_allowance', 0.0))
        processor.resample_step_mm = float(config.get('resample_step_mm', 1.0))
        processor.revolve_segments = int(config.get('revolve_segments', 128))
    elif isinstance(processor, BendingProcessor):
        processor.flattening_executed = bool(config.get('flattening_executed', False))
        processor.num_sections = int(config.get('num_sections', 152))
        processor.section_points = int(config.get('section_points', 96))
        processor.loft_axial_subdiv = int(config.get('loft_axial_subdiv', 2))
    elif isinstance(processor, FlatteningProcessor):
        _apply_flattening_config(processor, config)

    return jsonify({'success': True, 'message': '配置已保存'})


@rfm_bp.route('/generate', methods=['POST'])
def generate():
    """Generate the 3D model for an RFM operation."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    try:
        sess = _load_sess(session_id)
        if sess is None:
            return jsonify({'success': False, 'message': f'会话不存在: {session_id}'}), 400
        processor = _get_proc(session_id, op=sess.get('operation'))
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400

    try:
        mesh = processor.generate_model()
        if mesh is None:
            return jsonify({'success': False, 'message': '模型生成失败'}), 500

        # STL for preview (frontend Plotly uses this)
        buf = io.BytesIO()
        mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        stl_bytes = buf.getvalue()

        # STEP for download
        step_bytes = processor.get_step_bytes()

        # Store in session
        import base64
        sess['mesh_bytes_b64'] = base64.b64encode(stl_bytes).decode()
        sess['step_bytes_b64'] = base64.b64encode(step_bytes).decode()
        sess['generated'] = True
        _save_sess(session_id, sess)

        # Save to disk
        op = sess['operation']
        out_dir = os.path.join(DATA_DIR, f'rfm_{op}')
        os.makedirs(out_dir, exist_ok=True)
        stl_path = os.path.join(out_dir, f'{session_id}.stl')
        step_path = os.path.join(out_dir, f'{session_id}.step')
        with open(stl_path, 'wb') as f:
            f.write(stl_bytes)
        with open(step_path, 'wb') as f:
            f.write(step_bytes)

        return jsonify({
            'success': True,
            'stl_path': stl_path,
            'step_path': step_path,
            'vertices': len(mesh.vertices),
            'faces': len(mesh.faces),
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/generate-inner', methods=['POST'])
def generate_inner():
    """Generate the inner mold (only for Shaping operation)."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    try:
        sess = _load_sess(session_id)
        if sess is None:
            return jsonify({'success': False, 'message': f'会话不存在: {session_id}'}), 400
        processor = _get_proc(session_id, op='shaping')
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400

    try:
        inner_mesh = processor.generate_inner_mold()
        buf = io.BytesIO()
        inner_mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        inner_stl_bytes = buf.getvalue()

        import base64
        sess['inner_mesh_bytes_b64'] = base64.b64encode(inner_stl_bytes).decode()
        # STEP 是真正的 NURBS 曲面（耗时长、文件大），改为懒生成：
        # 用户点 "下载 STEP" 时才在 download-inner-step 里现算并缓存。
        sess.pop('inner_step_bytes_b64', None)
        sess['inner_generated'] = True
        _save_sess(session_id, sess)

        out_dir = os.path.join(DATA_DIR, 'rfm_shaping')
        os.makedirs(out_dir, exist_ok=True)
        stl_path = os.path.join(out_dir, f'{session_id}_inner.stl')
        with open(stl_path, 'wb') as f:
            f.write(inner_stl_bytes)

        return jsonify({
            'success': True,
            'stl_path': stl_path,
            'step_path': os.path.join(out_dir, f'{session_id}_inner.step'),
            'vertices': len(inner_mesh.vertices),
            'faces': len(inner_mesh.faces),
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/generate-cavity', methods=['POST'])
def generate_cavity():
    """Generate the belling outer cavity model (only for Belling operation)."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    try:
        sess = _load_sess(session_id)
        if sess is None:
            return jsonify({'success': False, 'message': f'会话不存在: {session_id}'}), 400
        processor = _get_proc(session_id, op='belling')
    except ValueError as e:
        return jsonify({'success': False, 'message': str(e)}), 400

    if not isinstance(processor, BellingProcessor):
        return jsonify({'success': False, 'message': '扩口腔体只适用于扩口工序'}), 400

    try:
        cavity_mesh = processor.generate_cavity_model()
        buf = io.BytesIO()
        cavity_mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        cavity_stl_bytes = buf.getvalue()
        cavity_step_bytes = processor.get_cavity_step_bytes()

        import base64
        sess['cavity_mesh_bytes_b64'] = base64.b64encode(cavity_stl_bytes).decode()
        sess['cavity_step_bytes_b64'] = base64.b64encode(cavity_step_bytes).decode()
        sess['cavity_generated'] = True
        _save_sess(session_id, sess)

        out_dir = os.path.join(DATA_DIR, 'rfm_belling')
        os.makedirs(out_dir, exist_ok=True)
        stl_path = os.path.join(out_dir, f'{session_id}_cavity.stl')
        step_path = os.path.join(out_dir, f'{session_id}_cavity.step')
        with open(stl_path, 'wb') as f:
            f.write(cavity_stl_bytes)
        with open(step_path, 'wb') as f:
            f.write(cavity_step_bytes)

        return jsonify({
            'success': True,
            'stl_path': stl_path,
            'step_path': step_path,
            'vertices': len(cavity_mesh.vertices),
            'faces': len(cavity_mesh.faces),
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Preview / Download ────────────────────────────────────────────────────────

@rfm_bp.route('/preview/<session_id>', methods=['GET'])
def preview_stl(session_id):
    """Download the generated STL for preview / download."""
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('generated'):
        return jsonify({'success': False, 'message': '请先生成模型'}), 400

    import base64
    mesh_bytes = base64.b64decode(sess['mesh_bytes_b64'])
    buf = io.BytesIO(mesh_bytes)
    buf.seek(0)
    response = send_file(buf, as_attachment=True,
                         download_name=f'{session_id}.stl',
                         mimetype='application/octet-stream')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@rfm_bp.route('/download/<session_id>', methods=['GET'])
def download_step(session_id):
    """Download the generated model as STEP."""
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('generated'):
        return jsonify({'success': False, 'message': '请先生成模型'}), 400

    import base64
    step_bytes = base64.b64decode(sess['step_bytes_b64'])
    buf = io.BytesIO(step_bytes)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f'{session_id}.step',
                     mimetype='application/step')


@rfm_bp.route('/preview-inner/<session_id>', methods=['GET'])
def preview_inner_stl(session_id):
    """Download the inner mold STL for preview."""
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('inner_generated'):
        return jsonify({'success': False, 'message': '请先生成内模'}), 400

    import base64
    inner_bytes = base64.b64decode(sess['inner_mesh_bytes_b64'])
    buf = io.BytesIO(inner_bytes)
    buf.seek(0)
    response = send_file(buf, as_attachment=True,
                         download_name=f'{session_id}_inner.stl',
                         mimetype='application/octet-stream')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@rfm_bp.route('/download-inner/<session_id>', methods=['GET'])
def download_inner_step(session_id):
    """Download the inner mold as STEP.

    STEP 是真正的 NURBS 曲面，构建时间显著（~分钟级）且文件较大。
    为了不阻塞预览，我们在 generate-inner 阶段不生成 STEP，
    而是在用户实际点击下载时再现算，并缓存到 session 里供下次复用。
    """
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('inner_generated'):
        return jsonify({'success': False, 'message': '请先生成内模'}), 400

    import base64
    step_b64 = sess.get('inner_step_bytes_b64')
    if step_b64:
        step_bytes = base64.b64decode(step_b64)
    else:
        try:
            processor = _get_proc(session_id, op='shaping')
        except ValueError as e:
            return jsonify({'success': False, 'message': str(e)}), 400
        # processor 必须有 inner_mesh + inner_rings_3d 才能产出 NURBS STEP；
        # 若缓存的 processor 已没有这些（例如服务重启过），就重新生成一次。
        if getattr(processor, 'inner_mesh', None) is None or \
                not getattr(processor, 'inner_rings_3d', None):
            try:
                processor.generate_inner_mold()
            except Exception as e:
                return jsonify({
                    'success': False,
                    'message': f'重建内模失败: {e}',
                }), 500
        try:
            step_bytes = processor.get_inner_step_bytes()
        except Exception as e:
            import traceback; traceback.print_exc()
            return jsonify({
                'success': False,
                'message': f'STEP 导出失败: {e}',
            }), 500
        sess['inner_step_bytes_b64'] = base64.b64encode(step_bytes).decode()
        _save_sess(session_id, sess)
        out_dir = os.path.join(DATA_DIR, 'rfm_shaping')
        os.makedirs(out_dir, exist_ok=True)
        try:
            with open(os.path.join(out_dir, f'{session_id}_inner.step'), 'wb') as f:
                f.write(step_bytes)
        except OSError:
            pass

    buf = io.BytesIO(step_bytes)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f'{session_id}_inner.step',
                     mimetype='application/step')


@rfm_bp.route('/preview-cavity/<session_id>', methods=['GET'])
def preview_cavity_stl(session_id):
    """Download the belling cavity STL for preview."""
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('cavity_generated'):
        return jsonify({'success': False, 'message': '请先生成扩口腔体'}), 400

    import base64
    cavity_bytes = base64.b64decode(sess['cavity_mesh_bytes_b64'])
    buf = io.BytesIO(cavity_bytes)
    buf.seek(0)
    response = send_file(buf, as_attachment=True,
                         download_name=f'{session_id}_cavity.stl',
                         mimetype='application/octet-stream')
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


@rfm_bp.route('/download-cavity/<session_id>', methods=['GET'])
def download_cavity_step(session_id):
    """Download the belling cavity as STEP."""
    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    if not sess.get('cavity_generated'):
        return jsonify({'success': False, 'message': '请先生成扩口腔体'}), 400

    import base64
    step_bytes = base64.b64decode(sess['cavity_step_bytes_b64'])
    buf = io.BytesIO(step_bytes)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f'{session_id}_cavity.step',
                     mimetype='application/step')


# ─── Save to database ────────────────────────────────────────────────────────

@rfm_bp.route('/save', methods=['POST'])
def save():
    """Save RFM session data to a JSON database file."""
    data = request.get_json() or {}
    session_id = data.get('session_id')

    sess = _load_sess(session_id)
    if sess is None:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    try:
        op = sess['operation']
        out_dir = os.path.join(DATA_DIR, f'rfm_{op}')
        os.makedirs(out_dir, exist_ok=True)
        db_path = os.path.join(out_dir, f'{op}_database.json')

        db = {}
        if os.path.exists(db_path):
            try:
                with open(db_path, encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        db = json.loads(content)
            except Exception:
                db = {}

        record = {
            'session_id': session_id,
            'operation': op,
            'config': sess.get('config', {}),
            'generated': sess.get('generated', False),
        }
        db[session_id] = record

        with open(db_path, 'w', encoding='utf-8') as f:
            json.dump(db, f, ensure_ascii=False, indent=2)

        return jsonify({'success': True, 'message': '保存成功'})

    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─── Legacy / backward-compat ──────────────────────────────────────────────────

PROCESSOR_MAP = {
    'belling':    BellingProcessor,
    'bending':    BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping':    ShapingProcessor,
}


@rfm_bp.route('/db-tubes', methods=['GET'])
def list_db_tubes():
    """List tubes from tube_analysis.db (backward compat)."""
    try:
        import pandas as pd
        df = list_database_tubes(PP_TUBE_DB)
        tubes = []
        for _, row in df.iterrows():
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
        centerline_pts = results.get('center_line', {}).get('points', [])
        centerline = np.array(centerline_pts) if isinstance(centerline_pts, list) and len(centerline_pts) > 0 else None
        perimeter_data = results.get('wall_thickness_data', [])
        if hasattr(processor, 'set_session_data'):
            processor.set_session_data(centerline, perimeter_data)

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
        sess_data = {
            'operation': operation,
            'config': {},
            'pp_session_id': f"db_{tube_id}",
            'centerline': centerline_pts,
            'perimeter_data': perimeter_data,
            'mesh_data': mesh_data,
            'generated': False,
            'inner_generated': False,
            'cavity_generated': False,
        }
        _save_sess(session_id, sess_data)
        _processor_cache[session_id] = processor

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
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'message': str(e)}), 500
