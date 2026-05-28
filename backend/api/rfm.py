"""RFM (Rigid Film Forming) API."""
import os
import tempfile
from flask import Blueprint, request, jsonify, send_file
from core.rfm.processors import BellingProcessor, BendingProcessor, FlatteningProcessor, ShapingProcessor

rfm_bp = Blueprint('rfm', __name__)

# Processor instances per session
_processors = {}

PROCESSOR_MAP = {
    'belling': BellingProcessor,
    'bending': BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping': ShapingProcessor,
}


@rfm_bp.route('/upload', methods=['POST'])
def upload_stl():
    """Upload STL file for RFM processing."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': '未上传文件'}), 400

    operation = request.form.get('operation', 'belling')
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    file = request.files['file']
    if not file.filename.lower().endswith('.stl'):
        return jsonify({'success': False, 'message': '请上传STL文件'}), 400

    # Save file
    processor = PROCESSOR_MAP[operation]()
    with tempfile.NamedTemporaryFile(suffix='.stl', delete=False) as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        processor.load_stl(tmp_path)
        session_id = os.path.basename(tmp_path).replace('.stl', '')
        _processors[session_id] = processor

        return jsonify({
            'success': True,
            'session_id': session_id,
            'operation': operation,
            'filename': file.filename
        })
    except Exception as e:
        os.unlink(tmp_path)
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/analyze', methods=['POST'])
def analyze():
    """Analyze uploaded STL for the given operation."""
    data = request.get_json()
    session_id = data.get('session_id')

    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        sections = processor.analyze_upload_stl()
        return jsonify({
            'success': True,
            'num_sections': len(sections) if sections else 0,
            'sections_preview': sections[:5] if sections else []
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/process', methods=['POST'])
def process():
    """Process the RFM operation with config."""
    data = request.get_json()
    session_id = data.get('session_id')
    config = data.get('config', {})

    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        processor.process(config)
        return jsonify({'success': True, 'message': '处理完成'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/generate', methods=['POST'])
def generate():
    """Generate 3D model."""
    data = request.get_json()
    session_id = data.get('session_id')

    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        mesh = processor.generate_model()
        if mesh is not None:
            stl_path = processor.export_stl()
            return jsonify({'success': True, 'stl_path': stl_path})
        return jsonify({'success': False, 'message': '模型生成失败'}), 500
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/download/<session_id>', methods=['GET'])
def download_stl(session_id):
    """Download generated STL file."""
    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 404

    processor = _processors[session_id]
    stl_path = processor.export_stl()
    if stl_path and os.path.exists(stl_path):
        return send_file(stl_path, as_attachment=True, download_name=os.path.basename(stl_path))
    return jsonify({'success': False, 'message': '文件不存在'}), 404


@rfm_bp.route('/saved-models/<operation>', methods=['GET'])
def get_saved_models(operation):
    """Get list of saved models for an operation."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400
    processor = PROCESSOR_MAP[operation]()
    models = processor.get_saved_models()
    return jsonify({'success': True, 'models': models})


@rfm_bp.route('/save', methods=['POST'])
def save():
    """Save current operation to database."""
    data = request.get_json()
    session_id = data.get('session_id')

    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        processor.save_to_database()
        return jsonify({'success': True, 'message': '保存成功'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/<operation>/previous-models', methods=['GET'])
def get_previous_models(operation):
    """List model names from previous operation's database."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400
    try:
        processor = PROCESSOR_MAP[operation]()
        models = processor.get_previous_models()
        return jsonify({'success': True, 'models': models})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/<operation>/load-previous', methods=['POST'])
def load_previous(operation):
    """Load a model from previous operation's database."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    data = request.get_json()
    model_name = data.get('model_name')
    if not model_name:
        return jsonify({'success': False, 'message': '缺少model_name'}), 400

    try:
        processor = PROCESSOR_MAP[operation]()
        processor.load_from_previous_operation(model_name)
        session_id = f"{operation}_{model_name}"
        _processors[session_id] = processor

        sections = processor.analyze_upload_stl()
        return jsonify({
            'success': True,
            'session_id': session_id,
            'num_sections': len(sections) if sections else 0,
            'data': processor.get_data(),
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/<operation>/judgement', methods=['POST'])
def compute_judgement(operation):
    """Compute section judgement for an operation."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    data = request.get_json()
    session_id = data.get('session_id')
    config = data.get('config', {})

    if session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        processor.current_operation_config = config
        # Call compute_judgement if available, otherwise compute during process
        if hasattr(processor, 'compute_judgement'):
            processor.compute_judgement()
        judgement = processor.get_judgement()
        return jsonify({'success': True, 'judgement': judgement})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/<operation>/sections', methods=['GET'])
def get_sections(operation):
    """Get section points preview."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    session_id = request.args.get('session_id')
    if not session_id or session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    try:
        sections = processor.get_sections_points()
        # Return first few sections to avoid huge responses
        return jsonify({
            'success': True,
            'num_sections': len(sections),
            'sections': sections[:10],
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@rfm_bp.route('/<operation>/data', methods=['GET'])
def get_data(operation):
    """Get current operation data."""
    if operation not in PROCESSOR_MAP:
        return jsonify({'success': False, 'message': f'未知操作: {operation}'}), 400

    session_id = request.args.get('session_id')
    if not session_id or session_id not in _processors:
        return jsonify({'success': False, 'message': '会话不存在'}), 400

    processor = _processors[session_id]
    return jsonify({'success': True, 'data': processor.get_data()})
