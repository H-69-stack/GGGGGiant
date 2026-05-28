"""Rotation tool API - STL rotation with Euler/axis-angle."""
import io
import os
import tempfile
from flask import Blueprint, request, jsonify, send_file
import trimesh
import numpy as np

rotation_bp = Blueprint('rotation', __name__)

# In-memory session storage
_rotation_sessions = {}


def _rot_matrix(axis: str, degrees: float) -> np.ndarray:
    """Build rotation matrix for given axis and degrees (right-hand rule)."""
    theta = np.deg2rad(degrees)
    c, s = float(np.cos(theta)), float(np.sin(theta))
    axis = axis.lower()
    if axis == "x":
        return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=np.float64)
    if axis == "y":
        return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=np.float64)
    if axis == "z":
        return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float64)
    raise ValueError(f"Unsupported axis: {axis}")


def _load_mesh(data: bytes) -> trimesh.Trimesh:
    """Load STL bytes into a cleaned Trimesh."""
    mesh = trimesh.load(io.BytesIO(data), file_type="stl")
    if isinstance(mesh, trimesh.Scene):
        mesh = trimesh.util.concatenate(tuple(mesh.dump()))
    if not isinstance(mesh, trimesh.Trimesh):
        raise ValueError("无法解析 STL：结果不是 Trimesh")
    mesh = mesh.copy()
    mesh.remove_duplicate_faces()
    mesh.remove_degenerate_faces()
    mesh.remove_unreferenced_vertices()
    mesh.process(validate=True)
    return mesh


@rotation_bp.route('/upload', methods=['POST'])
def upload_stl():
    """Upload STL file for rotation."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    file = request.files['file']
    if not file.filename.lower().endswith('.stl'):
        return jsonify({'success': False, 'message': '请上传STL文件'}), 400

    try:
        mesh = _load_mesh(file.read())
        session_id = f"rot_{os.urandom(4).hex()}"
        _rotation_sessions[session_id] = {
            'orig_mesh': mesh,
            'cur_mesh': mesh.copy(),
            'filename': file.filename.rsplit('.', 1)[0] + '_rotated.stl'
        }
        return jsonify({
            'success': True,
            'session_id': session_id,
            'filename': _rotation_sessions[session_id]['filename']
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rotation_bp.route('/transform', methods=['POST'])
def transform():
    """Apply rotation to the current mesh."""
    data = request.get_json()
    session_id = data.get('session_id')

    if session_id not in _rotation_sessions:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    axis = data.get('axis', 'z').lower()
    degrees = data.get('degrees', 0)

    if axis not in ('x', 'y', 'z'):
        return jsonify({'success': False, 'message': f'不支持的轴: {axis}'}), 400

    try:
        session = _rotation_sessions[session_id]
        r = _rot_matrix(axis, degrees)
        # Accumulate rotation: new rotation is applied on top of current
        m = session['cur_mesh'].copy()
        verts = np.asarray(m.vertices, dtype=np.float64)
        m.vertices = (verts @ r.T).astype(np.float64)
        m.rezero()
        session['cur_mesh'] = m
        return jsonify({'success': True, 'message': '旋转完成'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rotation_bp.route('/reset', methods=['POST'])
def reset():
    """Reset rotation to original."""
    data = request.get_json()
    session_id = data.get('session_id')

    if session_id not in _rotation_sessions:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    session = _rotation_sessions[session_id]
    session['cur_mesh'] = session['orig_mesh'].copy()
    return jsonify({'success': True, 'message': '已重置'})


@rotation_bp.route('/download/<session_id>', methods=['GET'])
def download_stl(session_id):
    """Download rotated STL file."""
    if session_id not in _rotation_sessions:
        return jsonify({'success': False, 'message': '会话不存在'}), 404

    session = _rotation_sessions[session_id]
    try:
        stl_bytes = session['cur_mesh'].export(file_type='stl')
        return send_file(
            io.BytesIO(stl_bytes),
            as_attachment=True,
            download_name=session['filename'],
            mimetype='model/stl'
        )
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
