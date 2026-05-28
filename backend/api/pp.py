"""Process Planning API — Upload, analyze, optimize."""
import os
import shutil
import threading
import time
import logging
import uuid

import numpy as np
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename
from config import PP_UPLOADS_DIR, PP_TUBE_DB, PP_MESH_CACHE_DIR, PP_TUBE_SAVED_DIR
from core.pp.tube import analyze_tube
from core.pp.step_analyzer import OCP_AVAILABLE
from core.pp.if_bended import is_tube_bended, calculate_bend_angle
from core.pp.formline_conclude import analyze_formline_from_data
from core.pp.wall_thickness_segments import (
    detect_wall_thickness_segments,
    thickness_curve_from_tl_t,
)
from core.pp.thickness_db import (
    init_database, list_database_tubes, get_tube_by_id,
    save_tube_data, delete_multiple_tube_data, query_tube_data,
    save_full_analysis, get_full_analysis, rename_tube, get_source_file_path,
)
from core.pp.optimization import optimize_process_parameters

logger = logging.getLogger(__name__)

pp_bp = Blueprint('pp', __name__)

# In-memory sessions (follows rfm.py / normal.py pattern)
_pp_sessions = {}
_session_lock = threading.Lock()


def _next_session_id(filename):
    """Generate a unique session ID."""
    base = secure_filename(filename).replace('.stl', '').replace('.STL', '').replace('.stp', '').replace('.STP', '')
    sid = base
    i = 1
    with _session_lock:
        while sid in _pp_sessions:
            sid = f"{base}_{i}"
            i += 1
    return sid


# ─────────────────────────── Upload ───────────────────────────

@pp_bp.route('/upload', methods=['POST'])
def upload():
    """Upload STL/STP file and run analysis."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    file = request.files['file']
    if not file.filename:
        return jsonify({'success': False, 'message': '文件名为空'}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    is_stp = ext in ('.stp', '.step')
    is_stl = ext in ('.stl',)

    if not is_stl and not is_stp:
        return jsonify({'success': False, 'message': '请上传STL或STP文件'}), 400

    if is_stp and not OCP_AVAILABLE:
        return jsonify({'success': False, 'message': 'STP分析需要安装cadquery/OCP，当前环境不可用。请上传STL文件或安装cadquery。'}), 400

    # Save uploaded file
    os.makedirs(PP_UPLOADS_DIR, exist_ok=True)
    save_path = os.path.join(PP_UPLOADS_DIR, secure_filename(file.filename))
    file.save(save_path)

    # Algorithm selection (A=PCA-rotate-first, B=no-rotation Z-slice)
    algorithm = (request.form.get('algorithm') or 'A').upper()
    if algorithm not in ('A', 'B'):
        algorithm = 'A'
    try:
        sparse_step_mm = float(request.form.get('sparse_step_mm', 25.0))
    except (TypeError, ValueError):
        sparse_step_mm = 25.0

    session_id = _next_session_id(file.filename)

    with _session_lock:
        _pp_sessions[session_id] = {
            'file_path': save_path,
            'file_type': 'stp' if is_stp else 'stl',
            'algorithm': algorithm,
            'sparse_step_mm': sparse_step_mm,
            'original_filename': file.filename,
            'progress': {'pct': 0, 'message': '开始分析...', 'done': False, 'error': None},
            'results': None,
            'ready_for_tab2': False,
        }

    def run_analysis():
        try:
            def progress_cb(pct, msg):
                with _session_lock:
                    sess = _pp_sessions.get(session_id)
                    if sess:
                        sess['progress'] = {'pct': pct, 'message': msg, 'done': False, 'error': None}

            file_type = 'stp' if is_stp else 'stl'
            analysis = analyze_tube(
                save_path,
                file_type=file_type,
                algorithm=algorithm,
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_cb,
            )

            if 'error' in analysis:
                with _session_lock:
                    _pp_sessions[session_id]['progress'] = {
                        'pct': 0, 'message': analysis['error'], 'done': True, 'error': analysis['error']
                    }
                return

            mesh_source = 'stl_file'
            mesh_data = None
            if is_stp:
                # STP: also tessellate once for the 3D viewer payload
                try:
                    from core.pp.step_analyzer import read_step
                    from core.pp.mesh_converter import shape_to_mesh
                    shape = read_step(save_path)
                    mesh_data = shape_to_mesh(shape, tolerance=0.3)
                    mesh_source = 'generated'
                except Exception as exc:
                    logger.warning("STP 网格生成失败: %s", exc)
                    mesh_source = 'generated'

            session_results = {
                'algorithm': analysis.get('algorithm', algorithm),
                'sparse_step_mm': sparse_step_mm,
                'center_line': {
                    'points': analysis.get('center_line_points', []),
                    'total_length': analysis.get('center_line_length', 0),
                },
                'sections': analysis.get('sections', []),
                'sections_full': analysis.get('sections_full', []),
                'thickness_stats': analysis.get('wall_thickness_stats'),
                'bounding_box': analysis.get('bounding_box', []),
                'mesh_source': mesh_source,
                'mesh_data': mesh_data,
                'centerline_length': analysis.get('center_line_length', 0),
                'actual_z_length': analysis.get('center_line_length', 0),
                'volume': 0,
            }

            # Bend detection from center_line_points
            cl_pts = session_results['center_line']['points']
            is_bended = False
            bend_angle = 0.0
            if cl_pts and len(cl_pts) > 10:
                pts_arr = np.array(cl_pts)
                is_bended = is_tube_bended(pts_arr, angle_threshold=2.0)
                bend_angle = calculate_bend_angle(pts_arr)

            session_results['is_bended'] = is_bended
            session_results['bend_angle'] = bend_angle
            session_results['engineer_bending_decision'] = None
            session_results['final_bending_decision'] = 'program'
            session_results['from_database'] = False

            # Build wall_thickness_data for optimization compatibility
            sections_full = session_results.get('sections_full', [])
            wt_data = []
            for sf in sections_full:
                wt_data.append({
                    '中心线长度(mm)': sf.get('cumulative_length', 0),
                    '外径周长(mm)': sf.get('perimeter', 0),
                    '壁厚(mm)': sf.get('wall_thickness'),
                })
            session_results['wall_thickness_data'] = wt_data
            session_results['centerline_perimeter_data'] = wt_data

            # Formline analysis
            fl_result = analyze_formline_from_data(
                wt_data, tolerance=1.0, min_segment_length=50.0,
                trend_tolerance=0.01, min_point_count=30
            )
            session_results['L4'] = fl_result.get('statistics', {}).get('total_length', 0.0) if fl_result.get('has_segments') else 0.0
            session_results['segments'] = {}

            progress_cb(100, '分析完成')

            with _session_lock:
                sess = _pp_sessions[session_id]
                sess['results'] = session_results
                sess['progress'] = {'pct': 100, 'message': '分析完成', 'done': True, 'error': None}

        except Exception as e:
            logger.error(f"PP analysis error: {e}", exc_info=True)
            with _session_lock:
                _pp_sessions[session_id]['progress'] = {
                    'pct': 0, 'message': str(e), 'done': True, 'error': str(e)
                }

    thread = threading.Thread(target=run_analysis, daemon=True)
    thread.start()

    return jsonify({'success': True, 'session_id': session_id})


@pp_bp.route('/upload-status', methods=['GET'])
def upload_status():
    """Poll analysis progress."""
    session_id = request.args.get('id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    return jsonify({'success': True, 'progress': sess['progress']})


# ─────────────────────────── Session info ───────────────────────────

@pp_bp.route('/session-info', methods=['GET'])
def session_info():
    """Get current session summary — returns all analysis data directly."""
    session_id = request.args.get('id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400
    r = sess['results']

    return jsonify({
        'success': True,
        'session_id': session_id,
        'filename': sess.get('original_filename', ''),
        'algorithm': r.get('algorithm', sess.get('algorithm', 'A')),
        'sparse_step_mm': r.get('sparse_step_mm', sess.get('sparse_step_mm', 25.0)),
        'centerline_length': r.get('centerline_length', 0),
        'actual_z_length': r.get('actual_z_length', 0),
        'volume': r.get('volume', 0),
        'is_bended': r.get('is_bended', False),
        'bend_angle': r.get('bend_angle', 0),
        'engineer_bending_decision': r.get('engineer_bending_decision'),
        'final_bending_decision': r.get('final_bending_decision', 'program'),
        'L4': r.get('L4', 0),
        'segments': r.get('segments', {}),
        'center_line': r.get('center_line', {'points': [], 'total_length': 0}),
        'sections': r.get('sections', []),
        'sections_full': r.get('sections_full', []),
        'thickness_stats': r.get('thickness_stats'),
        'mesh_source': r.get('mesh_source', 'stl_file'),
        'mesh_data': r.get('mesh_data'),
        'manual_segments': r.get('manual_segments'),
        'ready_for_tab2': sess.get('ready_for_tab2', False),
    })


@pp_bp.route('/clear-session', methods=['POST'])
def clear_session():
    """Destroy a session."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        _pp_sessions.pop(session_id, None)
    return jsonify({'success': True, 'message': '会话已清除'})


# ─────────────────────────── Section at position ───────────────────────────

@pp_bp.route('/section-at', methods=['POST'])
def section_at():
    """Get cross-section at a centerline position."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    position_mm = data.get('position_mm', 0)
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('analyzer'):
        return jsonify({'success': False, 'message': '分析会话不存在'}), 400

    analyzer = sess['analyzer']
    try:
        section_data = analyzer.get_cross_section_at_position(position_mm)
        if 'error' in section_data:
            return jsonify({'success': False, 'message': section_data['error']}), 400
        # Generate plotly figure as dict
        fig_dict = analyzer.create_section_visualization(position_mm).to_dict()
        return jsonify({'success': True, 'section_data': section_data, 'figure': fig_dict})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─────────────────────────── Regenerate perimeter ───────────────────────────

@pp_bp.route('/regenerate-perimeter', methods=['POST'])
def regenerate_perimeter():
    """Re-analyze perimeter at given interval."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    sample_interval_mm = data.get('sample_interval_mm', 1.0)
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    analyzer = sess.get('analyzer')
    if not analyzer:
        return jsonify({'success': False, 'message': '分析器不存在'}), 400

    try:
        stl_path = sess.get('file_path', '')
        new_results = analyzer.analyze_stl_comprehensive(stl_path, sample_interval_mm=sample_interval_mm)
        if 'error' in new_results:
            return jsonify({'success': False, 'message': new_results['error']}), 500

        wt_data = new_results.get('centerline_perimeter_data', [])
        fig_dict = analyzer.create_perimeter_visualization(
            wt_data if isinstance(wt_data, list) else []
        ).to_dict()

        # Update session results
        if sess.get('results'):
            sess['results']['wall_thickness_data'] = wt_data
            sess['results']['centerline_perimeter_data'] = wt_data

        return jsonify({
            'success': True,
            'wall_thickness_data': wt_data,
            'figure': fig_dict,
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─────────────────────────── Formline ───────────────────────────

@pp_bp.route('/formline', methods=['POST'])
def formline():
    """Run formline analysis for straight segment detection (L4)."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400

    wt_data = sess['results'].get('centerline_perimeter_data', [])
    fl = analyze_formline_from_data(
        wt_data,
        tolerance=data.get('tolerance', 1.0),
        min_segment_length=data.get('min_segment_length', 50.0),
        trend_tolerance=data.get('trend_tolerance', 0.01),
        min_point_count=data.get('min_point_count', 30),
    )

    # Update L4 in session
    if fl.get('has_segments'):
        sess['results']['L4'] = fl['statistics']['total_length']
    else:
        sess['results']['L4'] = 0.0

    return jsonify({'success': True, **fl})


# ─────────────────────────── Engineer bending override ───────────────────────────

@pp_bp.route('/engineer-bending', methods=['POST'])
def engineer_bending():
    """Engineer override for bend decision."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    decision = data.get('decision')  # true | false | null
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400

    sess['results']['engineer_bending_decision'] = decision
    if decision is not None:
        sess['results']['is_bended'] = decision
        sess['results']['final_bending_decision'] = 'engineer'
    else:
        sess['results']['is_bended'] = sess['results'].get('bend_angle', 0) > 2.0
        sess['results']['final_bending_decision'] = 'program'

    return jsonify({'success': True, 'is_bended': sess['results']['is_bended']})


@pp_bp.route('/thickness-data/<session_id>', methods=['GET'])
def thickness_data(session_id):
    """Return thickness sampling points with color coding for 3D visualization."""
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '会话不存在'}), 404

    r = sess['results']
    wt_data = r.get('wall_thickness_data') or r.get('centerline_perimeter_data') or []

    # Build samples list
    samples = []
    thickness_values = []

    if isinstance(wt_data, list):
        for item in wt_data:
            pos = item.get('中心线长度(mm)', 0)
            thickness = item.get('壁厚(mm)', 0)
            if thickness:
                thickness_values.append(thickness)

        # Calculate P10/P90 for color coding
        if thickness_values:
            import numpy as np
            p10 = np.percentile(thickness_values, 10)
            p90 = np.percentile(thickness_values, 90)

            for item in wt_data:
                thickness = item.get('壁厚(mm)', 0)
                if thickness:
                    # Determine color based on P10/P90 range
                    if thickness < p10 or thickness > p90:
                        color = 'Warning'
                    else:
                        color = 'Core'

                    samples.append({
                        'x': item.get('x', 0),
                        'y': item.get('y', 0),
                        'z': item.get('z', 0),
                        'value': thickness,
                        'color': color,
                    })

    # Calculate stats
    stats = {}
    if thickness_values:
        import numpy as np
        arr = np.array(thickness_values)
        stats = {
            'median_mm': float(np.median(arr)),
            'mean_mm': float(np.mean(arr)),
            'min_mm': float(np.min(arr)),
            'max_mm': float(np.max(arr)),
            'count': len(thickness_values),
        }

    return jsonify({
        'success': True,
        'samples': samples,
        'stats': stats,
    })


@pp_bp.route('/stl-file/<session_id>', methods=['GET'])
def serve_stl_file(session_id):
    """Serve the STL file for 3D viewer."""
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess:
        return jsonify({'success': False, 'message': '会话不存在'}), 404
    
    file_path = sess.get('file_path', '')
    if not file_path or not os.path.exists(file_path):
        return jsonify({'success': False, 'message': 'STL文件不存在'}), 404
    
    return send_file(file_path, mimetype='application/octet-stream')


# ─────────────────────────── 3D visualization ───────────────────────────

@pp_bp.route('/viz/3d', methods=['GET'])
def viz_3d():
    """Return plotly 3D figure as dict."""
    session_id = request.args.get('id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('analyzer'):
        return jsonify({'success': False, 'message': '分析会话不存在'}), 400

    try:
        fig_dict = sess['analyzer'].create_3d_visualization().to_dict()
        return jsonify({'success': True, 'figure': fig_dict})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─────────────────────────── Apply to optimization ───────────────────────────

@pp_bp.route('/apply-to-optimization', methods=['POST'])
def apply_to_optimization():
    """Mark session ready for TAB2."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400
    sess['ready_for_tab2'] = True
    return jsonify({'success': True, 'message': '已解锁工艺优化'})


# ─────────────────────────── Clear mesh cache ───────────────────────────

@pp_bp.route('/clear-mesh-cache', methods=['POST'])
def clear_mesh_cache():
    """Clear mesh subdivision cache."""
    import shutil
    if os.path.exists(PP_MESH_CACHE_DIR):
        shutil.rmtree(PP_MESH_CACHE_DIR)
        os.makedirs(PP_MESH_CACHE_DIR, exist_ok=True)
    return jsonify({'success': True, 'message': '网格缓存已清除'})


# ─────────────────────────── Database: tubes ───────────────────────────

@pp_bp.route('/tubes', methods=['GET'])
def tubes_list():
    """List all saved tube analyses (with enriched metadata)."""
    search = request.args.get('search', '')
    try:
        df = list_database_tubes(PP_TUBE_DB)
        if search:
            mask = df['显示名称'].str.contains(search, case=False, na=False) | \
                df['文件名'].str.contains(search, case=False, na=False)
            df = df[mask]
        return jsonify({
            'success': True,
            'tubes': df.to_dict(orient='records'),
            'total': len(df),
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@pp_bp.route('/tubes/<int:tube_id>', methods=['GET'])
def tubes_get(tube_id):
    """Get a single tube by ID (legacy, mostly diagnostic)."""
    try:
        result = get_tube_by_id(tube_id, PP_TUBE_DB)
        if result is None:
            return jsonify({'success': False, 'message': '未找到记录'}), 404
        return jsonify({'success': True, 'tube': result})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@pp_bp.route('/tubes/load', methods=['POST'])
def tubes_load():
    """Load a saved tube from DB into a fresh session.

    The restored session is a 1:1 mirror of an upload-analysis session,
    so the front-end's normal post-analysis flow (``/session-info`` →
    render charts + 3D + stats) works without any special-casing.
    """
    data = request.get_json(silent=True) or {}
    tube_id = data.get('tube_id')
    if not tube_id:
        return jsonify({'success': False, 'message': '缺少tube_id'}), 400

    try:
        record = get_full_analysis(int(tube_id), PP_TUBE_DB)
        if record is None:
            return jsonify({'success': False, 'message': '未找到记录'}), 404

        results = record.get('results')
        if not isinstance(results, dict):
            return jsonify({
                'success': False,
                'message': '记录缺少完整分析数据，请重新上传分析后保存。',
            }), 400

        results['from_database'] = True
        results.setdefault('is_bended', False)
        results.setdefault('bend_angle', 0)
        results.setdefault('L4', 0)
        results.setdefault('segments', record.get('segments') or {})

        session_id = f"db_{tube_id}"
        with _session_lock:
            _pp_sessions[session_id] = {
                'algorithm': results.get('algorithm', 'A'),
                'sparse_step_mm': results.get('sparse_step_mm', 25.0),
                'file_path': record.get('source_file_path') or '',
                'file_type': (record.get('source_file_type') or '').lower(),
                'original_filename': record.get('display_name') or record.get('file_name') or '',
                'progress': {
                    'pct': 100, 'message': '已从数据库加载',
                    'done': True, 'error': None,
                },
                'results': results,
                'ready_for_tab2': True,
                'tube_id': int(tube_id),
            }

        return jsonify({
            'success': True,
            'session_id': session_id,
            'tube_id': int(tube_id),
            'display_name': record.get('display_name'),
            'file_name': record.get('file_name'),
            'algorithm': results.get('algorithm', 'A'),
            'centerline_length': results.get('centerline_length', 0),
            'actual_z_length': results.get('actual_z_length', 0),
            'sections_count': len(results.get('sections_full') or []),
            'ready_for_tab2': True,
        })
    except Exception as e:
        logger.error(f"PP tubes_load error: {e}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@pp_bp.route('/tubes/rename', methods=['POST'])
def tubes_rename():
    """Rename a saved tube (updates display_name only, file_name is the
    DB key and stays intact)."""
    data = request.get_json(silent=True) or {}
    tube_id = data.get('tube_id')
    new_name = (data.get('name') or '').strip()
    if not tube_id:
        return jsonify({'success': False, 'message': '缺少tube_id'}), 400
    if not new_name:
        return jsonify({'success': False, 'message': '新名称不能为空'}), 400
    try:
        ok = rename_tube(int(tube_id), new_name, PP_TUBE_DB)
        if not ok:
            return jsonify({'success': False, 'message': '未找到记录或更新失败'}), 404
        return jsonify({'success': True, 'tube_id': int(tube_id), 'display_name': new_name})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@pp_bp.route('/tubes/delete', methods=['POST'])
def tubes_delete():
    """Delete multiple tubes from DB."""
    data = request.get_json(silent=True) or {}
    ids = data.get('ids', [])
    if not ids:
        return jsonify({'success': False, 'message': '缺少ids'}), 400

    try:
        deleted = delete_multiple_tube_data(ids, PP_TUBE_DB)
        return jsonify({'success': True, 'deleted': deleted})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@pp_bp.route('/tubes/save', methods=['POST'])
def tubes_save():
    """Save the current session's full analysis to the DB.

    Persists the complete ``results`` payload (sections_full, sparse
    sections, mesh_data, bounding_box, etc.) so a subsequent ``/tubes/
    load`` can rehydrate a session that behaves identically to a fresh
    upload + analysis.
    """
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    display_name = (data.get('display_name') or '').strip() or None
    manual_segments = data.get('manual_segments') or None
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400

    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400

    results = sess['results']

    # Bundle the user-confirmed wall-thickness segmentation alongside the
    # auto-analysis. This is what "把长度-壁厚对应关系" actually persists.
    if manual_segments:
        try:
            results = dict(results)
            results['manual_segments'] = manual_segments
            sess['results'] = results
        except Exception:
            pass
    original_name = sess.get('original_filename') or 'unknown'
    src_path = sess.get('file_path') or ''
    src_type = (sess.get('file_type') or os.path.splitext(original_name)[1].lstrip('.') or '').lower()
    file_hash = ''

    # Copy the source file into a permanent location so subsequent loads
    # can re-display the original mesh even after the upload cache is purged.
    saved_path = None
    if src_path and os.path.exists(src_path):
        try:
            os.makedirs(PP_TUBE_SAVED_DIR, exist_ok=True)
            safe_orig = secure_filename(original_name) or 'tube'
            unique_prefix = uuid.uuid4().hex[:8]
            saved_path = os.path.join(
                PP_TUBE_SAVED_DIR, f"{unique_prefix}_{safe_orig}"
            )
            shutil.copy2(src_path, saved_path)
            try:
                import hashlib
                h = hashlib.sha256()
                with open(saved_path, 'rb') as fh:
                    for chunk in iter(lambda: fh.read(1 << 16), b''):
                        h.update(chunk)
                file_hash = h.hexdigest()
            except Exception:
                file_hash = ''
        except Exception as exc:
            logger.warning("复制源文件失败，将跳过源文件保存: %s", exc)
            saved_path = None

    try:
        tube_id = save_full_analysis(
            file_name=original_name,
            display_name=display_name or original_name,
            source_file_path=saved_path or '',
            source_file_type=src_type,
            file_hash=file_hash,
            payload=results,
            db_path=PP_TUBE_DB,
        )
        if tube_id < 0:
            return jsonify({'success': False, 'message': '保存失败'}), 500
        return jsonify({
            'success': True,
            'message': '保存成功',
            'tube_id': tube_id,
            'display_name': display_name or original_name,
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


# ─────────────────────────── TAB2: Wall Thickness Segments ───────────────────────────

@pp_bp.route('/thickness-segments', methods=['GET'])
def thickness_segments():
    """Auto-detect wall-thickness segmentation from the current analysis.

    Returns a 1mm-sampled curve plus an initial suggested TL/T breakdown
    that the front-end can present for visual correction.
    """
    session_id = request.args.get('id') or request.args.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400
    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400

    sections_full = sess['results'].get('sections_full') or []
    detection = detect_wall_thickness_segments(sections_full)
    if 'error' in detection:
        return jsonify({'success': False, 'message': detection['error']}), 400

    return jsonify({
        'success': True,
        'session_id': session_id,
        **detection,
    })


# ─────────────────────────── TAB2: Manual Input ───────────────────────────

@pp_bp.route('/save-manual-params', methods=['POST'])
def save_manual_params():
    """Persist the user-corrected wall-thickness segmentation.

    Accepts the canonical TL/T values produced by the interactive curve
    editor in ``frontend/src/views/upload/ManualInput.vue``. Generates a
    1 mm-step thickness curve, fuses it with the previously analysed
    perimeter samples and stores the result in the session.
    """
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400

    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '会话不存在或分析尚未完成'}), 400

    def _f(key: str) -> float:
        try:
            return float(data.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    tl_t_values = {
        'TL1': _f('TL1'), 'TLM1': _f('TLM1'),
        'TL2': _f('TL2'), 'TLM2': _f('TLM2'),
        'TL3': _f('TL3'), 'TLM3': _f('TLM3'),
        'TL4': _f('TL4'),
        'T1': _f('T1'), 'T2': _f('T2'),
        'T3': _f('T3'), 'T4': _f('T4'),
    }

    # Cascading zero rule: an interior zero collapses everything after it
    cascade_keys = ['TL1', 'TLM1', 'TL2', 'TLM2', 'TL3', 'TLM3', 'TL4']
    collapse_from = None
    for i, k in enumerate(cascade_keys):
        if tl_t_values[k] <= 0 and i > 0:
            collapse_from = i
            break
    if collapse_from is not None:
        for k in cascade_keys[collapse_from:]:
            tl_t_values[k] = 0.0

    total_input_length = sum(tl_t_values[k] for k in cascade_keys)

    # Validation
    results = sess['results']
    model_length = (
        results.get('actual_z_length')
        or results.get('centerline_length')
        or 0.0
    )
    errors = []
    if tl_t_values['TL1'] <= 0:
        errors.append('TL1 长度必须大于 0')
    if tl_t_values['T1'] <= 0:
        errors.append('T1 壁厚必须大于 0')
    if tl_t_values['TLM1'] > 0 and tl_t_values['T2'] <= 0:
        errors.append('当 TLM1 ≠ 0 时，T2 必须有值')
    if tl_t_values['TLM2'] > 0 and tl_t_values['T3'] <= 0:
        errors.append('当 TLM2 ≠ 0 时，T3 必须有值')
    if tl_t_values['TLM3'] > 0 and tl_t_values['T4'] <= 0:
        errors.append('当 TLM3 ≠ 0 时，T4 必须有值')
    if model_length > 0:
        diff = abs(total_input_length - model_length)
        if diff > 5:
            errors.append(
                f'总长度 {total_input_length:.1f} mm 与模型中心线长度 '
                f'{model_length:.1f} mm 相差 {diff:.1f} mm，超过 ±5mm'
            )
    if errors:
        return jsonify({
            'success': False,
            'errors': errors,
            'total_input_length': total_input_length,
        })

    curve = thickness_curve_from_tl_t(tl_t_values, step_mm=1.0)
    lengths_grid = np.asarray(curve['length_mm'], dtype=float)
    thickness_grid = np.asarray(curve['thickness_mm'], dtype=float)

    # Interpolate the perimeter onto the new length grid, falling back to
    # the original ``sections_full`` if no curated curve exists yet.
    sections_full = results.get('sections_full') or []
    orig_lengths = []
    orig_perims = []
    for sf in sections_full:
        cl = sf.get('cumulative_length')
        per = sf.get('perimeter')
        if cl is None or per is None:
            continue
        orig_lengths.append(float(cl))
        orig_perims.append(float(per))

    if orig_lengths:
        outer_circ = np.interp(
            lengths_grid,
            np.asarray(orig_lengths, dtype=float),
            np.asarray(orig_perims, dtype=float),
        )
    else:
        outer_circ = np.zeros_like(lengths_grid)

    wt_records = [
        {
            '中心线长度(mm)': round(float(l), 2),
            '壁厚(mm)': round(float(t), 3),
            '外径周长(mm)': round(float(p), 2),
        }
        for l, t, p in zip(lengths_grid, thickness_grid, outer_circ)
    ]

    sess['results']['wall_thickness_data'] = wt_records
    sess['results']['centerline_perimeter_data'] = wt_records
    sess['results']['segments'] = tl_t_values
    sess['results']['centerline_length'] = total_input_length
    sess['results']['actual_z_length'] = total_input_length
    sess['manual_params'] = tl_t_values

    return jsonify({
        'success': True,
        'message': '数据已保存',
        'total_length': total_input_length,
        'data_points': len(wt_records),
        'segments': tl_t_values,
    })


@pp_bp.route('/upload-manual-file', methods=['POST'])
def upload_manual_file():
    """Upload CSV/XLSX file with wall thickness data."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    file = request.files['file']
    session_id = request.form.get('session_id')

    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400

    if not file.filename:
        return jsonify({'success': False, 'message': '文件名为空'}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ('.csv', '.xlsx', '.xls'):
        return jsonify({'success': False, 'message': '请上传CSV或XLSX文件'}), 400

    try:
        import pandas as pd
        if ext == '.csv':
            df = pd.read_csv(file)
        else:
            df = pd.read_excel(file)

        # Validate required columns
        required = ['中心线长度(mm)', '外径周长(mm)']
        for col in required:
            if col not in df.columns:
                return jsonify({'success': False, 'message': f'缺少必需列: {col}'}), 400

        # Convert to list[dict]
        data_records = df.to_dict(orient='records')

        with _session_lock:
            sess = _pp_sessions.get(session_id)
        if not sess or not sess.get('results'):
            return jsonify({'success': False, 'message': '会话不存在'}), 400

        sess['results']['wall_thickness_data'] = data_records
        sess['results']['centerline_perimeter_data'] = data_records

        total_length = df['中心线长度(mm)'].max() if not df.empty else 0
        sess['results']['centerline_length'] = total_length
        sess['results']['actual_z_length'] = total_length

        return jsonify({
            'success': True,
            'message': '文件已上传并解析',
            'data_points': len(data_records),
            'total_length': total_length,
        })
    except Exception as e:
        logger.error(f"PP upload_manual_file error: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'文件解析失败: {str(e)}'}), 500


@pp_bp.route('/apply-to-tab3', methods=['POST'])
def apply_to_tab3():
    """Mark session ready for TAB3 optimization."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400

    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析尚未完成'}), 400

    sess['ready_for_tab3'] = True
    return jsonify({'success': True, 'message': '已解锁工艺参数优化'})


# ─────────────────────────── TAB3: Optimization ───────────────────────────

# In-memory optimization task tracking
_opt_tasks = {}
_opt_task_lock = threading.Lock()


@pp_bp.route('/optimize', methods=['POST'])
def run_optimize():
    """Start process parameter optimization (TAB3)."""
    data = request.get_json(silent=True) or {}
    session_id = data.get('session_id')
    population_size = data.get('population_size', 300)
    generations = data.get('generations', 200)
    repetitions = data.get('repetitions', 1)
    add1 = data.get('add1', 10)
    add2 = data.get('add2', 10)

    if not session_id:
        return jsonify({'success': False, 'message': '缺少session_id'}), 400

    with _session_lock:
        sess = _pp_sessions.get(session_id)
    if not sess or not sess.get('results'):
        return jsonify({'success': False, 'message': '分析会话不存在'}), 400

    results = sess['results']

    # Build optimization input
    analysis_input = {
        'wall_thickness_data': results.get('wall_thickness_data', []),
        'segments': results.get('segments', {}),
        'actual_z_length': results.get('actual_z_length', 0),
        'volume': results.get('volume', 0),
    }

    task_id = f"opt_{session_id}_{int(time.time())}"
    with _opt_task_lock:
        _opt_tasks[task_id] = {
            'progress': {'pct': 0, 'message': '启动优化...', 'done': False, 'error': None},
            'result': None,
        }

    def run_optimization():
        try:
            def progress_cb(pct, info):
                msg = info.get('status', '') if isinstance(info, dict) else str(info)
                with _opt_task_lock:
                    task = _opt_tasks.get(task_id)
                    if task:
                        task['progress'] = {'pct': pct, 'message': msg, 'done': False, 'error': None}

            opt_result = optimize_process_parameters(
                analysis_input,
                progress_callback=progress_cb,
                population_size=population_size,
                generations=generations,
                repetitions=repetitions,
                add1=add1,
                add2=add2,
            )

            with _opt_task_lock:
                task = _opt_tasks.get(task_id)
                if task:
                    task['result'] = opt_result
                    task['progress'] = {
                        'pct': 100, 'message': '优化完成',
                        'done': True, 'error': opt_result.get('error')
                    }
                    # Store in PP session for later use
                    sess['tab3_result'] = opt_result

        except Exception as e:
            logger.error(f"PP optimization error: {e}", exc_info=True)
            with _opt_task_lock:
                task = _opt_tasks.get(task_id)
                if task:
                    task['progress'] = {'pct': 0, 'message': str(e), 'done': True, 'error': str(e)}

    thread = threading.Thread(target=run_optimization, daemon=True)
    thread.start()

    return jsonify({'success': True, 'task_id': task_id})


@pp_bp.route('/optimize-status', methods=['GET'])
def optimize_status():
    """Poll optimization task progress."""
    task_id = request.args.get('task_id')
    if not task_id:
        return jsonify({'success': False, 'message': '缺少task_id'}), 400
    with _opt_task_lock:
        task = _opt_tasks.get(task_id)
    if not task:
        return jsonify({'success': False, 'message': '任务不存在'}), 404
    return jsonify({'success': True, 'progress': task['progress']})


@pp_bp.route('/optimize-result', methods=['GET'])
def optimize_result():
    """Get final optimization result."""
    task_id = request.args.get('task_id')
    if not task_id:
        return jsonify({'success': False, 'message': '缺少task_id'}), 400
    with _opt_task_lock:
        task = _opt_tasks.get(task_id)
    if not task:
        return jsonify({'success': False, 'message': '任务不存在'}), 404
    if not task.get('result'):
        return jsonify({'success': False, 'message': '优化尚未完成'}), 400

    result = task['result']
    return jsonify({'success': True, 'result': result})


