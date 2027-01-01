"""Persistent RFM sessions: measured geometry, process dimensions and CAD outputs."""
import base64
import copy
import io
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid

import numpy as np
from flask import Blueprint, request, jsonify, send_file
from config import PP_TUBE_DB, PP_DESIGN_DB, DATA_DIR
from core.pp.thickness_db import (
    list_database_tubes,
    get_full_analysis,
    get_summary_analysis,
    get_source_file_path,
    compact_sections_for_summary,
)
_ORIG_GET_FULL_ANALYSIS = get_full_analysis


def _load_tube_summary(tube_id, db_path):
    """优先走轻量 summary_payload；若外部测试 monkeypatch 了 get_full_analysis 则兼容调用之。"""
    if get_full_analysis is not _ORIG_GET_FULL_ANALYSIS:
        return get_full_analysis(tube_id, db_path)
    return get_summary_analysis(tube_id, db_path)
from core.pp.design_db import get_design as get_pp_design
from core.pp.process_length import rfm_process_length
from core.pp.profile_qa.length_correction import (
    apply_split_length_correction_to_sections,
    correction_args_from_validation,
)
from core.rfm.processors import (
    PROCESSOR_MAP,
    _trim_large_end_rows,
    detect_large_end_straight,
    flattening_defaults_for_rows,
    get_processor,
    identify_small_end_side,
    perimeter_series,
)
from core.rfm.quality import inspect_solid
from core.common.solid_geometry import cut_mold, mesh_from_shape, step_bytes

rfm_bp = Blueprint('rfm', __name__, url_prefix='/api/rfm')
logger = logging.getLogger(__name__)
_SESS_DIR = os.path.join(DATA_DIR, 'rfm_sessions')
os.makedirs(_SESS_DIR, exist_ok=True)


def _sess_file(sid):
    if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,120}', sid):
        raise ValueError('无效会话 ID')
    return os.path.join(_SESS_DIR, sid+'.json')


def _load_sess(sid):
    path = _sess_file(sid)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as stream:
        return json.load(stream)


def _save_sess(sid, data):
    _write_json(_sess_file(sid), data)

_RFM_OP_LABELS = {'shaping': '成型', 'belling': '扩口', 'flattening': '压扁', 'bending': '压弯'}
_RFM_MODEL_NAMES = {
    'shaping': '外径形腔',
    'belling': '扩口腔体',
    'flattening': '压扁模型',
    'bending': '压弯模型',
}


def _part_label(sess):
    """件号：优先会话里记录的 part_label，其次设计来源文件名。"""
    label = str(sess.get('part_label') or '').strip()
    if label:
        return label
    name = str(sess.get('source_file_name') or '').strip()
    if name:
        stem = os.path.splitext(os.path.basename(name))[0].strip()
        if stem:
            return stem
    design_id = sess.get('design_id')
    return f'design{design_id}' if design_id else '管件'


def _shaping_mode_tag(sess):
    cfg = sess.get('config') or {}
    mode = str(cfg.get('parting_mode') or 'ab').lower()
    topo = str(cfg.get('parting_topology') or 'three').lower()
    if mode == 'none':
        return '外壁实体'
    if mode == 'cd':
        ang = cfg.get('parting_angle', 45)
        try:
            ang_f = float(ang)
            ang_str = str(int(ang_f)) if ang_f.is_integer() else f'{ang_f:g}'
        except (TypeError, ValueError):
            ang_str = '45'
        head = f'C-D{ang_str}°'
    else:
        head = '1-2'
    tail = '三面' if topo == 'three' else ('四面' if topo == 'four' else '原曲面')
    return f'{head}{tail}'


def _download_name(sess, kind='', preview=False):
    """`件号_工序_模型__路线.step`；反切模具为 `件号_工序_反切模具.step`。"""
    part = _part_label(sess)
    op = sess.get('operation') or ''
    label = _RFM_OP_LABELS.get(op, op or '模型')
    ext = '.stl' if preview else '.step'
    bend_suffix = ''
    profile_suffix = ''
    iso_suffix = ''
    if op == 'bending':
        cfg = sess.get('config') or {}
        if str(cfg.get('bending_reference_mode') or 'centerline').strip().lower() == 'profile' and not sess.get('mold_info'):
            side = str(sess.get('bending_resolved_profile_side') or '').strip().lower()
            if side == 'upper':
                profile_suffix = '_型线基准_上'
            elif side == 'lower':
                profile_suffix = '_型线基准_下'
            else:
                profile_suffix = '_型线基准'
        bp = cfg.get('bend_percent')
        if bp is not None:
            bp_int = int(round(float(bp)))
            if bp_int != 100:
                bend_suffix = f'_弯度{bp_int}%'
    if op == 'shaping' and kind == 'mandrel':
        return f'{part}_{label}_芯轴{ext}'
    if sess.get('mold_info'):
        return f'{part}_{label}_反切模具{bend_suffix}{ext}'
    if kind == 'mandrel' or (not kind and op == 'belling'):
        model = '扩口芯轴'
    else:
        model = _RFM_MODEL_NAMES.get(op, '模型')
    if op == 'shaping' and not kind:
        return f'{part}_{label}_{model}{ext}'
    entity = sess.get((kind + '_' if kind else '') + 'entity') or {}
    route = entity.get('route') if isinstance(entity, dict) else None
    suffix = f'__{route}' if entity.get('applied') and route in ('c1', 'pipe') else ''
    return f'{part}_{label}_{model}{profile_suffix}{iso_suffix}{bend_suffix}{suffix}{ext}'

def _write_json(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


@rfm_bp.errorhandler(ValueError)
def invalid_request(exc):
    return jsonify(success=False, message=str(exc)), 400


@rfm_bp.errorhandler(RuntimeError)
def geometry_failure(exc):
    return jsonify(success=False, message='CAD 生成失败：'+str(exc)), 500


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError('请求必须是 JSON 对象')
    return data


def _require(sid):
    sess = _load_sess(sid)
    if sess is None:
        raise ValueError('会话不存在，请重新加载数据')
    return sess


# ---------------------------------------------------------------------------
# 端部口径（c1 / v1）：成型外径形腔要实体化，先确保该件有对应口径的测量缓存。
# 121 保形用 v1 口径，c1 外推用 c1 口径；缺缓存时后台测量，缓存与流水线共用。
# ---------------------------------------------------------------------------
_CALIBER_TASKS = {}
_CALIBER_LOCK = threading.Lock()
_CALIBER_KEEP = 30
_CALIBER_END_TREATMENTS = ('c1', 'v1')


def _design_part(design):
    """设计记录 → 源管件件号：优先 source_file_name，退回源文件 basename。"""
    name = str((design or {}).get('source_file_name') or '').strip()
    src = str((design or {}).get('source_file_path') or '').strip()
    stem = os.path.splitext(os.path.basename(name))[0].strip()
    if not stem and src:
        stem = os.path.splitext(os.path.basename(src))[0].strip()
    if not stem:
        raise ValueError('工艺设计缺少原始管件文件名，无法确定源管件')
    return stem


def _caliber_source(sess):
    """会话关联的设计 → (源管件件号, 源 STP 路径, 设计记录)。"""
    design = get_pp_design(int(sess.get('design_id') or 0), PP_DESIGN_DB)
    if not design:
        raise ValueError('工艺设计不存在，无法准备测量口径')
    src = design.get('source_file_path') or ''
    if not src or not os.path.isfile(src):
        raise ValueError('工艺设计缺少原始管件文件，无法测量 c1/v1 口径')
    return _design_part(design), src, design


def _measured_cache(part, end_treatment):
    from core.entity import settings as entity_settings
    treatment = str(end_treatment or '').strip().lower()
    if treatment not in _CALIBER_END_TREATMENTS:
        raise ValueError(f'未知端部口径：{end_treatment}（可选：c1 / v1）')
    return str(entity_settings.measured_path(part, treatment))


def _caliber_label(end_treatment):
    return 'c1' if str(end_treatment or '').strip().lower() == 'c1' else 'v1'


def _caliber_view(task):
    return {k: task.get(k) for k in (
        'task_id', 'status', 'progress', 'message', 'seconds', 'part',
        'cached', 'error', 'started_at', 'measured_path', 'end_treatment',
    )}


def _caliber_update(task_id, **fields):
    with _CALIBER_LOCK:
        task = _CALIBER_TASKS.get(task_id)
        if task is not None:
            task.update(fields)


def _caliber_worker(task_id, part, source, cache, force, end_treatment):
    from core.entity import prepare_proc, settings as entity_settings
    treatment = _caliber_label(end_treatment)
    stop = threading.Event()
    with _CALIBER_LOCK:
        task = _CALIBER_TASKS.get(task_id)
        if task is not None:
            task['_stop'] = stop
    state = {'pct': 0}

    def log(line):
        text = str(line or '')
        pct = None
        match = re.search(r'(\d+)\s*/\s*(\d+)', text)
        if match:
            done, total = int(match.group(1)), int(match.group(2))
            if total >= 10 and 0 <= done <= total:
                pct = int(100.0 * done / total)
        if pct is None:
            match = re.search(r'(\d+(?:\.\d+)?)\s*%', text)
            if match:
                pct = int(float(match.group(1)))
        fields = {'message': text[-200:]} if text else {}
        if pct is not None and pct > state['pct']:
            state['pct'] = min(99, pct)
            fields['progress'] = state['pct']
        if fields:
            _caliber_update(task_id, **fields)

    started = time.time()
    try:
        result = prepare_proc.run_prepare(
            part=part,
            step=source,
            end_treatment=treatment,
            out_root=str(entity_settings.OUT_ROOT),
            models=(),
            force=bool(force),
            log=log,
            stop_event=stop,
            timeout=7200.0,
            measure_only=True,
        )
        _caliber_update(
            task_id, status='done', progress=100,
            seconds=round(time.time() - started, 1),
            measured_path=result.get('measured_path'),
            cached=bool(result.get('cached')),
            message=f'{treatment} 测量完成',
        )
    except Exception as exc:  # noqa: BLE001 - 任务状态里报告
        cancelled = type(exc).__name__ == 'PrepareCancelled'
        _caliber_update(
            task_id,
            status='cancelled' if cancelled else 'error',
            seconds=round(time.time() - started, 1),
            error=None if cancelled else str(exc),
            message='已取消' if cancelled else f'{treatment} 测量失败：{exc}',
        )


def _start_caliber(sess, end_treatment, force=False):
    treatment = _caliber_label(end_treatment)
    if sess.get('operation') != 'shaping':
        raise ValueError('只有成型/外径形腔需要准备测量口径')
    part, source, _design = _caliber_source(sess)
    cache = _measured_cache(part, treatment)
    if os.path.isfile(cache) and not force:
        return {
            'status': 'cached', 'cached': True, 'progress': 100,
            'part': part, 'measured_path': cache, 'end_treatment': treatment,
            'message': f'已有 {treatment} 测量缓存，直接复用',
        }
    with _CALIBER_LOCK:
        for existing in _CALIBER_TASKS.values():
            if existing.get('status') in ('running', 'cancelling'):
                running = _caliber_label(existing.get('end_treatment'))
                raise ValueError(f'已有 {running} 测量在进行，请等它结束或先取消')
        task_id = treatment + '_' + uuid.uuid4().hex[:12]
        task = {
            'task_id': task_id, 'status': 'running', 'progress': 0,
            'message': f'正在启动 {treatment} 测量…', 'part': part, 'cached': False,
            'end_treatment': treatment,
            'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        _CALIBER_TASKS[task_id] = task
        finished = [k for k, v in _CALIBER_TASKS.items()
                    if v.get('status') in ('done', 'error', 'cancelled')]
        for key in finished[:-_CALIBER_KEEP]:
            _CALIBER_TASKS.pop(key, None)
    threading.Thread(
        target=_caliber_worker,
        args=(task_id, part, source, cache, force, treatment),
        daemon=True,
    ).start()
    return _caliber_view(task)


def _caliber_prepare(treatment):
    data = _body()
    sess = _require(data.get('session_id'))
    return jsonify(success=True, **_start_caliber(sess, treatment, bool(data.get('force'))))


def _caliber_status(task_id):
    with _CALIBER_LOCK:
        task = _CALIBER_TASKS.get(task_id)
    if task is None:
        raise ValueError('测量任务不存在或已过期')
    return jsonify(success=True, **_caliber_view(task))


def _caliber_cancel(task_id):
    with _CALIBER_LOCK:
        task = _CALIBER_TASKS.get(task_id)
        stop = task.get('_stop') if task else None
    if task is None:
        raise ValueError('测量任务不存在或已过期')
    if stop is not None:
        stop.set()
    treatment = _caliber_label(task.get('end_treatment'))
    _caliber_update(task_id, status='cancelling', message=f'正在取消 {treatment} 测量…')
    return jsonify(success=True, **_caliber_view(task))


# 旧名字（v1 口径）保留，供既有调用方/测试使用
_v1_source = _caliber_source


def _v1_cache(part):
    return _measured_cache(part, 'v1')


@rfm_bp.route('/v1/prepare', methods=['POST'])
def v1_prepare():
    return _caliber_prepare('v1')


@rfm_bp.route('/c1/prepare', methods=['POST'])
def c1_prepare():
    return _caliber_prepare('c1')


@rfm_bp.route('/v1/status/<task_id>')
def v1_status(task_id):
    return _caliber_status(task_id)


@rfm_bp.route('/c1/status/<task_id>')
def c1_status(task_id):
    return _caliber_status(task_id)


@rfm_bp.route('/v1/cancel/<task_id>', methods=['POST'])
def v1_cancel(task_id):
    return _caliber_cancel(task_id)


@rfm_bp.route('/c1/cancel/<task_id>', methods=['POST'])
def c1_cancel(task_id):
    return _caliber_cancel(task_id)


_QA_AUTO_PASS_MAX_STATIONS = 3
_QA_AUTO_PASS_MAX_NORMAL_DEG = 5.0
_QA_AUTO_PASS_MAX_END_REJECTED = 2
_QA_STRICT = os.environ.get('GTAPP_QA_STRICT', '').strip().lower() in ('1', 'true', 'yes', 'on')


def measurement_review_summary(results):
    """Describe the review flags on a stored measurement (no exception raised)."""
    quality = results.get('analysis_quality') or {}
    sections = results.get('measured_sections_full') or results.get('sections_full') or []
    flagged = [s for s in sections if s.get('measurement_status') == 'needs_review']
    rejected = quality.get('rejected_sections') or []
    try:
        count = int(quality.get('review_station_count') or 0)
    except (TypeError, ValueError):
        count = 0
    count = max(count, len(flagged))
    max_normal = quality.get('max_normal_deviation_deg')
    for section in flagged:
        value = section.get('normal_deviation_deg')
        if value is not None and (max_normal is None or float(value) > float(max_normal)):
            max_normal = value
    max_residual = quality.get('max_centroid_residual_mm')
    for section in flagged:
        value = section.get('centroid_residual_mm')
        if value is not None and (max_residual is None or float(value) > float(max_residual)):
            max_residual = value
    wall_bad = any(
        float(s.get('wall_thickness_min') or 0) < 0.1 * float(s.get('wall_thickness') or 0)
        for s in flagged
    )
    try:
        normal_value = float(max_normal) if max_normal is not None else None
    except (TypeError, ValueError):
        normal_value = None
    try:
        residual_value = float(max_residual) if max_residual is not None else None
    except (TypeError, ValueError):
        residual_value = None

    qa_passed = str((results.get('qa') or {}).get('status') or '') == 'QA_PASS'
    endpoint_rejected_only = False
    if rejected and len(rejected) <= _QA_AUTO_PASS_MAX_END_REJECTED and len(sections) >= 10:
        total_stations = len(sections) + len(rejected)
        all_end = True
        for item in rejected:
            if not isinstance(item, dict) or item.get('index') is None:
                all_end = False
                break
            try:
                idx = int(item['index'])
            except (TypeError, ValueError):
                all_end = False
                break
            if not (idx <= 1 or idx >= total_stations - 2):
                all_end = False
                break
        endpoint_rejected_only = all_end

    blocked = bool(count or rejected or flagged)
    minor_review_ok = (
        0 < count <= _QA_AUTO_PASS_MAX_STATIONS
        and normal_value is not None
        and normal_value <= _QA_AUTO_PASS_MAX_NORMAL_DEG
    )
    auto_passable = bool(
        blocked
        and not wall_bad
        and (residual_value is None or residual_value <= 0.2)
        and (
            (not rejected and minor_review_ok)
            or (endpoint_rejected_only and (count == 0 or minor_review_ok))
        )
    )
    return {
        'blocked': blocked,
        'review_station_count': count,
        'rejected_count': len(rejected),
        'max_normal_deviation_deg': normal_value,
        'max_centroid_residual_mm': residual_value,
        'wall_thickness_abnormal': wall_bad,
        'acknowledged': bool(quality.get('review_acknowledged')),
        'qa_passed': qa_passed,
        'endpoint_rejected_only': endpoint_rejected_only,
        'auto_passable': auto_passable,
        'auto_pass_max_stations': _QA_AUTO_PASS_MAX_STATIONS,
        'auto_pass_max_normal_deg': _QA_AUTO_PASS_MAX_NORMAL_DEG,
    }


def check_measurement_quality(results, *, auto_pass=True):
    """Block clearly unreliable measurements, warn through tiny ones.

    A single station at 2.1° used to block the whole design with no way for the
    operator to continue. Stations that only squeak past the 2°–5° normal
    threshold, or <=2 endpoint stations grazed off the tube rim, now pass with
    a warning; confirmed QA_PASS or explicit operator acknowledgement also
    allows <=2 rejected stations through.
    """
    info = measurement_review_summary(results)
    if not info['blocked']:
        return info
    if info['acknowledged'] and info['rejected_count'] <= _QA_AUTO_PASS_MAX_END_REJECTED:
        logger.info(
            '管件测量待复核/少量剔除截面已由操作员确认放行：待复核 %s 站，剔除 %s 站',
            info['review_station_count'],
            info['rejected_count'],
        )
        return info
    if (
        info['qa_passed']
        and not info['wall_thickness_abnormal']
        and info['rejected_count'] <= _QA_AUTO_PASS_MAX_END_REJECTED
    ):
        logger.warning(
            '管件形线 QA 已通过，少量异常截面按警告放行：待复核 %s 站，剔除 %s 站',
            info['review_station_count'],
            info['rejected_count'],
        )
        info['qa_passed_override'] = True
        return info
    if auto_pass and not _QA_STRICT and info['auto_passable']:
        logger.warning(
            '管件测量存在轻微异常（待复核 %s 站，最大法向偏差 %.3f°，端部剔除 %s 站），按警告自动放行',
            info['review_station_count'],
            info['max_normal_deviation_deg'] or 0.0,
            info['rejected_count'],
        )
        info['auto_passed'] = True
        return info
    detail = ''
    if info['review_station_count']:
        detail = f'（{info["review_station_count"]} 个待复核截面'
        if info['max_normal_deviation_deg'] is not None:
            detail += f'，最大法向偏差 {info["max_normal_deviation_deg"]:.2f}°'
        detail += '）'
    elif info['rejected_count']:
        detail = f'（{info["rejected_count"]} 个截面被剔除）'
    error = ValueError('管件测量未通过校核，存在待复核或缺失截面；请先修正读取结果' + detail)
    error.details = info
    raise error


def _sections_for_rfm(results):
    lv = results.get('length_validation') or (results.get('qa') or {}).get('length_validation') or {}
    args = correction_args_from_validation(lv)
    source = results.get('stp_sections_full') or results.get('sections_full') or results.get('measured_sections_full') or []
    if args and len(source) >= 2:
        try:
            return apply_split_length_correction_to_sections(source, **args)
        except ValueError:
            pass
    return list(results.get('sections_full') or source or [])


def _config(config):
    if not isinstance(config, dict):
        raise ValueError('config 必须是对象')
    ranges = {
        'belling_length': (0.01, 100000), 'wall_thickness': (0.001, 1000),
        'length_allowance': (0, 1000), 'resample_step_mm': (.2, 5),
        'revolve_segments': (32, 256), 'flattening_length': (.01, 100000),
        'transition_length': (0, 100000), 'flattening_allowance': (0, 50),
        'perimeter_offset_mm': (1.0, 8.0),
        'total_length': (.01, 100000), 'num_sections': (2, 1000),
        'section_points': (32, 512), 'loft_axial_subdiv': (1, 4),
        'ellipse_x': (.01, 1000), 'ellipse_y': (.01, 1000),
        'flattening_ratio': (.1, 10),
        'bend_percent': (0, 120),
        'parting_angle': (-89.999, 89.999),
        'mold_margin': (1, 500), 'mold_size_x': (.01, 100000),
        'mold_size_y': (.01, 100000), 'mold_size_z': (.01, 100000),
    }
    result = {}
    for key, value in config.items():
        if key == 'wall_thickness_source':
            if value not in ('data', 'constant'):
                raise ValueError('芯轴壁厚来源必须是 data 或 constant')
            result[key] = value
        elif key == 'parting_mode':
            mode = str(value or 'ab').strip().lower()
            if mode not in ('ab', 'cd', 'none'):
                raise ValueError('分型模式仅支持 ab（1–2 最长竖直线段）、cd（C–D 斜对角）或 none（仅外壁实体）')
            result[key] = mode
        elif key == 'parting_topology':
            topo = str(value or 'three').strip().lower()
            if topo not in ('three', 'four', 'exact'):
                raise ValueError('输出结构仅支持 three（三面实体）、four（四面实体）或 exact（保留原曲面）')
            result[key] = topo
        elif key == 'press_axis':
            axis = str(value or 'y').strip().lower()
            if axis not in ('x', 'y', 'z'):
                raise ValueError('压板方向必须是 x / y / z')
            result[key] = axis
        elif key == 'bending_reference_mode':
            mode = str(value or 'centerline').strip().lower()
            if mode not in ('centerline', 'profile'):
                raise ValueError('压弯基准链路仅支持 centerline 或 profile')
            result[key] = mode
        elif key == 'bending_profile_side':
            side = str(value or 'auto').strip().lower()
            if side not in ('auto', 'upper', 'lower'):
                raise ValueError('基准型线选择仅支持 auto / upper / lower')
            result[key] = side
        elif key in ('mold_enabled', 'mold_auto_size', 'flattening_executed', 'canonical_align', 'match_cavity_length', 'exclude_large_end_straight', 'trim_non_monotonic_bend', 'smooth_large_end_isocline'):
            if not isinstance(value, bool):
                raise ValueError(key+' 必须是布尔值')
            result[key] = value
        elif key in ('ellipse_x', 'ellipse_y', 'total_length', 'flattening_ratio') and value is None:
            result[key] = None
        elif key in ranges and value is not None and value != '':
            if isinstance(value, bool):
                raise ValueError(key+' 必须是数值')
            try:
                v = float(value)
            except (ValueError, TypeError):
                raise ValueError(key+' 必须是数值')
            lo, hi = ranges[key]
            if not np.isfinite(v) or not lo <= v <= hi:
                raise ValueError(f'{key} 必须在 {lo}–{hi} 范围内')
            if key == 'parting_angle' and abs(v) <= 0:
                raise ValueError('斜对角角度绝对值必须大于 0° 且小于 90°')
            if key == 'bend_percent' and not v.is_integer():
                raise ValueError('bend_percent 必须是 0–120 范围内的整数')
            result[key] = int(v) if key in ('num_sections', 'section_points', 'loft_axial_subdiv', 'revolve_segments', 'bend_percent') else v
    if bool(result.get('ellipse_x')) != bool(result.get('ellipse_y')):
        raise ValueError('椭圆 X/Y 全轴长必须一起填写')
    return result


def _resolve_bending_centerline_for_sess(sess):
    """按优先级解析压弯中心线（仅算法 A/B/未知启用真中心线补提，算法 C 直接复用清洗后的截面形心）。

    返回 ``(true_centerline_or_none, source_key, warning_or_none)``。
    """
    if sess.get('operation') != 'bending':
        return None, 'sections', None
    alg = str(sess.get('algorithm') or '').upper()
    if alg == 'C':
        return None, 'algorithm_c_sections', None

    cached = sess.get('extracted_true_centerline')
    if cached and len(cached) >= 4:
        return cached, 'step_extracted_cached', None

    canon = sess.get('canonical_preprocessing') or {}
    coarse = canon.get('coarse_centerline')
    if coarse and len(coarse) >= 4:
        return coarse, 'canonical_coarse', None

    # 尝试从本地源 STEP 补提一次真中心线并缓存到会话
    try:
        step_path = _resolve_shaping_step(sess)
    except ValueError:
        step_path = None
    if step_path:
        try:
            from core.rfm.bending_centerline import extract_step_true_centerline
            cl = extract_step_true_centerline(step_path)
            cl_list = cl.tolist()
            sess['extracted_true_centerline'] = cl_list
            return cl_list, 'step_extracted', None
        except Exception as exc:  # noqa: BLE001
            logger.warning('压弯从源 STEP 补提真中心线失败，将回退至截面形心清洗：%s', exc)
            return None, 'section_centroid_fallback', (
                f'从源 STEP 提取真中心线失败（{exc}），压弯中心线已自动回退为清洗光顺后的测量截面形心'
            )

    return None, 'section_centroid_fallback', (
        '未找到源 STEP 文件（或源件为 STL），压弯中心线已自动回退为清洗光顺后的测量截面形心'
    )


def _has_valid_profile_lines(plines):
    if not isinstance(plines, dict):
        return False
    for key in ('upper', 'lower'):
        entry = plines.get(key)
        if isinstance(entry, dict) and isinstance(entry.get('points'), list) and len(entry['points']) >= 2:
            return True
    return False


def _resolve_bending_profile_for_sess(sess):
    """按优先级解析压弯链路二基准型线字典，返回 ``(profile_lines_dict, source_key)``。"""
    pl = sess.get('profile_lines')
    if _has_valid_profile_lines(pl):
        return pl, 'algorithm_a_profile'

    cached = sess.get('extracted_profile_lines')
    if _has_valid_profile_lines(cached):
        return cached, 'step_extracted_profile_cached'

    try:
        step_path = _resolve_shaping_step(sess)
    except ValueError:
        step_path = None
    if step_path:
        try:
            from core.rfm.bending_centerline import extract_step_xoy_profile_lines
            extracted = extract_step_xoy_profile_lines(step_path)
            sess['extracted_profile_lines'] = extracted
            return extracted, 'step_extracted_profile'
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f'从源 STEP 提取 xOy 型线失败：{exc}。请改用链路一（中心线基准）。') from exc

    # 兼容历史无 profile_lines 字段但带 profile_point 的算法 A 记录
    secs = sess.get('sections_full') or []
    pts = [
        sec['profile_point'] for sec in secs
        if isinstance(sec, dict)
        and not bool(sec.get('end_straight_segment'))
        and sec.get('station_source') != 'end_straight_segment'
        and isinstance(sec.get('profile_point'), (list, tuple))
        and len(sec['profile_point']) == 3
    ]
    if len(pts) >= 2:
        ref_side = str((pl or {}).get('reference_side') or 'lower').strip().lower()
        if ref_side not in ('upper', 'lower'):
            ref_side = 'lower'
        fallback_pl = {
            ref_side: {'points': pts},
            'reference_side': ref_side,
            'shorter_side': ref_side,
            'includes_straight_segment_mm': float((pl or {}).get('includes_straight_segment_mm') or 0.0),
        }
        return fallback_pl, 'section_profile_points'

    raise ValueError(
        '当前记录缺少算法 A 型线数据且未找到原始 STEP 文件（或源件为 STL），'
        '无法使用链路二（型线基准），请切换回链路一（中心线基准）。'
    )


def _belling_latest_cache_path():
    return os.path.join(DATA_DIR, 'rfm_belling', 'latest_cavity_profiles.json')


def _record_latest_belling_cavity_profile(sess, prof):
    """把轻量扩口型腔外径母线写入独立小索引，避免压弯扫描 100MB+ 的会话文件。"""
    if not isinstance(prof, dict) or not prof.get('stations_mm') or not prof.get('diameters_mm'):
        return
    design_id = sess.get('design_id')
    tube_id = (sess.get('source') or {}).get('tube_id') if isinstance(sess.get('source'), dict) else None
    key = f'design_{design_id}' if design_id is not None else (f'tube_{tube_id}' if tube_id is not None else '')
    if not key:
        return
    exclude_ls = bool(prof.get('exclude_large_end_straight', False))
    cache_key = f'{key}|excl={int(exclude_ls)}'
    path = _belling_latest_cache_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding='utf-8') as stream:
                loaded = json.load(stream)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:  # noqa: BLE001
            data = {}
    data[cache_key] = {
        'design_id': design_id,
        'tube_id': tube_id,
        'exclude_large_end_straight': exclude_ls,
        'saved_at': time.time(),
        'cavity_profile': prof,
    }
    _write_json(path, data)


def _find_saved_belling_cavity_profile(sess):
    """查找同一工艺设计（或同源管件）最近保存/生成的扩口型腔外径母线，供压弯链路一复用。"""
    target_design_id = sess.get('design_id')
    target_tube_id = (sess.get('source') or {}).get('tube_id') if isinstance(sess.get('source'), dict) else None
    exclude_ls = bool((sess.get('config') or {}).get('exclude_large_end_straight', False))
    if not target_design_id and not target_tube_id:
        return None, None

    # 1) 优先读取轻量索引文件（< 1 ms，不扫大 JSON 会话）
    cache_path = _belling_latest_cache_path()
    if os.path.isfile(cache_path):
        try:
            with open(cache_path, encoding='utf-8') as stream:
                cache = json.load(stream)
            if isinstance(cache, dict):
                for key in (
                    f'design_{target_design_id}|excl={int(exclude_ls)}' if target_design_id is not None else '',
                    f'tube_{target_tube_id}|excl={int(exclude_ls)}' if (not target_design_id and target_tube_id is not None) else '',
                ):
                    if not key:
                        continue
                    item = cache.get(key)
                    if isinstance(item, dict) and isinstance(item.get('cavity_profile'), dict):
                        return item['cavity_profile'], 'saved_belling_cavity'
        except Exception as exc:  # noqa: BLE001
            logger.debug('读取扩口轻量缓存失败：%s', exc)

    # 2) 回退仅查 belling_database.json 已显式登记的扩口记录（最多 1 次命中读取）
    catalog_path = os.path.join(DATA_DIR, 'rfm_belling', 'belling_database.json')
    if not os.path.isfile(catalog_path):
        return None, None
    candidates = []
    try:
        with open(catalog_path, encoding='utf-8') as stream:
            catalog = json.load(stream)
        if isinstance(catalog, dict):
            for sid_k, entry in catalog.items():
                if not isinstance(entry, dict) or not entry.get('cavity_generated'):
                    continue
                match_d = target_design_id is not None and entry.get('design_id') == target_design_id
                entry_tid = (entry.get('source') or {}).get('tube_id') if isinstance(entry.get('source'), dict) else None
                match_t = (not target_design_id) and target_tube_id is not None and entry_tid == target_tube_id
                if match_d or match_t:
                    candidates.append(str(sid_k))
    except Exception as exc:  # noqa: BLE001
        logger.debug('读取扩口目录失败：%s', exc)
        return None, None

    best_mtime = -1.0
    best_sid = None
    for sid_k in candidates:
        try:
            path = _sess_file(sid_k)
            mtime = os.path.getmtime(path) if os.path.isfile(path) else -1.0
        except Exception:  # noqa: BLE001
            continue
        if mtime >= best_mtime:
            best_mtime = mtime
            best_sid = sid_k
    if best_sid is not None:
        try:
            bs = _load_sess(best_sid)
            prof = bs.get('belling_cavity_profile') if isinstance(bs, dict) else None
            if (
                isinstance(prof, dict)
                and prof.get('stations_mm')
                and prof.get('diameters_mm')
                and bool(prof.get('exclude_large_end_straight', False)) == exclude_ls
            ):
                return prof, 'saved_belling_cavity'
        except Exception:  # noqa: BLE001
            pass
    return None, None


def _build_processor_from_sess(sess, *, resolve_centerline=False):
    proc = get_processor(sess['operation'])
    proc.set_session_data(sess.get('centerline') or None, sess.get('perimeter_data', []))
    proc.set_sections(sess.get('sections_full', []))
    if hasattr(proc, 'end_straight_segments'):
        proc.end_straight_segments = sess.get('end_straight_segments')
    for key, value in _config(sess.get('config', {})).items():
        if hasattr(proc, key):
            setattr(proc, key, value)
    if sess['operation'] in ('flattening', 'bending'):
        # QA 已确认的形线关闭二次平滑，避免破坏直管段与最终确认形状。
        proc.smooth_perimeter = not bool(sess.get('qa_applied'))
    if resolve_centerline and sess['operation'] == 'bending':
        if str(getattr(proc, 'bending_reference_mode', 'centerline') or 'centerline').strip().lower() == 'profile':
            plines, pl_source = _resolve_bending_profile_for_sess(sess)
            proc.profile_lines = plines
            proc.profile_source = pl_source
            proc.centerline_source = pl_source
            proc.centerline_warning = None
        else:
            true_cl, cl_source, cl_warning = _resolve_bending_centerline_for_sess(sess)
            proc.true_centerline = true_cl
            proc.centerline_source = cl_source
            proc.centerline_warning = cl_warning
            bell_prof, bell_src = _find_saved_belling_cavity_profile(sess)
            if bell_prof is not None:
                proc.inherited_belling_profile = bell_prof
                proc.belling_inherit_source = bell_src
    return proc


def _validate_flattening_session(sess):
    """Validate offset/axis/K for flattening and flattened-then-bent sessions.

    Returns the computed defaults dict when the new canonical flow applies,
    otherwise ``None``.  Raises ValueError for HTTP 400 on invalid geometry or
    K outside the allowed band.
    """
    op = sess.get('operation')
    if op not in ('flattening', 'bending'):
        return None
    cfg = sess.get('config') or {}
    if op == 'bending' and not bool(cfg.get('flattening_executed')):
        return None
    proc = _build_processor_from_sess(sess)
    if not getattr(proc, 'canonical_align', False):
        return None
    info = proc.flattening_defaults()
    proc.resolve_flattening_ratio(info)
    return info


def _normalise_perimeter_offset(value, default=2.0):
    raw = default if value in (None, '') else value
    if isinstance(raw, bool):
        raise ValueError('perimeter_offset_mm 必须是数值')
    checked = _config({'perimeter_offset_mm': raw})
    if 'perimeter_offset_mm' not in checked:
        raise ValueError('perimeter_offset_mm 必须在 1.0–8.0 范围内')
    return float(checked['perimeter_offset_mm'])


def _is_step_file(path: str) -> bool:
    """判断文件是否为 STEP（优先看 .stp/.step 后缀，同时兼容历史无后缀 ISO-10303-21 源文件）。"""
    if not path or not os.path.isfile(path):
        return False
    low = path.lower()
    if low.endswith('.stl'):
        return False
    if low.endswith(('.stp', '.step')):
        return True
    try:
        with open(path, 'rb') as fh:
            head = fh.read(128)
        return b'ISO-10303-21' in head
    except OSError:
        return False


def _resolve_shaping_step(sess):
    """解析成型工序所需的原始 STEP 路径（短路懒查，绝不反序列化 175MB 分析 BLOB）。"""
    seen = set()
    saw_stl = False

    def _try_candidate(cand):
        nonlocal saw_stl
        c = str(cand or '').strip()
        if not c or c in seen:
            return None
        seen.add(c)
        if c.lower().endswith('.stl'):
            saw_stl = True
            return None
        if _is_step_file(c):
            return os.path.abspath(c)
        return None

    # 1) 优先直查会话内已有路径
    for direct in (sess.get('override_step_path'), sess.get('source_file_path')):
        hit = _try_candidate(direct)
        if hit:
            return hit

    # 2) 查 pp_design 表（轻量 SQLite 单行 ~5ms）
    design_id = sess.get('design_id')
    design = None
    if design_id:
        design = get_pp_design(int(design_id), PP_DESIGN_DB)
        if design:
            hit = _try_candidate(design.get('source_file_path'))
            if hit:
                return hit

    # 3) 仅当上述路径均未命中时，使用轻量单列查询 get_source_file_path (~0.8ms)
    tube_ids = []
    if design and design.get('source_tube_id'):
        tube_ids.append(design['source_tube_id'])
    src_meta = sess.get('source') or {}
    if isinstance(src_meta, dict) and src_meta.get('tube_id'):
        tube_ids.append(src_meta['tube_id'])
    for tid in tube_ids:
        try:
            sp = get_source_file_path(int(tid), PP_TUBE_DB)
        except Exception:  # noqa: BLE001
            sp = None
        hit = _try_candidate(sp)
        if hit:
            return hit

    # 4) 兜底按文件名查本地 gnt管件 目录
    src_name = str(sess.get('source_file_name') or '').strip()
    if src_name:
        try:
            from core.entity import settings as entity_settings
            src_root = str(entity_settings.SRC_PARTS_DIR)
        except Exception:  # noqa: BLE001
            src_root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'gnt管件')
        base = os.path.basename(src_name)
        stem = os.path.splitext(base)[0]
        for folder in (os.path.join(src_root, 'uploads'), src_root):
            for ext in ('.stp', '.step'):
                hit = _try_candidate(
                    os.path.join(folder, base if base.lower().endswith(('.stp', '.step')) else stem + ext)
                )
                if hit:
                    return hit

    if saw_stl or src_name.lower().endswith('.stl'):
        raise ValueError('当前管件源格式为 STL（不支持外壁实体与芯轴成型），请在本页上传原始 .stp / .step 文件后再进行成型。')
    raise ValueError('当前工艺设计未关联原始 STEP 文件，请在本页上传原始 .stp / .step 文件后再进行成型。')


def _inspect_shaping_source(sess):
    try:
        path = _resolve_shaping_step(sess)
        return path, os.path.basename(path), None
    except ValueError as exc:
        return None, str(sess.get('source_file_name') or ''), str(exc)


def _coerce_qa_profile_arrays(profile):
    if not isinstance(profile, dict):
        return None
    raw_s = profile.get('s_mm')
    raw_p = profile.get('outer_circumference_mm')
    if not isinstance(raw_s, (list, tuple)) or not isinstance(raw_p, (list, tuple)):
        return None
    try:
        s = np.asarray(raw_s, dtype=float).ravel()
        p = np.asarray(raw_p, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    if s.size < 2 or p.size != s.size:
        return None
    if not np.all(np.isfinite(s)) or not np.all(np.isfinite(p)) or np.any(p <= 0):
        return None
    order = np.argsort(s)
    s, p = s[order], p[order]
    if np.any(np.diff(s) <= 0):
        return None
    return s, p


def _qa_effective_profile(qa):
    """Return ``(s, p, source, profile)`` for a QA_PASS bundle, else Nones."""
    if not isinstance(qa, dict) or str(qa.get('status') or '') != 'QA_PASS':
        return None
    choice = str(qa.get('profile_choice') or '').strip().lower()
    source = 'manual' if choice == 'manual' else 'auto'
    profile = None
    try:
        from core.pp.profile_qa.pipeline import resolve_chosen_profile
        _chosen, resolved, _label = resolve_chosen_profile(qa)
        profile = resolved
    except Exception:  # noqa: BLE001 - 历史 QA 记录仅存 final/working
        profile = qa.get('final_profile') or qa.get('working_profile')
    if profile is None:
        profile = qa.get('final_profile') or qa.get('working_profile')
    arrays = _coerce_qa_profile_arrays(profile)
    if arrays is None:
        return None
    return arrays[0], arrays[1], source, profile


_SAVED_DATA_REQUIRED_MSG = '该管件尚未在模型测量页完成确认并保存第二套工程数据，请先确认保存'


def _saved_process_rows(results):
    """提取第二套数据（saved_process_data）的 1D 权威形线/壁厚表。"""
    saved = (results or {}).get('saved_process_data') if isinstance(results, dict) else None
    if not isinstance(saved, dict):
        return None, None
    rows = saved.get('centerline_perimeter_data') or saved.get('wall_thickness_data') or []
    if not isinstance(rows, list) or len(rows) < 2:
        return None, None
    return [dict(r) for r in rows if isinstance(r, dict)], saved


def _qa_source_info(results):
    saved_rows, saved = _saved_process_rows(results)
    if saved_rows:
        source = 'manual' if str(saved.get('profile_choice') or '').strip().lower() == 'manual' else 'auto'
        return None, {
            'applied': True,
            'source': source,
            'from_saved_process_data': True,
            'warning': '',
        }
    qa = (results or {}).get('qa')
    if not isinstance(qa, dict) or str(qa.get('status') or '') != 'QA_PASS':
        warning = _SAVED_DATA_REQUIRED_MSG
        return None, {'applied': False, 'source': 'raw_fallback', 'from_saved_process_data': False, 'warning': warning}
    resolved = _qa_effective_profile(qa)
    if resolved is None:
        warning = _SAVED_DATA_REQUIRED_MSG
        return None, {'applied': False, 'source': 'raw_fallback', 'from_saved_process_data': False, 'warning': warning}
    s, p, source, profile = resolved
    return (s, p), {'applied': True, 'source': source, 'from_saved_process_data': False, 'warning': ''}


def _rows_synchronized_with_profile(rows, s_profile, p_profile):
    if len(rows) != len(s_profile):
        return False
    try:
        s_rows = np.asarray([float(r['中心线长度(mm)']) for r in rows], dtype=float)
        p_rows = np.asarray([float(r['外径周长(mm)']) for r in rows], dtype=float)
    except (KeyError, TypeError, ValueError):
        return False
    if not np.all(np.isfinite(s_rows)) or not np.all(np.isfinite(p_rows)):
        return False
    return (
        np.allclose(s_rows, s_profile, rtol=1e-5, atol=1e-3)
        and np.allclose(p_rows, p_profile, rtol=1e-5, atol=1e-3)
    )


def _rows_from_qa_profile(s_profile, p_profile, base_rows):
    """Build process rows from the authoritative QA profile, preserving metadata."""
    base = [dict(r) for r in (base_rows or []) if isinstance(r, dict)]
    exact = {}
    base_s = []
    for row in base:
        try:
            s_val = float(row.get('中心线长度(mm)'))
        except (TypeError, ValueError):
            continue
        if not np.isfinite(s_val):
            continue
        base_s.append((s_val, row))
        exact.setdefault(round(s_val, 4), row)
    base_s.sort(key=lambda item: item[0])
    s_base = np.asarray([item[0] for item in base_s], dtype=float)

    def interpolate(field):
        values = []
        for _sv, row in base_s:
            try:
                value = float(row.get(field))
            except (TypeError, ValueError):
                return None
            if not np.isfinite(value):
                return None
            values.append(value)
        if len(values) < 2:
            return None
        return np.interp(s_profile, s_base, np.asarray(values, dtype=float))

    wall_interp = interpolate('壁厚(mm)')
    x_interp = interpolate('x_length')
    y_interp = interpolate('y_length')
    rows = []
    for index, (s_val, p_val) in enumerate(zip(s_profile, p_profile)):
        row = dict(exact.get(round(float(s_val), 4), {}))
        row['中心线长度(mm)'] = float(s_val)
        row['外径周长(mm)'] = float(p_val)
        if wall_interp is not None:
            row['壁厚(mm)'] = float(wall_interp[index])
        if x_interp is not None:
            row['x_length'] = float(x_interp[index])
        if y_interp is not None:
            row['y_length'] = float(y_interp[index])
        rows.append(row)
    return rows


def _apply_design_wall_modifications(rows, design):
    """Overlay process-optimization confirmed per-station wall thickness."""
    mod_rows = ((design or {}).get('params') or {}).get('壁厚数据') or []
    if not rows or not isinstance(mod_rows, list) or not mod_rows:
        return rows, False
    mod_map = {}
    for item in mod_rows:
        if not isinstance(item, dict):
            continue
        raw_t = item.get('修改后壁厚(mm)')
        if raw_t is None or raw_t == '':
            continue
        try:
            s_val = round(float(item.get('中心线长度(mm)', 0) or 0), 2)
            t_val = float(raw_t)
        except (TypeError, ValueError):
            continue
        if np.isfinite(t_val) and t_val > 0:
            mod_map[s_val] = round(t_val, 3)
    if not mod_map:
        return rows, False
    for row in rows:
        try:
            s_val = round(float(row.get('中心线长度(mm)', 0) or 0), 2)
        except (TypeError, ValueError):
            continue
        if s_val in mod_map:
            if '原始壁厚(mm)' not in row and row.get('壁厚(mm)') is not None:
                row['原始壁厚(mm)'] = row.get('壁厚(mm)')
            row['壁厚(mm)'] = mod_map[s_val]
    return rows, True


def _apply_qa_segment_wall_thickness(rows, qa):
    """Fallback wall thickness from QA confirmed T/TL/TLM segments.

    Stations use the QA s coordinate (large end -> small end).  Equal-thickness
    plateaus take Ti; transition segments TLMi interpolate linearly from Ti to
    T(i+1).
    """
    if not rows or not isinstance(qa, dict):
        return rows
    parsed = (qa.get('wall_thickness') or {}).get('parsed') or {}
    if not isinstance(parsed, dict) or not parsed:
        return rows

    def positive(key):
        raw = parsed.get(key)
        if raw in (None, ''):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if np.isfinite(value) and value > 0 else None

    points = []

    def add_point(x_val, y_val):
        if points and abs(points[-1][0] - x_val) <= 1e-9:
            points[-1] = (float(x_val), float(y_val))
        else:
            points.append((float(x_val), float(y_val)))

    cursor = 0.0
    last_t = None
    for i in range(1, 5):
        t_i = positive(f'T{i}')
        tl_i = positive(f'TL{i}')
        if t_i is not None and tl_i is not None:
            add_point(cursor, t_i)
            cursor += tl_i
            add_point(cursor, t_i)
            last_t = t_i
        if i < 4:
            tlm_i = positive(f'TLM{i}')
            if tlm_i is not None:
                t_next = positive(f'T{i + 1}')
                t_start = last_t if last_t is not None else t_next
                t_end = t_next if t_next is not None else t_start
                if t_start is not None and t_end is not None:
                    add_point(cursor, t_start)
                    cursor += tlm_i
                    add_point(cursor, t_end)
                    last_t = t_end
    if len(points) < 2:
        return rows
    xs = np.asarray([item[0] for item in points], dtype=float)
    ys = np.asarray([item[1] for item in points], dtype=float)
    out = []
    for row in rows:
        item = dict(row)
        try:
            s_val = float(item.get('中心线长度(mm)'))
        except (TypeError, ValueError):
            out.append(item)
            continue
        if np.isfinite(s_val):
            item['壁厚(mm)'] = float(np.interp(s_val, xs, ys))
        out.append(item)
    return out


def _attach_recommended_flattening_lengths(info, params=None):
    """Attach rounding-safe recommended total/flattening lengths for two-stage blackbox."""
    if not isinstance(info, dict):
        return info
    eff = float(info.get('effective_length_mm') or 0.0)
    rec_total = math.floor(eff * 100.0 + 1e-9) / 100.0 if eff > 0 else 0.0
    raw_l1 = float((params or {}).get('L1') or 0.0)
    base_fl = raw_l1 if raw_l1 > 0 else 200.0
    flare_rec = float(info.get('recommended_flare_flattening_mm') or 0.0)
    rec_fl = math.floor(min(max(base_fl, flare_rec), rec_total) * 100.0 + 1e-9) / 100.0 if rec_total > 0 else 0.0
    info['recommended_total_length_mm'] = rec_total
    info['recommended_flattening_length_mm'] = rec_fl
    info['recommended_transition_length_mm'] = 0.0
    return info


def _resolve_design_perimeter_rows(design, results, *, return_info=False, require_saved=False):
    """装配扩口/压扁/压弯逐站 1D 数据：工艺设计壁厚修改 > 第二套保存数据 > QA 确认形线。

    ``require_saved=True`` 时严格拦截未确认保存第二套工程数据的记录，绝不降级读原始实测数据。
    """
    design_rows = (design or {}).get('centerline_perimeter_data') or []
    saved_rows, _saved = _saved_process_rows(results)
    qa_arrays, qa_info = _qa_source_info(results)

    if saved_rows:
        rows = saved_rows
        rows, _mod_applied = _apply_design_wall_modifications(rows, design)
    elif qa_info.get('applied') and qa_arrays is not None:
        results_rows = (
            (results or {}).get('centerline_perimeter_data')
            or (results or {}).get('wall_thickness_data')
            or []
        )
        base_rows = design_rows or results_rows
        s_profile, p_profile = qa_arrays
        if design_rows and _rows_synchronized_with_profile(design_rows, s_profile, p_profile):
            rows = [dict(r) for r in design_rows if isinstance(r, dict)]
        elif results_rows and _rows_synchronized_with_profile(results_rows, s_profile, p_profile):
            rows = [dict(r) for r in results_rows if isinstance(r, dict)]
        else:
            rows = _rows_from_qa_profile(s_profile, p_profile, base_rows)
        rows, mod_applied = _apply_design_wall_modifications(rows, design)
        if not mod_applied:
            rows = _apply_qa_segment_wall_thickness(rows, (results or {}).get('qa'))
    else:
        if require_saved:
            raise ValueError(_SAVED_DATA_REQUIRED_MSG)
        results_rows = (
            (results or {}).get('centerline_perimeter_data')
            or (results or {}).get('wall_thickness_data')
            or []
        )
        rows = [dict(r) for r in (design_rows or results_rows) if isinstance(r, dict)]
        rows, _mod_applied = _apply_design_wall_modifications(rows, design)

    if return_info:
        return rows, qa_info
    return rows


def _rows_have_valid_wall(rows):
    if not rows:
        return False
    for row in rows:
        try:
            w = float(row.get('壁厚(mm)'))
        except (TypeError, ValueError):
            return False
        if not np.isfinite(w) or w <= 0:
            return False
    return True


def _resolve_belling_working_wall_thickness(
    rows,
    design=None,
    *,
    sections=None,
    end_straight_segments=None,
    exclude_large_end_straight=False,
):
    """解析扩口工作段默认统一壁厚（情况1默认值）。

    优先级：
    1) 图 1 数据流装配后（已含 ② 研磨余量与 ③ 工艺优化「修改后壁厚」覆盖）的大径端/L1 扩口工作段壁厚中位数；
    2) pp_design.params['T1']；
    3) pp_design.params['T3']；
    4) 兜底 2.0。
    """
    params = (design or {}).get('params') or {}
    if _rows_have_valid_wall(rows):
        try:
            raw_rows, _raw_s, _raw_p = perimeter_series(rows)
            ls_mm = 0.0
            if exclude_large_end_straight:
                ls_mm, _ls_src = detect_large_end_straight(
                    raw_rows,
                    sections=sections,
                    end_straight_segments=end_straight_segments,
                )
            eff_rows = _trim_large_end_rows(raw_rows, ls_mm) if ls_mm > 1e-9 else raw_rows
            eff_rows, s, p = perimeter_series(eff_rows)
            walls = np.asarray([float(r['壁厚(mm)']) for r in eff_rows], dtype=float)
            total_len = float(s[-1])
            small_end = identify_small_end_side(s, p)

            raw_l1 = 0.0
            try:
                raw_l1 = float(params.get('L1') or 0.0)
            except (TypeError, ValueError):
                raw_l1 = 0.0
            if np.isfinite(raw_l1) and raw_l1 > 0:
                eff_l1 = max(0.0, raw_l1 - ls_mm)
                work_len = eff_l1 if eff_l1 > 1e-6 else min(raw_l1, total_len)
            else:
                work_len = 0.2 * total_len

            if small_end == 'end':
                # s=0 为大径端
                mask = s <= work_len + 1e-6
                fallback_val = float(walls[0])
            else:
                # s[-1] 为大径端
                mask = s >= (total_len - work_len) - 1e-6
                fallback_val = float(walls[-1])

            picked = walls[mask]
            val = float(np.median(picked)) if picked.size > 0 else fallback_val
            if np.isfinite(val) and val > 0:
                return round(val, 3)
        except Exception as exc:  # noqa: BLE001 - 回退至 T1 / T3
            logger.debug('解析扩口工作段默认壁厚失败，回退 T1/T3：%s', exc)

    for key in ('T1', 'T3'):
        raw = params.get(key)
        if raw in (None, ''):
            continue
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        if np.isfinite(v) and v > 0:
            return round(v, 3)
    return 2.0


def _init(results, operation, design=None, source=None):
    if operation not in PROCESSOR_MAP:
        raise ValueError('未知操作')
    design = design or {}
    source_part = ''
    try:
        source_part = _design_part(design) if design else ''
    except ValueError:
        source_part = ''
    sections = _sections_for_rfm(results)
    require_saved = operation in ('belling', 'flattening', 'bending')
    rows, qa_source_info = (
        ([], {'applied': False, 'source': 'shaping_step', 'from_saved_process_data': False, 'warning': ''})
        if operation == 'shaping'
        else _resolve_design_perimeter_rows(design, results, return_info=True, require_saved=require_saved)
    )
    qa_applied = bool(qa_source_info.get('applied'))
    qa_warning = str(qa_source_info.get('warning') or '')
    if operation != 'shaping':
        if len(rows) < 2:
            raise ValueError('缺少工艺周长数据')
        if operation == 'bending' and not sections:
            raise ValueError('缺少原始截面坐标，请重新读取并保存管件')
    centerline = [s['position'] for s in sections] if sections else results.get('center_line', {}).get('points', [])
    config = {}
    params = design.get('params') or {}
    length = rfm_process_length(results, rows, design) if rows else 0.0
    if length <= 0:
        length = float(rows[-1]['中心线长度(mm)']) if rows else 0.0
    if operation == 'shaping':
        config['parting_mode'] = 'ab'
        config['parting_topology'] = 'three'
        config['parting_angle'] = 45.0
    default_working_wall = None
    if operation == 'belling':
        default_working_wall = _resolve_belling_working_wall_thickness(
            rows,
            design,
            sections=sections,
            end_straight_segments=results.get('end_straight_segments'),
            exclude_large_end_straight=False,
        )
        config['belling_length'] = min(float(params.get('L1') or 200), length)
        config['wall_thickness'] = default_working_wall
        config['wall_thickness_source'] = 'data' if _rows_have_valid_wall(rows) else 'constant'
        config['match_cavity_length'] = True
        config['exclude_large_end_straight'] = False
    flattening_defaults = None
    if operation in ('flattening', 'bending'):
        config['exclude_large_end_straight'] = False
        flattening_defaults = _attach_recommended_flattening_lengths(
            flattening_defaults_for_rows(
                sections,
                rows,
                2.0,
                smooth_perimeter=not qa_applied,
                exclude_large_end_straight=False,
                end_straight_segments=results.get('end_straight_segments'),
            ),
            params,
        )
        eff_length = float(flattening_defaults.get('recommended_total_length_mm') or flattening_defaults.get('effective_length_mm') or length)
        config['flattening_length'] = float(flattening_defaults.get('recommended_flattening_length_mm') or min(float(params.get('L1') or 200), eff_length))
        config['transition_length'] = 0.0
        config['total_length'] = eff_length
        config['flattening_allowance'] = 0.0
        config['perimeter_offset_mm'] = 2.0
        config['flattening_ratio'] = (
            float(flattening_defaults['default_k'])
            if flattening_defaults.get('valid') and flattening_defaults.get('default_k') is not None
            else 1.0
        )
        config['press_axis'] = flattening_defaults.get('press_axis') or 'y'
        config['canonical_align'] = True
    if operation == 'bending':
        config['bend_percent'] = 100
        config['trim_non_monotonic_bend'] = False
        config['bending_reference_mode'] = 'centerline'
        config['bending_profile_side'] = 'auto'
        config['smooth_large_end_isocline'] = True
    src_file_path = design.get('source_file_path') or ((source or {}).get('source_file_path') if isinstance(source, dict) else '') or ''
    src_file_name = design.get('source_file_name') or ((source or {}).get('source_file_name') if isinstance(source, dict) else '') or design.get('display_name') or ''
    canon_meta = results.get('canonical_preprocessing') or (results.get('analysis_quality') or {}).get('canonical_preprocessing') or {}
    alg_name = str(results.get('algorithm') or '').upper()
    sid = 'rfm_'+uuid.uuid4().hex
    is_shaping = (operation == 'shaping')
    if is_shaping:
        slim_sections = []
    elif operation == 'belling':
        slim_sections = compact_sections_for_summary(sections, keep_max_outer_2d=0)
    else:
        slim_sections = compact_sections_for_summary(sections, keep_max_outer_2d=8)
    quality_copy = {}
    if not is_shaping:
        quality_copy = copy.deepcopy(results.get('analysis_quality') or {})
        from core.pp.tube.measurement_alarms import sync_wall_jump_alarms_with_manual_confirmation
        sync_wall_jump_alarms_with_manual_confirmation({
            'analysis_quality': quality_copy,
            'qa': results.get('qa'),
            'manual_segments': results.get('manual_segments'),
        })
    # 所有 RFM 会话均不存储 160MB 冗余点云，成型甚至不需要 sections_full / centerline / perimeter_data
    sess = {'operation': operation, 'config': config, 'source': source,
            'design_id': design.get('id'), 'design_params': params,
            'algorithm': alg_name,
            'canonical_preprocessing': {} if is_shaping else canon_meta,
            'pp_method': design.get('pp_method', ''), 'vehicle_spec': design.get('vehicle_spec', ''),
            'tube_number': design.get('tube_number', ''), 'centerline': [] if is_shaping else centerline,
            'source_file_path': src_file_path,
            'source_file_name': src_file_name,
            'sections_full': slim_sections,
            'perimeter_data': [] if is_shaping else rows,
            'qa_source_info': qa_source_info, 'qa_applied': qa_applied, 'qa_warning': qa_warning,
            'flattening_defaults': flattening_defaults,
            'end_straight_segments': None if is_shaping else results.get('end_straight_segments'),
            'profile_lines': None if is_shaping else results.get('profile_lines'),
            'analysis_quality': quality_copy,
            'source_part': source_part,
            'generated': False, 'cavity_generated': False, 'mandrel_generated': False,
            'part_label': _part_label({'source_file_name': src_file_name,
                                        'design_id': design.get('id')})}
    _save_sess(sid, sess)
    if operation == 'shaping':
        default_entity_route = 'outer_envelope'
    elif operation in ('belling', 'flattening', 'bending'):
        default_entity_route = 'native'
    else:
        default_entity_route = 'pipe'
    shaping_step_path, shaping_step_name, shaping_step_error = (
        _inspect_shaping_source(sess) if operation == 'shaping' else (None, '', None)
    )
    return jsonify(success=True, session_id=sid, operation=operation, design_params=params,
                   part_label=sess['part_label'], source_part=source_part,
                   default_entity_route=default_entity_route,
                   reference_part=False,
                   source_step_available=bool(shaping_step_path),
                   source_step_name=shaping_step_name,
                   source_step_error=shaping_step_error,
                   pp_method=sess['pp_method'], vehicle_spec=sess['vehicle_spec'], tube_number=sess['tube_number'],
                   centerline_length=length, num_sections=len(sections), wall_thickness_data_rows=len(rows),
                   config=config, analysis_quality=sess['analysis_quality'],
                   qa_applied=qa_applied, qa_warning=qa_warning, qa_source_info=qa_source_info,
                   flattening_defaults=flattening_defaults,
                   default_working_wall_thickness=default_working_wall)


@rfm_bp.route('/init-from-design', methods=['POST'])
def init_from_design():
    data = _body()
    operation = data.get('operation', 'belling')
    design = get_pp_design(int(data.get('design_id') or 0), PP_DESIGN_DB)
    if not design:
        raise ValueError('工艺设计不存在')
    tube_id = int(design.get('source_tube_id') or 0)
    if operation == 'shaping':
        # 成型仅需原始 STEP 路径，彻底跳过 175MB tube_analysis BLOB 反序列化
        tube_src = get_source_file_path(tube_id, PP_TUBE_DB) if tube_id else None
        if not tube_src and not (design.get('source_file_path') or '').strip():
            raise ValueError('工艺设计缺少关联管件，请重新保存工艺设计')
        return _init(
            {},
            operation,
            design,
            {
                'tube_id': tube_id or None,
                'source_file_path': tube_src or design.get('source_file_path') or '',
                'source_file_name': design.get('source_file_name') or '',
            },
        )
    tube = _load_tube_summary(tube_id, PP_TUBE_DB)
    if not tube:
        raise ValueError('工艺设计缺少关联管件，请重新保存工艺设计')
    return _init(
        tube.get('results') or {},
        operation,
        design,
        {
            'tube_id': tube['id'],
            'source_file_path': tube.get('source_file_path') or '',
            'source_file_name': tube.get('file_name') or '',
        },
    )


@rfm_bp.route('/init-from-pp', methods=['POST'])
def init_from_pp():
    from api.pp import _pp_sessions, _session_lock
    data = _body()
    with _session_lock:
        sess = _pp_sessions.get(data.get('pp_session_id'))
    if not sess or not sess.get('results'):
        raise ValueError('PP 会话不存在或分析未完成')
    return _init(sess['results'], data.get('operation', 'belling'), source={'pp_session_id': data.get('pp_session_id')})


@rfm_bp.route('/db-tubes/load', methods=['POST'])
def load_db_tube():
    data = _body()
    record = get_full_analysis(int(data.get('tube_id') or 0), PP_TUBE_DB)
    if not record:
        raise ValueError('管件记录不存在')
    return _init(
        record.get('results') or {},
        data.get('operation', 'flattening'),
        source={
            'tube_id': data.get('tube_id'),
            'source_file_path': record.get('source_file_path') or '',
            'source_file_name': record.get('file_name') or '',
        },
    )


@rfm_bp.route('/db-tubes')
def list_db_tubes():
    tubes = []
    for row in list_database_tubes(PP_TUBE_DB).to_dict(orient='records'):
        # 仅列出已完成壁厚与形线确认保存的记录（origin='pp'）；排除 batch 待确认与 entity 历史记录
        if str(row.get('来源') or 'pp').strip() != 'pp':
            continue
        length = float(row.get('中心线长度(mm)') or 0)
        tubes.append({'id': int(row['ID']),
                      'display_name': str(row.get('显示名称', row.get('文件名', ''))),
                      'file_name': str(row.get('文件名', '')),
                      'centerline_length': length if np.isfinite(length) else 0})
    return jsonify(success=True, tubes=tubes)


def _clear_outputs(sess):
    for key in list(sess):
        if key.endswith('_b64') or key == 'mold_info':
            sess.pop(key)
    for key in ('step_path', 'stl_path', 'mandrel_step_path', 'mandrel_stl_path',
                'shaping_preview_path', 'shaping_mandrel_preview_path'):
        sess.pop(key, None)
    for key in ('generated', 'cavity_generated', 'mandrel_generated'):
        sess[key] = False


@rfm_bp.route('/process', methods=['POST'])
def process():
    data = _body()
    sid = data.get('session_id')
    sess = _require(sid)
    config = _config(data.get('config', {}))
    sess['config'] = {**sess.get('config', {}), **config}
    info = _validate_flattening_session(sess)
    if info is not None:
        sess['flattening_defaults'] = info
    _clear_outputs(sess)
    _save_sess(sid, sess)
    return jsonify(
        success=True, message='配置已保存，原生成结果已失效',
        qa_applied=bool(sess.get('qa_applied')),
        qa_warning=str(sess.get('qa_warning') or ''),
        qa_source_info=sess.get('qa_source_info') or {},
        flattening_defaults=sess.get('flattening_defaults'),
    )


@rfm_bp.route('/flattening-defaults', methods=['POST'])
def flattening_defaults():
    """压扁/先压扁的压弯：实时预计算长轴锁定、等效圆报警、扩口区提示与保周长默认 K。"""
    data = _body()
    sid = data.get('session_id')
    design_id = data.get('design_id')
    fl_raw = data.get('flattening_length')
    fl_arg = None
    if fl_raw not in (None, ''):
        if isinstance(fl_raw, bool):
            raise ValueError('flattening_length 必须是数值')
        try:
            fl_val = float(fl_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError('flattening_length 必须是数值') from exc
        if not np.isfinite(fl_val) or fl_val <= 0:
            raise ValueError('flattening_length 必须是有限正数')
        fl_arg = fl_val
    qa_applied = True
    qa_warning = ''
    qa_source_info = {}
    if sid:
        sess = _require(str(sid))
        cfg = sess.get('config') or {}
        default_offset = float(cfg.get('perimeter_offset_mm', 2.0))
        offset = _normalise_perimeter_offset(data.get('perimeter_offset_mm'), default_offset)
        exclude_straight = data.get('exclude_large_end_straight')
        if exclude_straight is None:
            exclude_straight = bool(cfg.get('exclude_large_end_straight', False))
        else:
            if not isinstance(exclude_straight, bool):
                raise ValueError('exclude_large_end_straight 必须是布尔值')
        proc = _build_processor_from_sess(sess)
        proc.exclude_large_end_straight = exclude_straight
        info = _attach_recommended_flattening_lengths(
            proc.flattening_defaults(offset, flattening_length=fl_arg),
            sess.get('design_params') or {},
        )
        qa_source_info = sess.get('qa_source_info') or {}
        qa_applied = bool(sess.get('qa_applied', qa_source_info.get('applied')))
        qa_warning = str(sess.get('qa_warning') or qa_source_info.get('warning') or '')
    elif design_id not in (None, ''):
        design = get_pp_design(int(design_id or 0), PP_DESIGN_DB)
        if not design:
            raise ValueError('工艺设计不存在')
        tube = _load_tube_summary(int(design.get('source_tube_id') or 0), PP_TUBE_DB)
        if not tube:
            raise ValueError('工艺设计缺少关联管件，请重新保存工艺设计')
        results = tube.get('results') or {}
        rows, qa_source_info = _resolve_design_perimeter_rows(design, results, return_info=True, require_saved=True)
        if len(rows) < 2:
            raise ValueError('缺少工艺周长数据')
        qa_applied = bool(qa_source_info.get('applied'))
        qa_warning = str(qa_source_info.get('warning') or '')
        offset = _normalise_perimeter_offset(data.get('perimeter_offset_mm'), 2.0)
        exclude_straight = data.get('exclude_large_end_straight')
        if exclude_straight is None:
            exclude_straight = False
        elif not isinstance(exclude_straight, bool):
            raise ValueError('exclude_large_end_straight 必须是布尔值')
        sections = _sections_for_rfm(results)
        info = _attach_recommended_flattening_lengths(
            flattening_defaults_for_rows(
                sections,
                rows,
                offset,
                smooth_perimeter=not qa_applied,
                exclude_large_end_straight=exclude_straight,
                end_straight_segments=results.get('end_straight_segments'),
                flattening_length=fl_arg,
            ),
            design.get('params') or {},
        )
    else:
        raise ValueError('必须提供 design_id 或 session_id')
    return jsonify(
        success=True,
        **info,
        qa_applied=qa_applied,
        qa_warning=qa_warning,
        qa_source_info=qa_source_info,
    )


def _v1_121_shape(sess, log):
    """用该件的 v1 测量缓存导出成型外径形腔，再跑 121 保形。"""
    from core.entity import checks, giant_adapter, rfm_bridge

    part, _source, _design = _caliber_source(sess)
    cache = _measured_cache(part, 'v1')
    if not os.path.isfile(cache):
        raise ValueError('该件还没有 v1 测量缓存，请先准备 v1 口径（后台测量约 5–30 分钟）')
    root = os.path.join(str(DATA_DIR), 'rfm_v1', uuid.uuid4().hex[:10])
    os.makedirs(root, exist_ok=True)
    records = giant_adapter.export_models(
        part=part, analysis=cache, out_dir=root,
        models=['成型_外径形腔'], log=log, naming='key',
    )
    record = records.get('成型_外径形腔') or {}
    if record.get('status') != 'ok' or not record.get('step'):
        raise ValueError('v1 模型导出失败：' + str(record.get('reason') or '未知原因'))
    out_step = os.path.join(root, 'shaping_cavity_v1_121.step')
    built = rfm_bridge._build_selfref(
        record['step'], out_step, '成型_外径形腔', 'shaping', log,
    )
    shape = checks.read_step(built.get('step') or out_step)
    info = dict(built.get('info') or {})
    info.update({
        'route': '121', 'requested_route': '121', 'applied': True,
        'caliber': 'v1', 'source_part': part,
        'measured_path': cache,
    })
    return shape, info


def _c1_caliber_shape(sess, log):
    """用该件的 c1 测量缓存，按与流水线完全相同的 c1 路线实体化。

    参考件的 c1 在流水线里也是「c1 口径导出的形腔 STEP → 121 保形」，
    这里同样先导出参考 STEP，再交给 routes.c1 判断参考路线，保证结果一致。
    """
    from core.entity import checks, contracts, giant_adapter, settings as entity_settings
    from core.entity.routes import c1 as c1_route

    part, _source, _design = _caliber_source(sess)
    cache = _measured_cache(part, 'c1')
    if not os.path.isfile(cache):
        raise ValueError('该件还没有 c1 测量缓存，请先准备 c1 口径（后台测量约 5–60 分钟）')
    key = '成型_外径形腔'
    work_dir = os.path.join(str(DATA_DIR), 'rfm_caliber', uuid.uuid4().hex[:10])
    os.makedirs(work_dir, exist_ok=True)
    step = ''
    if contracts.uses_reference_route(part, key):
        models_dir = os.path.join(work_dir, 'models')
        exported = giant_adapter.export_models(
            part=part, analysis=cache, out_dir=models_dir,
            models=[key], log=log, naming='key',
        ) or {}
        record = exported.get(key) or {}
        if record.get('status') != 'ok' or not record.get('step'):
            raise ValueError('c1 口径形腔导出失败：' + str(record.get('reason') or '未知原因'))
        step = record['step']
        log('c1 参考形腔：' + os.path.basename(step))
    spec = contracts.ModelSpec(
        part=part, key=key, step=step, end_treatment='c1',
        out_dir=work_dir, measured_path=cache,
    )
    ctx = contracts.PipelineContext(
        src_dir=work_dir, out_root=work_dir, parts=[part], routes=('c1',),
        models=(key,),
        options={'half_samples': entity_settings.HALF_SAMPLES,
                 'smooth_passes': entity_settings.SMOOTH_PASSES},
        log=log,
    )
    result = c1_route.run(spec, ctx)
    if result.status != 'ok' or not result.step:
        raise ValueError('c1 路线未产出 4 面实体：' + str(result.error or result.status))
    shape = checks.read_step(result.step)
    info = {
        'route': 'c1', 'requested_route': 'c1', 'applied': True,
        'caliber': 'c1', 'source_part': part,
        'measured_path': cache,
        'faces': result.faces, 'edges': result.edges, 'solids': result.solids,
        'free_edges': result.free_edges, 'parting_edges': result.parting_edges,
        'valid': result.valid,
        'volume_after': result.volume_mm3,
        'direction': result.direction, 'direction_label': result.direction_label,
        'sections_used': result.sections_used, 'sections_total': result.sections_total,
        'problems': list(result.problems or []),
    }
    return shape, info


_SHAPING_UPLOAD_DIR = os.path.join(DATA_DIR, 'rfm_shaping_uploads')
os.makedirs(_SHAPING_UPLOAD_DIR, exist_ok=True)


def _lookup_shaping_upload(upload_id):
    if not isinstance(upload_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', upload_id):
        raise ValueError('无效的上传标识')
    meta_path = os.path.join(_SHAPING_UPLOAD_DIR, upload_id + '.json')
    if not os.path.isfile(meta_path):
        raise ValueError('上传的 STEP 文件已过期或不存在，请重新上传')
    with open(meta_path, encoding='utf-8') as stream:
        meta = json.load(stream)
    step_path = str(meta.get('path') or '')
    if not step_path or not os.path.isfile(step_path):
        raise ValueError('上传的 STEP 文件已丢失，请重新上传')
    return step_path, str(meta.get('name') or os.path.basename(step_path))


@rfm_bp.route('/shaping/upload-step', methods=['POST'])
def shaping_upload_step():
    """在「成型」页直接上传 .stp / .step 原始管件文件（支持覆盖已加载设计或免加载直接成型）。"""
    from core.rfm.outer_envelope import EnvelopeError, read_step_buffer

    uploaded = request.files.get('file')
    if uploaded is None or not uploaded.filename:
        raise ValueError('请选择要上传的 .stp 或 .step 文件')
    orig_name = os.path.basename(uploaded.filename.strip())
    if not orig_name.lower().endswith(('.stp', '.step')):
        raise ValueError('仅支持上传 .stp 或 .step 格式的三维管件文件')
    raw = uploaded.read()
    if not raw:
        raise ValueError('上传的 STEP 文件内容为空')
    try:
        read_step_buffer(raw)
    except EnvelopeError as exc:
        raise ValueError(str(exc)) from exc

    upload_id = uuid.uuid4().hex[:16]
    safe_name = re.sub(r'[^A-Za-z0-9._\-\u4e00-\u9fff]', '_', orig_name) or 'part.step'
    step_path = os.path.join(_SHAPING_UPLOAD_DIR, f'{upload_id}_{safe_name}')
    with open(step_path, 'wb') as stream:
        stream.write(raw)
    _write_json(
        os.path.join(_SHAPING_UPLOAD_DIR, upload_id + '.json'),
        {'upload_id': upload_id, 'path': step_path, 'name': orig_name},
    )

    sid = str(request.form.get('session_id') or '').strip()
    if sid:
        sess = _require(sid)
        sess['override_step_path'] = step_path
        sess['shaping_upload_id'] = upload_id
        sess['source_file_name'] = orig_name
        sess['part_label'] = os.path.splitext(orig_name)[0]
        _clear_outputs(sess)
        _save_sess(sid, sess)
    else:
        sid = 'rfm_' + uuid.uuid4().hex
        config = {'parting_mode': 'ab', 'parting_topology': 'three', 'parting_angle': 45.0}
        sess = {
            'operation': 'shaping',
            'config': config,
            'source': {'upload_id': upload_id},
            'design_id': None,
            'design_params': {},
            'pp_method': '',
            'vehicle_spec': '',
            'tube_number': '',
            'centerline': [],
            'source_file_path': '',
            'override_step_path': step_path,
            'shaping_upload_id': upload_id,
            'source_file_name': orig_name,
            'sections_full': [],
            'perimeter_data': [],
            'analysis_quality': {},
            'source_part': os.path.splitext(orig_name)[0],
            'generated': False,
            'cavity_generated': False,
            'mandrel_generated': False,
            'part_label': os.path.splitext(orig_name)[0],
        }
        _save_sess(sid, sess)

    from core.rfm import shaping_pregen
    cache_status = shaping_pregen.get_status_for_step(step_path)
    return jsonify(
        success=True,
        upload_id=upload_id,
        session_id=sid,
        source_step_available=True,
        source_step_name=orig_name,
        config=sess.get('config') or {'parting_mode': 'ab', 'parting_topology': 'three', 'parting_angle': 45.0},
        cache_status=cache_status,
    )


@rfm_bp.route('/shaping/cache-status', methods=['GET'])
def shaping_cache_status():
    """查询指定设计/会话/上传 STEP 的成型预生成任务状态与持久化缓存状态。"""
    from core.rfm import shaping_pregen

    upload_id = str(request.args.get('upload_id') or '').strip()
    sid = str(request.args.get('session_id') or '').strip()
    design_id_raw = str(request.args.get('design_id') or '').strip()
    step_path = None
    step_name = ''
    err_msg = None

    if upload_id:
        try:
            step_path, step_name = _lookup_shaping_upload(upload_id)
        except ValueError as exc:
            err_msg = str(exc)
    elif sid:
        try:
            sess = _require(sid)
            step_path, step_name, err_msg = _inspect_shaping_source(sess)
        except ValueError as exc:
            err_msg = str(exc)
    elif design_id_raw:
        try:
            design_id = int(design_id_raw)
            design = get_pp_design(design_id, PP_DESIGN_DB)
            if not design:
                err_msg = '工艺设计不存在'
            else:
                fake_sess = {
                    'design_id': design_id,
                    'source_file_path': design.get('source_file_path') or '',
                    'source_file_name': design.get('source_file_name') or design.get('display_name') or '',
                }
                step_path, step_name, err_msg = _inspect_shaping_source(fake_sess)
        except (TypeError, ValueError) as exc:
            err_msg = str(exc)
    else:
        return jsonify(success=True, status='unavailable', source_step_available=False, progress=0, message='未指定管件来源')

    if not step_path:
        return jsonify(
            success=True,
            status='unavailable',
            source_step_available=False,
            source_step_name=step_name,
            progress=0,
            message=err_msg or '未关联有效 STEP 文件',
        )
    status = shaping_pregen.get_status_for_step(step_path)
    return jsonify(
        success=True,
        source_step_available=True,
        source_step_name=step_name or os.path.basename(step_path),
        **status,
    )


@rfm_bp.route('/shaping-preview/<session_id>')
def shaping_preview(session_id):
    sess = _require(session_id)
    if sess.get('operation') != 'shaping' or not sess.get('generated'):
        raise ValueError('请先生成成型外径型腔模型')
    preview_path = sess.get('shaping_preview_path')
    if not preview_path or not os.path.isfile(preview_path):
        raise ValueError('当前模型无分型实体预览数据（反切模具或旧会话）')
    with open(preview_path, encoding='utf-8') as stream:
        data = json.load(stream)
    return jsonify(success=True, preview=data)


@rfm_bp.route('/shaping-mandrel-preview/<session_id>')
def shaping_mandrel_preview(session_id):
    sess = _require(session_id)
    if sess.get('operation') != 'shaping' or not sess.get('mandrel_generated'):
        raise ValueError('当前会话尚未生成成型芯轴模型')
    preview_path = sess.get('shaping_mandrel_preview_path')
    if not preview_path or not os.path.isfile(preview_path):
        raise ValueError('当前成型芯轴无三维预览数据')
    with open(preview_path, encoding='utf-8') as stream:
        data = json.load(stream)
    return jsonify(success=True, preview=data)


def _generate_shaping_outer_envelope(sess, sid, data):
    """硬模成型 → 成型：采用多进程并行 + 持久化磁盘缓存 + 共享对齐坐标同轴输出。"""
    from core.rfm import shaping_pregen
    from core.rfm.outer_envelope.engine import read_step_buffer
    from core.rfm.shaping_parallel import build_shaping_pair

    upload_id = str(data.get('shaping_upload_id') or '').strip()
    if upload_id:
        up_path, up_name = _lookup_shaping_upload(upload_id)
        sess['override_step_path'] = up_path
        sess['shaping_upload_id'] = upload_id
        sess['source_file_name'] = up_name
        sess['part_label'] = os.path.splitext(up_name)[0]

    cfg = sess.get('config') or {}
    parting_mode = str(cfg.get('parting_mode') or 'ab').strip().lower()
    parting_topology = str(cfg.get('parting_topology') or 'three').strip().lower()
    parting_angle = float(cfg.get('parting_angle') if cfg.get('parting_angle') is not None else 45.0)
    force = bool(data.get('force', False))
    mold_enabled = bool(cfg.get('mold_enabled'))
    step_path = _resolve_shaping_step(sess)

    sess['generated'] = False
    sess['mandrel_generated'] = False
    for key in (
        'mesh_bytes_b64',
        'step_bytes_b64',
        'mandrel_mesh_bytes_b64',
        'mandrel_step_bytes_b64',
        'step_path',
        'stl_path',
        'mandrel_step_path',
        'mandrel_stl_path',
        'mandrel_entity',
    ):
        sess.pop(key, None)
    sess.pop('shaping_preview_path', None)
    sess.pop('shaping_mandrel_preview_path', None)
    _save_sess(sid, sess)

    t_start = time.perf_counter()
    cache_hit = False
    use_cache = (parting_mode == 'ab' and parting_topology == 'three')
    if use_cache:
        pair, cache_hit = shaping_pregen.acquire_shaping_result(
            step_path,
            parting_mode=parting_mode,
            parting_topology=parting_topology,
            parting_angle=parting_angle,
            force=force,
            part_label=_part_label(sess),
        )
    else:
        pair = build_shaping_pair(
            step_path,
            parting_mode=parting_mode,
            parting_topology=parting_topology,
            parting_angle=parting_angle,
            include_preview=not mold_enabled,
        )

    out_shaping_dir = os.path.join(DATA_DIR, 'rfm_shaping')
    os.makedirs(out_shaping_dir, exist_ok=True)
    quality = dict(pair.get('quality') or {})
    section_summary = dict(pair.get('section_summary') or {})
    mold_info = None
    preview_path = None
    preview_data = None

    if mold_enabled:
        shape = read_step_buffer(pair['outer_step'])
        shape, mold_info = cut_mold(shape, cfg)
        mesh = mesh_from_shape(shape)
        stl = mesh.export(file_type='stl')
        step = step_bytes(shape)
        out_vertices = len(mesh.vertices)
        out_faces = len(mesh.faces)
        entity_info = {'applied': False, 'reason': '反切模具不展示分型预览'}
    else:
        stl = pair['outer_stl']
        step = pair['outer_step']
        preview_data = pair.get('outer_preview')
        out_vertices = int(pair.get('outer_vertices') or 0)
        out_faces = int(pair.get('outer_faces') or 0)
        preview_path = os.path.join(out_shaping_dir, f'{sid}_envelope_preview.json')
        if preview_data is not None:
            _write_json(preview_path, preview_data)
        entity_info = dict(pair.get('outer_entity') or {})

    # 成型芯轴直接复用联合结果/缓存产物
    mandrel_entity = None
    mandrel_preview_data = None
    mandrel_preview_path = None
    mandrel_download_name = None
    mandrel_error = pair.get('mandrel_error')
    mandrel_vertices = int(pair.get('mandrel_vertices') or 0)
    mandrel_faces = int(pair.get('mandrel_faces') or 0)
    if pair.get('has_mandrel') and pair.get('mandrel_step') and pair.get('mandrel_stl'):
        mandrel_step = pair['mandrel_step']
        mandrel_stl = pair['mandrel_stl']
        mandrel_preview_data = pair.get('mandrel_preview')
        mandrel_preview_path = os.path.join(out_shaping_dir, f'{sid}_mandrel_preview.json')
        if mandrel_preview_data is not None:
            _write_json(mandrel_preview_path, mandrel_preview_data)
        m_paths = {}
        for fmt, content in (('stl', mandrel_stl), ('step', mandrel_step)):
            mp = os.path.join(out_shaping_dir, f'{sid}_mandrel.{fmt}')
            with open(mp, 'wb') as stream:
                stream.write(content)
            m_paths[fmt] = mp
        mandrel_download_name = _download_name(sess, 'mandrel')
        mandrel_entity = dict(pair.get('mandrel_entity') or {}, download_name=mandrel_download_name)
        sess['mandrel_stl_path'] = m_paths['stl']
        sess['mandrel_step_path'] = m_paths['step']
        sess['mandrel_entity'] = mandrel_entity
        sess['shaping_mandrel_preview_path'] = mandrel_preview_path
        sess['mandrel_generated'] = True

    paths = {}
    for fmt, content in (('stl', stl), ('step', step)):
        path = os.path.join(out_shaping_dir, f'{sid}.{fmt}')
        with open(path, 'wb') as stream:
            stream.write(content)
        paths[fmt + '_path'] = path

    sess['stl_path'] = paths['stl_path']
    sess['step_path'] = paths['step_path']
    sess['entity'] = entity_info
    sess['mold_info'] = mold_info
    sess['shaping_preview_path'] = preview_path
    sess['generated'] = True
    _save_sess(sid, sess)

    download_name = _download_name(sess)
    if isinstance(entity_info, dict):
        entity_info = dict(entity_info, download_name=download_name)
    elapsed_seconds = round(time.perf_counter() - t_start, 2)
    return jsonify(
        success=True,
        vertices=out_vertices,
        faces=out_faces,
        mold_info=mold_info,
        entity=entity_info,
        envelope_preview=preview_data,
        download_name=download_name,
        has_mandrel=bool(mandrel_entity),
        mandrel_entity=mandrel_entity,
        mandrel_preview=mandrel_preview_data,
        mandrel_download_name=mandrel_download_name,
        mandrel_vertices=mandrel_vertices,
        mandrel_faces=mandrel_faces,
        mandrel_error=mandrel_error,
        part_label=_part_label(sess),
        source_step_name=os.path.basename(step_path),
        model_kind='mold' if mold_info else 'shaping',
        quality=quality,
        section_summary=section_summary,
        cache_hit=bool(cache_hit),
        elapsed_seconds=elapsed_seconds,
        **paths,
    )


def _generate(kind):
    data = _body()
    sid = data.get('session_id')
    sess = _require(sid)
    op = sess['operation']
    if op == 'shaping':
        if kind in ('cavity', 'mandrel'):
            raise ValueError('此工序不支持所选模型')
        return _generate_shaping_outer_envelope(sess, sid, data)
    validated = _validate_flattening_session(sess)
    if validated is not None:
        sess['flattening_defaults'] = validated
    proc = _build_processor_from_sess(sess, resolve_centerline=(op == 'bending'))
    if kind in ('cavity', 'mandrel') and op != 'belling':
        raise ValueError('此工序不支持所选模型')
    prefix = kind+'_' if kind else ''
    sess[prefix+'generated'] = False
    for key in (prefix+'mesh_bytes_b64', prefix+'step_bytes_b64'):
        sess.pop(key, None)
    _save_sess(sid, sess)
    if kind == 'mandrel':
        mesh = proc.generate_mandrel()
        shape = proc.shape
    elif kind == 'cavity' or (not kind and op == 'belling' and sess['config'].get('mold_enabled')):
        mesh = proc.generate_cavity_model()
        shape = proc.cavity_shape
    else:
        mesh = proc.generate_model()
        shape = proc.shape
    # Judge the surface before the mould cut: a boolean would bury a folded
    # band under box faces and the seam sweep could no longer see it.
    quality = inspect_solid(shape)
    if quality['status'] == 'reject':
        raise ValueError(quality['warnings'][0] if quality['warnings'] else '生成曲面未通过几何自检')
    bend_warning = getattr(proc, 'bend_warning', None)
    mono_report = getattr(proc, 'bend_monotonic_report', None) if op == 'bending' else None
    cl_warning = getattr(proc, 'centerline_warning', None) if op == 'bending' else None
    iso_report = getattr(proc, 'isocline_fix_report', None) if op == 'bending' else None
    extra_warnings = []
    if bend_warning:
        extra_warnings.append(bend_warning)
    if cl_warning:
        extra_warnings.append(cl_warning)
    if isinstance(mono_report, dict) and mono_report.get('message'):
        extra_warnings.append(mono_report['message'])
    if isinstance(iso_report, dict) and iso_report.get('warning'):
        extra_warnings.append(iso_report['warning'])
    if extra_warnings:
        quality = dict(quality)
        quality['warnings'] = list(quality.get('warnings') or []) + extra_warnings
        if quality.get('status') == 'ok':
            quality['status'] = 'warn'
    mold_info = None
    if not kind and sess['config'].get('mold_enabled'):
        shape, mold_info = cut_mold(shape, sess['config'])
        mesh = mesh_from_shape(shape)

    # 实体化：原生光滑 3 面连续实体（扩口/压扁/压弯标准坐标系预处理）直接复用原 3 面实体，
    # 不含分型线，不再走 FreeCAD pipe 重蒙皮；其余工序照常走流水线。
    entity_info = None
    if mold_info is None:
        if op == 'belling':
            try:
                from core.entity import checks as entity_checks
                rec = entity_checks.inspect_shape(shape)
                is_cavity = (kind == 'cavity')
                prof = getattr(proc, 'cavity_profile' if is_cavity else 'mandrel_profile', None) or {}
                entity_info = {
                    'applied': True,
                    'route': 'native',
                    'model_key': '扩口_扩口腔体' if is_cavity else '扩口_扩口芯轴',
                    'faces': rec.faces,
                    'edges': rec.edges,
                    'solids': rec.solids,
                    'free_edges': rec.free_edges,
                    'parting_edges': rec.parting_edges,
                    'valid': rec.valid,
                    'volume_before': rec.volume_mm3,
                    'volume_after': rec.volume_mm3,
                    'direction': 'X轴标准系·3面光滑回转体（无分型线）' if is_cavity else 'X轴标准系·3面精确回转体',
                    'sections_used': len(prof.get('stations_mm') or []),
                    'sections_total': len(sess.get('sections_full') or sess['perimeter_data']),
                    'problems': [],
                }
            except Exception as exc:  # noqa: BLE001 - 体检异常不阻断出图
                entity_info = {'applied': False, 'error': str(exc)}
        elif getattr(proc, 'native_three_face', False) or getattr(proc, 'native_four_face', False):
            try:
                from core.entity import checks as entity_checks
                rec = entity_checks.inspect_shape(shape)
                stations_arr = getattr(proc, 'generated_stations', None)
                entity_info = {
                    'applied': True,
                    'route': 'native',
                    'model_key': '压扁_压扁模型' if op == 'flattening' else '压弯_压弯模型',
                    'faces': rec.faces,
                    'edges': rec.edges,
                    'solids': rec.solids,
                    'free_edges': rec.free_edges,
                    'parting_edges': rec.parting_edges,
                    'valid': rec.valid,
                    'volume_before': rec.volume_mm3,
                    'volume_after': rec.volume_mm3,
                    'direction': '标准坐标系·3面连续实体（无分型线）' if getattr(proc, 'native_three_face', False) else 'xOy两侧镜像(±Z)',
                    'sections_used': int(len(stations_arr)) if stations_arr is not None else 0,
                    'sections_total': len(sess.get('sections_full') or sess['perimeter_data']),
                    'problems': [],
                }
            except Exception as exc:  # noqa: BLE001 - 体检异常不阻断出图
                entity_info = {'applied': False, 'error': str(exc)}
        else:
            requested = str(data.get('entity_route') or data.get('route') or '').strip().lower()
            # 成型页选 121 = v1 测量口径 + 121 保形；扩口仍按当前工序外形。
            if op == 'shaping' and not kind and requested in ('121', 'selfref', 'reference', '保形'):
                shape, entity_info = _v1_121_shape(
                    sess, lambda msg: logger.info('[v1] %s', msg)
                )
                mesh = mesh_from_shape(shape)
                quality = inspect_solid(shape)
                from core.entity import rfm_bridge
                logger.info('v1+121 实体化完成：%s', rfm_bridge.describe(entity_info))
            elif op == 'shaping' and not kind and requested in ('c1', 'extrapolate', '外推'):
                # 成型页选 c1 = c1 口径测量 + C1 外推，与流水线 c1 路线完全一致。
                shape, entity_info = _c1_caliber_shape(
                    sess, lambda msg: logger.info('[c1] %s', msg)
                )
                mesh = mesh_from_shape(shape)
                quality = inspect_solid(shape)
                from core.entity import rfm_bridge
                logger.info('c1 口径实体化完成：%s', rfm_bridge.describe(entity_info))
            else:
                try:
                    from core.entity import rfm_bridge
                    conversion = rfm_bridge.convert_shape(
                        shape, op,
                        sections=sess.get('sections_full'),
                        kind=kind,
                        entity_route=data.get('entity_route') or data.get('route'),
                        log=lambda msg: logger.info('[entity] %s', msg),
                    )
                    shape = conversion['shape']
                    mesh = mesh_from_shape(shape)
                    entity_info = conversion['info']
                    quality = inspect_solid(shape)
                    logger.info('实体化完成：%s', rfm_bridge.describe(entity_info))
                except Exception as exc:  # noqa: BLE001 - 实体化失败不拖垮原流程
                    entity_info = {'applied': False, 'error': str(exc)}
                    logger.warning('实体化失败，保留原模型：%s', exc)
    else:
        entity_info = {'applied': False, 'reason': '反切模具不转 3 面实体'}

    step = step_bytes(shape)
    stl = mesh.export(file_type='stl')
    out_dir = os.path.join(DATA_DIR, 'rfm_'+op)
    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    for fmt, content in (('stl', stl), ('step', step)):
        path = os.path.join(out_dir, sid+('_'+kind if kind else '')+'.'+fmt)
        with open(path, 'wb') as stream:
            stream.write(content)
        paths[fmt+'_path'] = path
    sess[prefix+'stl_path'] = paths['stl_path']
    sess[prefix+'step_path'] = paths['step_path']
    sess.pop(prefix+'mesh_bytes_b64', None)
    sess.pop(prefix+'step_bytes_b64', None)
    sess[prefix+'entity'] = entity_info
    sess[prefix+'generated'] = True
    if not kind and op == 'belling' and not mold_info:
        # Keep the legacy primary output, but always expose the mandrel through
        # its own stable route, even when another output is generated afterward.
        for key in ('stl_path', 'step_path', 'generated'):
            sess['mandrel_'+key] = sess[key]
        sess.pop('mandrel_mesh_bytes_b64', None)
        sess.pop('mandrel_step_bytes_b64', None)
    if op == 'belling' and getattr(proc, 'cavity_profile', None):
        sess['belling_cavity_profile'] = proc.cavity_profile
        try:
            _record_latest_belling_cavity_profile(sess, proc.cavity_profile)
        except Exception as exc:  # noqa: BLE001
            logger.debug('写入扩口轻量缓存失败：%s', exc)
    if not kind:
        sess['mold_info'] = mold_info
    if op == 'bending':
        pinfo = getattr(proc, 'profile_bend_info', None) or {}
        if pinfo.get('resolved_side'):
            sess['bending_resolved_profile_side'] = pinfo['resolved_side']
        else:
            sess.pop('bending_resolved_profile_side', None)
        sess['bending_isocline_fixed'] = bool(isinstance(iso_report, dict) and iso_report.get('applied'))
    _save_sess(sid, sess)
    if isinstance(entity_info, dict):
        entity_info = dict(entity_info, download_name=_download_name(sess, kind))
    section_summary = {
        'source': '原始外轮廓' if op == 'shaping' else '前序工艺周长/轴长',
        'stations': len(sess.get('sections_full') or sess['perimeter_data']),
        'bend_percent': int(getattr(proc, 'bend_percent', 100)) if op == 'bending' else None,
        'flattening_ratio': (
            float(getattr(proc, 'resolved_flattening_ratio', proc.flattening_ratio))
            if (
                (op == 'flattening' or (op == 'bending' and getattr(proc, 'flattening_executed', False)))
                and getattr(proc, 'resolved_flattening_ratio', proc.flattening_ratio) is not None
            ) else None
        ),
        'press_axis': getattr(proc, 'press_axis', None) if op in ('flattening', 'bending') else None,
        'perimeter_offset_mm': (
            float(getattr(proc, 'applied_perimeter_offset_mm', 0.0))
            if op == 'flattening' or (op == 'bending' and getattr(proc, 'flattening_executed', False))
            else 0.0
        ) if op in ('flattening', 'bending') else None,
        'major_axis': getattr(proc, 'major_axis', None) if op in ('flattening', 'bending') else None,
        'fixed_major_axis_mm': getattr(proc, 'fixed_major_axis_mm', None) if op in ('flattening', 'bending') else None,
        'flattening_length_mm': (
            float(getattr(proc, 'flattening_length', 0.0))
            if op == 'flattening' or (op == 'bending' and getattr(proc, 'flattening_executed', False))
            else None
        ),
        'end_major_axis_mm': (
            getattr(proc, 'resolved_end_major_axis_mm', None)
            if op == 'flattening' or (op == 'bending' and getattr(proc, 'flattening_executed', False))
            else None
        ),
        'end_minor_axis_mm': (
            getattr(proc, 'resolved_end_minor_axis_mm', None)
            if op == 'flattening' or (op == 'bending' and getattr(proc, 'flattening_executed', False))
            else None
        ),
        'default_k': getattr(proc, 'default_k', None) if op in ('flattening', 'bending') else None,
        'full_axes_min_mm': (2*proc.generated_axes.min(axis=0)).tolist() if hasattr(proc, 'generated_axes') else None,
        'full_axes_max_mm': (2*proc.generated_axes.max(axis=0)).tolist() if hasattr(proc, 'generated_axes') else None,
        'large_end_straight_mm': float(getattr(proc, 'large_end_straight_mm', 0.0)) if op in ('flattening', 'bending') else None,
        'exclude_large_end_straight': bool(getattr(proc, 'exclude_large_end_straight', False)) if op in ('flattening', 'bending') else None,
        'model_length_mm': (
            float(getattr(proc, 'effective_model_length_mm', None) or getattr(proc, 'effective_length_mm', None) or 0.0)
            if op in ('flattening', 'bending') else None
        ),
        'bending_reference_mode': getattr(proc, 'bending_reference_mode', 'centerline') if op == 'bending' else None,
        'bending_profile_side': (
            (getattr(proc, 'profile_bend_info', None) or {}).get('resolved_side')
            if op == 'bending' else None
        ),
    }
    bend_report = None
    if op == 'bending':
        bend_report = {
            'reference_mode': getattr(proc, 'bending_reference_mode', 'centerline'),
            'profile_info': getattr(proc, 'profile_bend_info', None),
            'belling_inheritance': getattr(proc, 'belling_inheritance_info', None),
            'smooth_large_end_isocline': bool(getattr(proc, 'smooth_large_end_isocline', True)),
            'isocline_fix': iso_report,
            'centerline_source': getattr(proc, 'centerline_source', 'sections'),
            'centerline_warning': getattr(proc, 'centerline_warning', None),
            'monotonic': getattr(proc, 'bend_monotonic_report', None),
            'large_end_straight_mm': float(getattr(proc, 'large_end_straight_mm', 0.0)),
            'exclude_large_end_straight': bool(getattr(proc, 'exclude_large_end_straight', False)),
            'trim_non_monotonic_bend': bool(getattr(proc, 'trim_non_monotonic_bend', False)),
            'clean_info': getattr(proc, 'centerline_clean_info', None),
        }
    return jsonify(success=True, vertices=len(mesh.vertices), faces=len(mesh.faces),
                   mold_info=mold_info, entity=entity_info,
                   download_name=_download_name(sess, kind),
                   part_label=_part_label(sess),
                   model_kind='mold' if mold_info else ('mandrel' if op == 'belling' and not kind else (kind or op)),
                   quality=quality,
                   belling_profile=(getattr(proc, 'mandrel_profile', None) or getattr(proc, 'cavity_profile', None)) if op == 'belling' else None,
                   bend_report=bend_report,
                   section_summary=section_summary,
                   qa_applied=bool(sess.get('qa_applied')),
                   qa_warning=str(sess.get('qa_warning') or ''),
                   qa_source_info=sess.get('qa_source_info') or {},
                   flattening_defaults=validated or sess.get('flattening_defaults'),
                   **paths)


@rfm_bp.route('/generate', methods=['POST'])
def generate():
    return _generate('')


@rfm_bp.route('/generate-cavity', methods=['POST'])
def generate_cavity():
    return _generate('cavity')


@rfm_bp.route('/generate-mandrel', methods=['POST'])
def generate_mandrel():
    return _generate('mandrel')


def _download(sid, kind='', preview=False):
    sess = _require(sid)
    prefix = kind+'_' if kind else ''
    if not sess.get(prefix+'generated'):
        raise ValueError('请先生成模型')
    mime = 'application/octet-stream' if preview else 'application/step'
    dl_name = _download_name(sess, kind, preview)
    path_key = prefix + ('stl_path' if preview else 'step_path')
    file_path = sess.get(path_key)
    if file_path and os.path.isfile(file_path):
        response = send_file(file_path, as_attachment=True, download_name=dl_name, mimetype=mime)
        response.headers['Cache-Control'] = 'no-store'
        return response
    key = prefix+('mesh_bytes_b64' if preview else 'step_bytes_b64')
    if not sess.get(key):
        raise ValueError('旧会话缺少 CAD 实体，请重新生成')
    content = base64.b64decode(sess[key])
    response = send_file(io.BytesIO(content), as_attachment=True, download_name=dl_name, mimetype=mime)
    response.headers['Cache-Control'] = 'no-store'
    return response


@rfm_bp.route('/preview/<session_id>')
def preview_stl(session_id):
    return _download(session_id, preview=True)


@rfm_bp.route('/download/<session_id>')
def download_step(session_id):
    return _download(session_id)


@rfm_bp.route('/preview-cavity/<session_id>')
def preview_cavity_stl(session_id):
    return _download(session_id, 'cavity', True)


@rfm_bp.route('/download-cavity/<session_id>')
def download_cavity_step(session_id):
    return _download(session_id, 'cavity')


@rfm_bp.route('/preview-mandrel/<session_id>')
def preview_mandrel_stl(session_id):
    return _download(session_id, 'mandrel', True)


@rfm_bp.route('/download-mandrel/<session_id>')
def download_mandrel_step(session_id):
    return _download(session_id, 'mandrel')


@rfm_bp.route('/save', methods=['POST'])
def save():
    sid = _body().get('session_id')
    sess = _require(sid)
    if not sess.get('generated'):
        raise ValueError('请先生成模型')
    # Keep the existing catalog contract; geometry and all inputs remain in the
    # complete persistent session referenced by each catalog record.
    op = sess['operation']
    out_dir = os.path.join(DATA_DIR, 'rfm_'+op)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, op+'_database.json')
    catalog = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as stream:
            catalog = json.load(stream)
        if not isinstance(catalog, dict):
            raise ValueError('已有模型目录格式无效，未覆盖历史目录')
    catalog[sid] = {'session_id': sid, 'operation': op, 'config': sess['config'],
                    'generated': True, 'design_id': sess.get('design_id'),
                    'source': sess.get('source'), 'mold_info': sess.get('mold_info')}
    if op == 'belling':
        catalog[sid].update(mandrel_generated=sess.get('mandrel_generated', False),
                            cavity_generated=sess.get('cavity_generated', False))
    _write_json(path, catalog)
    sess['saved'] = True
    _save_sess(sid, sess)
    return jsonify(success=True, message='模型、参数和来源数据已保存')
