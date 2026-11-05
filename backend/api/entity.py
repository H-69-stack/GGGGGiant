"""一体化流水线 Web API（蓝图 ``/api/entity``）。

前端「一体化流水线」页面用到的全部接口：

* ``GET  /status``            运行状态、可选件/模型/路线、输出根目录
* ``GET  /parts``             扫 ``settings.SRC_PARTS_DIR`` 的原始管件
* ``GET  /plan``              静态计划预览（件 × 模型 × 路线）
* ``POST /run``               后台线程执行 ``core.entity.orchestrator.run(ctx)``
* ``GET  /jobs``              任务列表（内存）
* ``GET  /jobs/<id>``         任务进度：每件 × 每类 × 每路线的状态/体积/面数/耗时
* ``GET  /jobs/<id>/files``   该任务已产出的文件清单
* ``POST /stop``              协作式停止（置 ``ctx.options['stop_event']``）
* ``GET  /download?path=``    下载 ``out_root`` 白名单内的 STEP / 报告

orchestrator 由 S7 并行开发，本文件只在函数内部 import，缺失时返回可读的
503，不阻塞蓝图注册。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

entity_bp = Blueprint('entity', __name__)

#: 内存中最多保留的任务数
_MAX_JOBS = 20
#: 单个任务最多保留的日志行数
_MAX_LOG_LINES = 2000
#: 每次返回给前端的日志行数
_LOG_TAIL = 200
#: 允许下载的后缀（STEP / 报告 / 日志）
_DOWNLOAD_SUFFIXES = frozenset({
    '.step', '.stp', '.json', '.md', '.csv', '.log', '.stl', '.txt',
})
_SOURCE_SUFFIXES = frozenset({'.stp', '.step'})

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.RLock()


# ---------------------------------------------------------------- 通用小工具


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _settings():
    from core.entity import settings
    return settings


def _contracts():
    from core.entity import contracts
    return contracts


def _import_orchestrator():
    from core.entity import orchestrator
    return orchestrator


def _orchestrator_path() -> Path:
    return Path(__file__).resolve().parents[1] / 'core' / 'entity' / 'orchestrator.py'


def _error(message: str, code: int = 400):
    return jsonify({'success': False, 'message': message}), code


def _rel_to(out_root, path):
    """绝对路径 → 相对 out_root 的 posix 路径；不在 out_root 内返回 None。"""
    if not path:
        return None
    try:
        root = Path(out_root).resolve()
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = root / candidate
        return candidate.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _step_rel(out_root, part, step):
    """把 RouteResult.step（绝对路径或相对路径）转成 out_root 相对路径。"""
    if not step:
        return None
    candidate = Path(step)
    if candidate.is_absolute():
        return _rel_to(out_root, candidate)
    root = Path(out_root)
    for base in (root / candidate, root / part / candidate):
        try:
            if base.is_file():
                return _rel_to(out_root, base)
        except OSError:
            continue
    return None


def _size_of(path):
    try:
        return path.stat().st_size
    except OSError:
        return None


def _mtime_of(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(
            timespec='seconds')
    except OSError:
        return None


# ---------------------------------------------------------------- 契约数据


def _scan_parts():
    """扫 SRC_PARTS_DIR，返回 (parts, src_dir)。同 stem 的 .stp/.step 只留一个。"""
    settings = _settings()
    src = Path(settings.SRC_PARTS_DIR)
    src_str = str(src)
    if not src.is_dir():
        return [], src_str

    contracts = _contracts()
    files = sorted(
        (p for p in src.iterdir() if p.is_file() and p.suffix.lower() in _SOURCE_SUFFIXES),
        key=lambda p: p.name.lower(),
    )
    parts = []
    seen = set()
    for file_path in files:
        name = file_path.stem
        if name in seen:
            continue
        seen.add(name)
        parts.append({
            'name': name,
            'file': file_path.name,
            'path': str(file_path),
            'size': _size_of(file_path),
            'mtime': _mtime_of(file_path),
            'end_treatment': contracts.end_treatment_for(name),
            'reference': name in contracts.REFERENCE_PARTS,
        })
    return parts, src_str


def _models_payload():
    contracts = _contracts()
    return [
        {
            'key': m.key,
            'label': f'{m.op_label}·{m.name}',
            'op': m.op,
            'op_label': m.op_label,
            'name': m.name,
            'contour': m.contour,
            'slug': m.slug,
            'c1_kind': m.c1_kind,
        }
        for m in contracts.MODELS
    ]


def _routes_payload():
    contracts = _contracts()
    return [
        {'key': route, 'label': contracts.ROUTE_LABELS.get(route, route)}
        for route in contracts.ROUTES
    ]


def _default_routes_payload():
    """模型键 → 默认路线（外径形腔 c1，其余 pipe）的外层映射。"""
    contracts = _contracts()
    return [
        {
            'key': m.key,
            'model': f'{m.op_label}·{m.name}',
            'route': contracts.default_route(m.key),
            'route_label': contracts.ROUTE_LABELS.get(contracts.default_route(m.key), ''),
        }
        for m in contracts.MODELS
    ]


def _build_items(parts, models, routes):
    contracts = _contracts()
    model_labels = {m.key: f'{m.op_label}·{m.name}' for m in contracts.MODELS}
    route_labels = dict(contracts.ROUTE_LABELS)
    items = []
    for part in parts:
        for key in models:
            for route in (routes or (contracts.default_route(key),)):
                items.append({
                    'part': part,
                    'key': key,
                    'model': model_labels.get(key, key),
                    'route': route,
                    'route_label': route_labels.get(route, route),
                    'status': 'pending',
                    'volume_mm3': None,
                    'volume_error_pct': None,
                    'faces': None,
                    'valid': None,
                    'seconds': None,
                    'error': None,
                    'step': None,
                    'step_rel': None,
                })
    return items


# ---------------------------------------------------------------- 任务对象


def _new_job(parts, models, routes, force, ensure_design=False):
    settings = _settings()
    job_id = uuid.uuid4().hex[:12]
    job = {
        'id': job_id,
        'status': 'pending',
        'created': _now_iso(),
        'started': None,
        'finished': None,
        'seconds': None,
        'force': bool(force),
        'ensure_design': bool(ensure_design),
        'designs': {},
        'parts': list(parts),
        'models': list(models),
        'routes': list(routes) if routes else None,
        'src_dir': str(settings.SRC_PARTS_DIR),
        'out_root': str(settings.OUT_ROOT),
        'error': None,
        'traceback': None,
        'current_part': None,
        'stop_requested': False,
        'logs': [],
        'items': _build_items(parts, models, routes),
        'counts': None,
        'progress_pct': 0.0,
        '_reports': {},
        '_index': {},
        '_stop_event': threading.Event(),
        '_thread': None,
        '_started_ts': None,
        '_finished_ts': None,
        '_final_collected': False,
    }
    job['_index'] = {
        (item['part'], item['key'], item['route']): item for item in job['items']
    }
    return job


def _job_running(job) -> bool:
    return job.get('status') in ('pending', 'running')


def _active_job_locked():
    for job in _JOBS.values():
        if _job_running(job):
            return job
    return None


def _prune_jobs_locked():
    if len(_JOBS) <= _MAX_JOBS:
        return
    ordered = sorted(_JOBS.values(), key=lambda j: j.get('created') or '')
    for job in ordered:
        if len(_JOBS) <= _MAX_JOBS:
            break
        if _job_running(job):
            continue
        _JOBS.pop(job['id'], None)


def _append_log(job, message):
    line = str(message)
    with _JOBS_LOCK:
        logs = job['logs']
        logs.append(line)
        if len(logs) > _MAX_LOG_LINES:
            del logs[:_MAX_LOG_LINES - 500]
    try:
        print(f'[entity:{job["id"]}] {line}')
    except Exception:
        pass


def _record_progress(job, event):
    """给 orchestrator 的可选进度回调（``ctx.options['progress']``）。"""
    if not isinstance(event, dict):
        _append_log(job, event)
        return
    if event.get('message'):
        _append_log(job, event['message'])
    part = event.get('part')
    key = event.get('key') or event.get('model')
    route = event.get('route')
    if not (part and key and route):
        return
    with _JOBS_LOCK:
        item = job['_index'].get((part, key, route))
        if not item:
            return
        for field in ('status', 'volume_mm3', 'volume_error_pct', 'faces',
                      'valid', 'seconds', 'error'):
            if field in event and event[field] is not None:
                item[field] = event[field]
        if event.get('step'):
            item['step'] = str(event['step'])
            item['step_rel'] = _rel_to(job['out_root'], event['step'])


# ---------------------------------------------------------------- 结果收集


def _load_report_results(job, part):
    """读 ``<part>/report.json`` 的 results，按 (key, route) 建索引（带 mtime 缓存）。"""
    report_path = Path(job['out_root']) / part / 'report.json'
    try:
        stat = report_path.stat()
    except OSError:
        return None
    cache = job['_reports'].get(part)
    if cache and cache[0] == stat.st_mtime_ns and cache[1] == stat.st_size:
        return cache[2]

    results = {}
    try:
        data = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        data = None
    raw_results = data.get('results') if isinstance(data, dict) else None
    if isinstance(raw_results, list):
        for result in raw_results:
            if not isinstance(result, dict):
                continue
            key = result.get('key')
            route = result.get('route')
            if key and route:
                results[(key, route)] = result
    job['_reports'][part] = (stat.st_mtime_ns, stat.st_size, results)
    return results


def _scan_part_artifacts(job, part):
    """扫描该件已产出的 route STEP 与 5 类模型 STEP。"""
    base = Path(job['out_root']) / part
    produced = {}
    contracts = _contracts()
    explicit = job.get('routes') or None
    scan_routes = list(explicit) if explicit else list(contracts.ROUTES)
    for route in scan_routes:
        sub = '10_c1' if route == 'c1' else '20_pipe'
        directory = base / sub
        if not directory.is_dir():
            continue
        suffix = f'__{route}.step'
        try:
            for file_path in directory.iterdir():
                if file_path.is_file() and file_path.name.endswith(suffix):
                    produced[(file_path.name[: -len(suffix)], route)] = file_path
        except OSError:
            continue

    models = {}
    model_dir = base / '00_models'
    if model_dir.is_dir():
        try:
            for file_path in model_dir.iterdir():
                if file_path.is_file() and file_path.suffix.lower() in _SOURCE_SUFFIXES:
                    models[file_path.stem] = file_path
        except OSError:
            pass
    return produced, models


def _apply_result(item, result, out_root, part):
    status = str(result.get('status') or '').strip().lower()
    if status not in ('ok', 'failed', 'skipped', 'running', 'pending'):
        status = 'ok' if result.get('step') else 'failed'
    item['status'] = status
    step = result.get('step') or result.get('step_path')
    item['step'] = str(step) if step else None
    item['step_rel'] = _step_rel(out_root, part, step)
    item['volume_mm3'] = result.get('volume_mm3')
    item['volume_error_pct'] = result.get('volume_error_pct')
    item['faces'] = result.get('faces')
    item['valid'] = result.get('valid')
    item['seconds'] = result.get('seconds')
    item['error'] = result.get('error')


def _counts(job):
    counts = {
        'total': len(job['items']),
        'pending': 0,
        'running': 0,
        'produced': 0,
        'ok': 0,
        'failed': 0,
        'skipped': 0,
        'stopped': 0,
    }
    for item in job['items']:
        status = item.get('status') or 'pending'
        if status not in counts:
            status = 'pending'
        counts[status] += 1
    counts['done'] = (
        counts['ok'] + counts['failed'] + counts['skipped'] + counts['produced']
    )
    return counts


def _collect_locked(job, *, final=False):
    """把磁盘上的 report.json / 已产出 STEP 合并进任务 items（须持锁调用）。"""
    out_root = job['out_root']
    running = _job_running(job)

    for part in job['parts']:
        results = _load_report_results(job, part)
        produced, _models = _scan_part_artifacts(job, part)

        for (key, route), file_path in produced.items():
            item = job['_index'].get((part, key, route))
            if not item or item['status'] in ('ok', 'failed', 'skipped'):
                continue
            if item['status'] in ('pending', 'running'):
                item['status'] = 'produced'
                item['step'] = str(file_path)
                item['step_rel'] = _rel_to(out_root, file_path)

        if results:
            for (key, route), result in results.items():
                item = job['_index'].get((part, key, route))
                if item:
                    _apply_result(item, result, part=part, out_root=out_root)

    if running and not job.get('stop_requested'):
        current = None
        for part in job['parts']:
            if not (Path(out_root) / part / 'report.json').is_file():
                current = part
                break
        job['current_part'] = current
    else:
        current = None
        job['current_part'] = None

    # 「运行中」是派生状态：只把当前件里还没结果的单元标成 running，
    # 换件/停止时先回退，避免上一件的 running 永久残留。
    for item in job['items']:
        if item.get('status') == 'running':
            item['status'] = 'pending'
    if current:
        for item in job['items']:
            if item['part'] == current and item['status'] == 'pending':
                item['status'] = 'running'

    counts = _counts(job)
    job['counts'] = counts
    total = counts['total'] or 0
    job['progress_pct'] = round((counts['done'] / total) * 100, 1) if total else 0.0
    if final:
        job['_final_collected'] = True


def _collect_if_needed_locked(job):
    if job.get('_final_collected') and not _job_running(job):
        return
    _collect_locked(job, final=not _job_running(job))


def _apply_report_object(job, report):
    """把 run_part 返回的 PartReport 合并进 items（兼容 dataclass / dict）。"""
    try:
        data = report.to_dict() if hasattr(report, 'to_dict') else report
    except Exception:
        return
    if not isinstance(data, dict):
        return
    part = data.get('part')
    results = data.get('results') or []
    with _JOBS_LOCK:
        for result in results:
            if not isinstance(result, dict):
                continue
            key = result.get('key')
            route = result.get('route')
            if not (part and key and route):
                continue
            item = job['_index'].get((part, key, route))
            if item:
                _apply_result(item, result, job['out_root'], part)


# ---------------------------------------------------------------- 任务运行


def _design_gen():
    """延迟导入补算模块（core.entity.design_gen）。"""
    from core.entity import design_gen

    return design_gen


def _ensure_designs_for_job(job, log):
    """运行前补算缺失的上游工艺设计：只补缺，不覆盖已有登记，失败不阻断。"""
    out_root = job.get('out_root')
    try:
        design_gen = _design_gen()
    except Exception as exc:  # noqa: BLE001
        log(f'[design] design_gen 不可用，跳过补算：{type(exc).__name__}: {exc}')
        return
    stop_event = job.get('_stop_event')
    for part in list(job.get('parts') or []):
        if stop_event is not None and stop_event.is_set():
            log('[design] 收到停止请求，跳过剩余补算')
            return
        try:
            existing = design_gen.existing_design(part)
        except Exception as exc:  # noqa: BLE001
            existing = None
            log(f'[design] 读取 {part} 的设计登记失败：{type(exc).__name__}: {exc}')
        if existing:
            job['designs'][part] = {
                'state': 'registered',
                'design_id': existing.get('id'),
                'route': existing.get('pp_method'),
            }
            log(f'[design] {part} 已登记设计 #{existing.get("id")}（{existing.get("pp_method")}）')
            continue
        log(f'[design] {part} 未登记工艺设计，按推荐路线尝试补算…')
        try:
            result = design_gen.create_default_design(part, out_root, log=log)
        except Exception as exc:  # noqa: BLE001
            result = {'state': 'error', 'message': f'{type(exc).__name__}: {exc}'}
        job['designs'][part] = {
            key: result.get(key)
            for key in ('state', 'design_id', 'route', 'fitness', 'message')
        }
        state = result.get('state')
        if state == 'created':
            log(f'[design] {part}：{result.get("message")}')
        elif state == 'infeasible':
            log(f'[design] {part}：{result.get("message")}（继续跑流水线，不阻断）')
        elif state == 'no_measured':
            log(f'[design] {part}：缺少测量缓存，先跳过补算（流水线会先测量）')
        elif state == 'error':
            log(f'[design] {part}：补算失败（继续跑流水线）：{result.get("message")}')


def _run_job(job_id: str):
    job = _JOBS.get(job_id)
    if not job:
        return
    with _JOBS_LOCK:
        job['status'] = 'running'
        job['started'] = _now_iso()
        job['_started_ts'] = time.time()

    def log(message):
        _append_log(job, message)

    try:
        contracts = _contracts()
        if job.get('ensure_design'):
            _ensure_designs_for_job(job, log)
        ctx = contracts.PipelineContext(
            src_dir=job['src_dir'],
            out_root=job['out_root'],
            parts=list(job['parts']),
            routes=tuple(job['routes']) if job.get('routes') else None,
            models=tuple(job['models']),
            force=job['force'],
            resume=not job['force'],
            options={},
            log=log,
        )
        stop_event = job['_stop_event']
        ctx.options.update({
            'stop_event': stop_event,
            'cancel_event': stop_event,
            'job_id': job_id,
            'stop_requested': stop_event.is_set,
            'progress': lambda event: _record_progress(job, event),
        })
        # 有些实现倾向把停止信号挂在 ctx 上；契约字段不变，仅附加属性。
        try:
            setattr(ctx, 'stop_event', stop_event)
        except Exception:
            pass

        orchestrator = _import_orchestrator()
        runner = getattr(orchestrator, 'run', None)
        if callable(runner):
            log('orchestrator.run(ctx) 开始执行')
            runner(ctx)
        else:
            run_part = getattr(orchestrator, 'run_part', None)
            if not callable(run_part):
                raise RuntimeError(
                    'core.entity.orchestrator 既没有 run(ctx) 也没有 run_part(ctx, part)'
                )
            log('orchestrator.run(ctx) 不存在，回退为逐件 run_part(ctx, part)')
            for part in list(job['parts']):
                if stop_event.is_set():
                    log(f'[stop] 收到停止请求，跳过剩余管件（下一个：{part}）')
                    break
                with _JOBS_LOCK:
                    job['current_part'] = part
                log(f'=== 开始管件 {part} ===')
                report = run_part(ctx, part)
                if report is not None:
                    _apply_report_object(job, report)
                with _JOBS_LOCK:
                    _collect_locked(job)

        stopped = stop_event.is_set()
        with _JOBS_LOCK:
            job['status'] = 'stopped' if stopped else 'finished'
        if stopped:
            log('[stop] 任务已停止（协作式：已完成的单元保留）')
        else:
            log('流水线执行结束')
    except BaseException as exc:  # 后台线程：任何异常都不能让状态永久 running
        with _JOBS_LOCK:
            job['status'] = 'failed'
            job['error'] = f'{type(exc).__name__}: {exc}'
            job['traceback'] = traceback.format_exc(limit=20)
        log(f'[error] {type(exc).__name__}: {exc}')
    finally:
        with _JOBS_LOCK:
            job['_finished_ts'] = time.time()
            job['finished'] = _now_iso()
            if job['_started_ts']:
                job['seconds'] = round(job['_finished_ts'] - job['_started_ts'], 1)
            job['current_part'] = None
            try:
                _collect_locked(job, final=True)
            except Exception:
                pass


# ---------------------------------------------------------------- 序列化


def _job_summary(job):
    counts = job.get('counts')
    if not counts:
        counts = _counts(job)
    return {
        'id': job['id'],
        'status': job['status'],
        'running': _job_running(job),
        'created': job['created'],
        'started': job['started'],
        'finished': job['finished'],
        'seconds': job['seconds'],
        'force': job['force'],
        'parts': list(job['parts']),
        'models': list(job['models']),
        'routes': list(job['routes']) if job.get('routes') else None,
        'default_routes': _default_routes_payload(),
        'current_part': job['current_part'],
        'stop_requested': job['stop_requested'],
        'counts': counts,
        'progress_pct': job.get('progress_pct') or 0.0,
        'error': job['error'],
        'ensure_design': bool(job.get('ensure_design')),
        'designs': dict(job.get('designs') or {}),
    }


def _job_detail(job):
    payload = _job_summary(job)
    payload.update({
        'src_dir': job['src_dir'],
        'out_root': job['out_root'],
        'items': job['items'],
        'logs': list(job['logs'][-_LOG_TAIL:]),
        'traceback': job['traceback'],
    })
    return payload


# ---------------------------------------------------------------- 路由：状态与数据


# ---------------------------------------------------------------- 设计输入与型线
#: 设计参数里按顺序展示的标量键（其余键是曲线/路径，不放进标量表）
_DESIGN_SCALAR_KEYS = (
    'D0', 'T0', 'L0', 'Dn', 'D1', 'D2', 'D3', 'T1', 'T2', 'T3', 'T4',
    'TL1', 'TL2', 'TL3', 'TL4', 'TL5', 'TLM1', 'TLM2', 'TLM3', 'TLM4',
    'LL', 'LL1', 'L1', 'L2', 'L3', 'L4', 'Ln', 'D20', 'BL', 'B_D',
)

#: 曲线抽样上限（前端 SVG 画图用，避免一次返回上万点）
_PROFILE_MAX_POINTS = 400
_CENTERLINE_MAX_POINTS = 200


def _design_db_path():
    return Path(__file__).resolve().parents[1] / 'database' / 'pp' / 'pp_design.db'


def _design_for(part):
    """从工艺设计库取出该管件的设计输入（标量参数 + 型线/壁厚曲线）。"""
    db = _design_db_path()
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect(f'file:{db.as_posix()}?mode=ro', uri=True)
        con.row_factory = sqlite3.Row
    except sqlite3.Error:
        return None
    try:
        row = con.execute(
            "select id, display_name, vehicle_spec, tube_number, pp_method, "
            "source_file_name, fitness, params_json, created_at "
            "from pp_design where source_file_name in (?, ?) "
            "order by id desc limit 1",
            (f'{part}.stp', f'{part}.step'),
        ).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        con.close()
    if row is None:
        return None

    try:
        params = json.loads(row['params_json'] or '{}')
    except ValueError:
        params = {}

    scalars, labels = [], []
    for key in _DESIGN_SCALAR_KEYS:
        if key not in params:
            continue
        value = params.get(key)
        if isinstance(value, (int, float)):
            scalars.append({'key': key, 'value': float(value)})
            labels.append(key)
    extra = {
        key: params[key] for key in ('抽管方式', '车种规格', '管件号', 'Taper段壁厚过渡')
        if key in params and not isinstance(params[key], (list, dict))
    }

    curves = params.get('壁厚数据') or []
    stations = len(curves) if isinstance(curves, list) else 0
    step = max(1, stations // _PROFILE_MAX_POINTS) if stations else 1
    picked = list(range(0, stations, step))
    if stations and picked and picked[-1] != stations - 1:
        picked.append(stations - 1)

    def _col(item, name):
        try:
            value = item.get(name)
        except AttributeError:
            return None
        return float(value) if isinstance(value, (int, float)) else None

    s, perimeter, wall, wall_mod = [], [], [], []
    for index in picked:
        item = curves[index]
        s.append(_col(item, '中心线长度(mm)'))
        perimeter.append(_col(item, '外径周长(mm)'))
        wall.append(_col(item, '壁厚(mm)'))
        wall_mod.append(_col(item, '修改后壁厚(mm)'))

    return {
        'id': row['id'],
        'display_name': row['display_name'],
        'vehicle_spec': row['vehicle_spec'],
        'tube_number': row['tube_number'],
        'pp_method': row['pp_method'],
        'source_file_name': row['source_file_name'],
        'fitness': row['fitness'],
        'created_at': row['created_at'],
        'scalars': scalars,
        'extra': extra,
        'segments': params.get('原始segments') or {},
        'stations': stations,
        'curves': {
            's_mm': s,
            'perimeter_mm': perimeter,
            'wall_mm': wall,
            'wall_modified_mm': wall_mod,
        },
    }


def _route_steps(part, meta, end_treatment, design):
    """上游工艺 + 实体化流水线的工序链（每步是否已有产物）。"""
    settings = _settings()
    out_root = Path(settings.OUT_ROOT)
    out_dir = out_root / part
    source = (meta or {}).get('path') or str(settings.SRC_PARTS_DIR / f'{part}.stp')
    measured = Path(settings.measured_path(part, end_treatment, out_root))

    def _exists(relative):
        return (out_dir / relative).is_file()

    def _first(exists_map, label):
        for key, value in exists_map.items():
            if value:
                return label.get(key, key)
        return None

    model_files = {
        model.slug: _exists(Path('00_models') / f'{model.slug}.stp')
        for model in _contracts().MODELS
    }
    entity_files = {
        route: _exists(Path('10_c1' if route == 'c1' else '20_pipe'))
        for route in ('c1', 'pipe')
    }
    any_entity = any(
        _exists(Path(sub) / f'{model.key}__{route}.step')
        for model in _contracts().MODELS
        for route, sub in (('c1', '10_c1'), ('pipe', '20_pipe'))
    )

    upstream = (design or {}).get('pp_method') or ''
    steps = [
        {
            'id': 'source', 'title': '原始管件',
            'subtitle': Path(source).name if source else f'{part}.stp',
            'done': Path(source).is_file() if source else False,
            'detail': '输入 STEP（gnt管件）',
        },
        {
            'id': 'measure', 'title': '测量 / 型线',
            'subtitle': '1 mm 站位 + 截面轮廓',
            'done': measured.is_file(),
            'detail': ('缓存 %.1f MB' % (measured.stat().st_size / 1048576.0)) if measured.is_file() else '尚未测量',
        },
        {
            'id': 'shaping', 'title': '成型',
            'subtitle': '外径形腔（放样）',
            'done': bool(model_files.get('shaping_cavity')) or entity_files.get('c1'),
            'detail': '上游工艺：' + (upstream or '未登记'),
        },
        {
            'id': 'belling', 'title': '扩口',
            'subtitle': '扩口腔体 / 扩口芯轴',
            'done': bool(model_files.get('belling_cavity') or model_files.get('belling_mandrel')),
            'detail': '按设计决定是否走扩口',
        },
        {
            'id': 'flattening', 'title': '压扁',
            'subtitle': '压扁模型',
            'done': bool(model_files.get('flattening_model')),
            'detail': '按设计决定是否走压扁',
        },
        {
            'id': 'bending', 'title': '压弯',
            'subtitle': '压弯模型',
            'done': bool(model_files.get('bending_model')),
            'detail': '按设计决定是否走压弯',
        },
        {
            'id': 'entity', 'title': '实体化',
            'subtitle': '4 面 Solid + 分型线',
            'done': any_entity,
            'detail': '默认路线：外径形腔 c1，其余 pipe',
        },
    ]
    return steps


def _profile_cache_path(out_root, part):
    return Path(out_root) / '_cache' / f'{_safe_name(part)}_profile.json'


def _profile_for(part, end_treatment, out_root, measured=None):
    """实测型线与壁厚（读测量缓存，结果按测量文件时间戳做小缓存）。"""
    settings = _settings()
    out_root = Path(out_root)
    measured = Path(measured or settings.measured_path(part, end_treatment, out_root))
    cache = _profile_cache_path(out_root, part)
    if cache.is_file() and cache.stat().st_mtime >= measured.stat().st_mtime:
        try:
            return json.loads(cache.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass

    data = json.loads(measured.read_text(encoding='utf-8'))
    sections = data.get('sections_full') or []
    centerline = data.get('center_line_points') or []

    stations = len(sections)
    step = max(1, stations // _PROFILE_MAX_POINTS) if stations else 1
    picked = list(range(0, stations, step))
    if stations and picked and picked[-1] != stations - 1:
        picked.append(stations - 1)

    series = {'s_mm': [], 'perimeter_mm': [], 'eq_diameter_mm': [],
              'wall_mm': [], 'wall_min_mm': [], 'wall_max_mm': [],
              'status': []}
    for index in picked:
        item = sections[index]
        series['s_mm'].append(_round(item.get('cumulative_length')))
        series['perimeter_mm'].append(_round(item.get('perimeter')))
        series['eq_diameter_mm'].append(_round(item.get('equivalent_diameter')))
        series['wall_mm'].append(_round(item.get('wall_thickness')))
        series['wall_min_mm'].append(_round(item.get('wall_thickness_min')))
        series['wall_max_mm'].append(_round(item.get('wall_thickness_max')))
        series['status'].append(str(item.get('measurement_status') or ''))

    step = max(1, len(centerline) // _CENTERLINE_MAX_POINTS) if centerline else 1
    picked_cl = list(range(0, len(centerline), step))
    if centerline and picked_cl and picked_cl[-1] != len(centerline) - 1:
        picked_cl.append(len(centerline) - 1)
    line = [
        [_round(centerline[i][0]), _round(centerline[i][1]), _round(centerline[i][2])]
        for i in picked_cl
    ]

    status_counts = {}
    for item in sections:
        key = str(item.get('measurement_status') or 'unknown')
        status_counts[key] = status_counts.get(key, 0) + 1

    walls = [float(item['wall_thickness']) for item in sections
             if isinstance(item.get('wall_thickness'), (int, float))]
    perimeters = [float(item['perimeter']) for item in sections
                  if isinstance(item.get('perimeter'), (int, float))]

    profile = {
        'success': True,
        'part': part,
        'measured': _file_entry(measured, out_root, f'{_safe_name(part)}_测量.json'),
        'station_count': stations,
        'length_mm': _round(data.get('center_line_length')),
        'bbox': [_round(v) for v in (data.get('bounding_box') or [])],
        'wall': {
            'min_mm': _round(min(walls)) if walls else None,
            'max_mm': _round(max(walls)) if walls else None,
            'median_mm': _round((data.get('wall_thickness_stats') or {}).get('median_mm')),
            'mean_mm': _round((data.get('wall_thickness_stats') or {}).get('mean_mm')),
        },
        'perimeter': {
            'min_mm': _round(min(perimeters)) if perimeters else None,
            'max_mm': _round(max(perimeters)) if perimeters else None,
        },
        'status_counts': status_counts,
        'centerline': line,
        'series': series,
    }
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(profile, ensure_ascii=False), encoding='utf-8')
    except OSError:
        pass
    return profile


def _round(value, digits=4):
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 单件流程

#: 工序中文名（下载文件名用）
_MODEL_OP_LABELS = {
    'shaping': '成型',
    'belling': '扩口',
    'flattening': '压扁',
    'bending': '压弯',
}


def _safe_name(text):
    """文件名安全化：去掉 Windows 非法字符与首尾空白/点。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', str(text or '')).strip(' .')
    return cleaned or 'part'


def _file_entry(path, out_root, download_name=None):
    path = Path(path)
    exists = path.is_file()
    return {
        'path': str(path),
        'rel_path': _rel_to(out_root, path) if exists else None,
        'name': path.name,
        'download_name': download_name or path.name,
        'exists': exists,
        'size': _size_of(path) if exists else None,
        'mtime': _mtime_of(path) if exists else None,
    }


def _model_naming(part, model):
    """`件号_工序_模型` 前缀的一套文件名（原模型 / c1 / pipe）。"""
    prefix = f"{_safe_name(part)}_{model.op_label}_{model.name}"
    return {
        'model': f'{prefix}.stp',
        'c1': f'{prefix}__c1.step',
        'pipe': f'{prefix}__pipe.step',
    }


def _model_params(model, contracts, settings):
    """该模型默认路线实际用到的参数（页面展示用）。"""
    route = contracts.default_route(model.key)
    if route == 'c1':
        return {
            'engine': 'OCP（c2 同一套 C1 外推 / 口径保形）',
            'half_samples': settings.HALF_SAMPLES,
            'smooth_passes': settings.SMOOTH_PASSES,
            'station_step_mm': settings.STATION_STEP_MM,
            'direction_rule': '逐截面 ±极点（对称轴）',
        }
    return {
        'engine': 'FreeCAD 1.1.4 + PipeSolidBridge（FreeCADCmd 子进程）',
        'half_points': settings.PIPE_OPTIONS.get('half_points'),
        'max_sections': settings.PIPE_OPTIONS.get('max_sections'),
        'direction_rule': '自动（对称轴 / 截面长轴 / 弯曲平面）',
        'export_stl': bool(settings.PIPE_OPTIONS.get('export_stl')),
    }


def _defaults_payload(part, end_treatment):
    settings = _settings()
    contracts = _contracts()
    return {
        'measurement': {
            'algorithm': 'A',
            'station_step_mm': 1.0,
            'sparse_step_mm': 25.0,
            'end_treatment': end_treatment,
            'source': str(settings.SRC_PARTS_DIR),
        },
        'c1': {
            'half_samples': settings.HALF_SAMPLES,
            'smooth_passes': settings.SMOOTH_PASSES,
            'station_step_mm': settings.STATION_STEP_MM,
            'contour': '外轮廓（实测截面）',
        },
        'pipe': {
            'direction': 'auto',
            'half_points': settings.PIPE_OPTIONS.get('half_points'),
            'max_sections': settings.PIPE_OPTIONS.get('max_sections'),
            'export_stl': bool(settings.PIPE_OPTIONS.get('export_stl')),
        },
        'routes': {m.key: contracts.default_route(m.key) for m in contracts.MODELS},
        'route_labels': dict(contracts.ROUTE_LABELS),
    }


def _part_results(out_dir):
    """读件级 report.json 的 results，返回 ({(model_key, route): item}, report_path)。"""
    report_path = Path(out_dir) / 'report.json'
    found = {}
    if not report_path.is_file():
        return found, report_path
    try:
        data = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return found, report_path
    for item in data.get('results') or []:
        key = str(item.get('key') or '')
        route = str(item.get('route') or '')
        if key and route:
            found[(key, route)] = item
    return found, report_path


_ROUTE_GROUPS = (
    ('ga', 'GA 遗传算法', '适合复杂长管，搜索全局最优解',
     ('Taper+TP抽+扩口', '普通抽+TP抽+Taper+扩口', '加长Taper+TP抽+扩口')),
    ('enumerate', '暴力枚举', '适合简单短管，精确遍历求解',
     ('仅TP抽', '普通抽+TP抽', '仅扩口', '普通抽+扩口', 'TP抽+扩口',
      '普通抽+Taper+扩口', '普通抽+Taper')),
)


def _route_plan_for(part, design=None, end_treatment=None, out_root=None):
    """默认工艺路线目录（与「工艺参数优化」页同一套）+ 本件推荐值与已登记值。"""
    try:
        from core.pp.optimization import available_pp_methods, recommend_pp_method
    except Exception:  # noqa: BLE001
        return None

    length = 0.0
    max_d = 0.0
    min_d = 0.0
    try:
        settings = _settings()
        contracts = _contracts()
        end_treatment = end_treatment or contracts.end_treatment_for(part)
        out_root = Path(out_root or settings.OUT_ROOT)
        profile = _profile_for(part, end_treatment, out_root)
        length = float(profile.get('length_mm') or 0)
        per = [
            float(value)
            for value in (profile.get('series') or {}).get('perimeter_mm') or []
            if value
        ]
        if per:
            max_d = max(per) / math.pi
            min_d = min(per) / math.pi
    except Exception:  # noqa: BLE001
        pass

    l4 = 0.0
    for row in (design or {}).get('scalars') or []:
        if row.get('key') == 'L4':
            try:
                l4 = float(row.get('value') or 0)
            except (TypeError, ValueError):
                l4 = 0.0

    rec = recommend_pp_method(length, max_d, min_d, l4) or {}
    options = rec.get('all_options') or []
    key_to_label = {item.get('method'): item.get('label') for item in options}
    feasibility = {item.get('label'): bool(item.get('feasible')) for item in options}
    recommended_label = key_to_label.get(rec.get('recommended')) or rec.get('recommended') or ''
    chosen = (design or {}).get('pp_method') or None
    methods = set(available_pp_methods())

    groups = []
    for group_id, title, subtitle, labels in _ROUTE_GROUPS:
        items = []
        for label in labels:
            if label not in methods:
                continue
            items.append({
                'label': label,
                'feasible': feasibility.get(label),
                'recommended': bool(recommended_label) and label == recommended_label,
                'chosen': bool(chosen) and label == chosen,
            })
        groups.append({'id': group_id, 'title': title, 'subtitle': subtitle, 'items': items})

    return {
        'line_length_mm': round(length, 3),
        'd_change_pct': round(float(rec.get('D_change') or 0), 3),
        'max_diameter_mm': round(max_d, 3),
        'min_diameter_mm': round(min_d, 3),
        'recommended_label': recommended_label,
        'reason': rec.get('reason') or '',
        'chosen': chosen,
        'chosen_is_recommended': bool(chosen and recommended_label and chosen == recommended_label),
        'groups': groups,
        'free_combo': ['普通抽', 'TP抽', 'Taper', '扩口'],
        'source': '按本件实测型线计算默认推荐（与「工艺参数优化」页同规则）',
    }


def _part_flow(part, out_root=None):
    """单件全流程视图：输入、默认参数、5 类模型的默认路线与可下载产物。"""
    settings = _settings()
    contracts = _contracts()
    out_root = Path(out_root or settings.OUT_ROOT)
    parts, src_dir = _scan_parts()
    meta = next((p for p in parts if p['name'] == part), None)
    end_treatment = meta['end_treatment'] if meta else contracts.end_treatment_for(part)
    out_dir = out_root / part
    if meta is None and not out_dir.is_dir():
        return None

    measured = Path(settings.measured_path(part, end_treatment, out_root))
    results, report_path = _part_results(out_dir)
    design = _design_for(part)
    try:
        route_plan = _route_plan_for(part, design, end_treatment, out_root)
    except Exception as exc:  # noqa: BLE001
        route_plan = {'error': str(exc)}

    models = []
    for model in contracts.MODELS:
        names = _model_naming(part, model)
        default_route = contracts.default_route(model.key)
        outputs = []
        for route_key, sub in (('c1', '10_c1'), ('pipe', '20_pipe')):
            path = out_dir / sub / f'{model.key}__{route_key}.step'
            if not path.is_file():
                continue
            item = results.get((model.key, route_key)) or {}
            outputs.append(dict(
                _file_entry(path, out_root, names[route_key]),
                route=route_key,
                route_label=contracts.ROUTE_LABELS.get(route_key, route_key),
                default=route_key == default_route,
                status=item.get('status'),
                faces=item.get('faces'),
                solids=item.get('solids'),
                free_edges=item.get('free_edges'),
                parting_edges=item.get('parting_edges'),
                valid=item.get('valid'),
                volume_mm3=item.get('volume_mm3'),
                volume_error_pct=item.get('volume_error_pct'),
                seconds=item.get('seconds'),
            ))
        reference_route = contracts.uses_reference_route(part, model.key)
        route_label = contracts.ROUTE_LABELS.get(default_route, default_route)
        if reference_route:
            route_label = '口径保形（c1 路线，参考件）'
        params = _model_params(model, contracts, settings)
        if reference_route:
            params = dict(params, reference=True, reference_step='本件形腔 STEP（121 保形）')
        models.append({
            'key': model.key,
            'op': model.op,
            'op_label': model.op_label,
            'name': model.name,
            'slug': model.slug,
            'default_route': default_route,
            'route_label': route_label,
            'params': params,
            'original': _file_entry(
                out_dir / '00_models' / f'{model.slug}.stp', out_root, names['model']),
            'outputs': outputs,
        })

    return {
        'success': True,
        'part': part,
        'src_dir': src_dir,
        'out_root': str(out_root),
        'out_dir': str(out_dir),
        'source': meta or {'name': part, 'file': f'{part}.stp', 'path': None},
        'end_treatment': end_treatment,
        'reference': part in contracts.REFERENCE_PARTS,
        'measured': _file_entry(measured, out_root, f'{_safe_name(part)}_测量.json'),
        'defaults': _defaults_payload(part, end_treatment),
        'design': design,
        'design_state': (
            {
                'state': 'registered',
                'design_id': design.get('id'),
                'route': design.get('pp_method'),
                'fitness': design.get('fitness'),
                'message': f"已登记设计 #{design.get('id')}（{design.get('pp_method')}）",
            }
            if design
            else {
                'state': 'missing',
                'message': '未登记工艺设计；可点「补算上游设计」按推荐路线自动生成（不可行时会提示）',
            }
        ),
        'route_plan': route_plan,
        'route_steps': _route_steps(part, meta, end_treatment, design),
        'models': models,
        'report': _file_entry(report_path, out_root, f'{_safe_name(part)}_报告.json'),
        'summary': _file_entry(
            out_root / '_report' / 'summary.md', out_root, '全部件汇总.md'),
    }


@entity_bp.route('/status', methods=['GET'])
def entity_status():
    try:
        settings = _settings()
        contracts = _contracts()
        parts, src_dir = _scan_parts()
    except Exception as exc:
        return _error(f'实体化模块不可用：{exc}', 500)

    with _JOBS_LOCK:
        active = _active_job_locked()
        running = active is not None
        job_id = active['id'] if active else None

    return jsonify({
        'success': True,
        'running': running,
        'job_id': job_id,
        'parts': [p['name'] for p in parts],
        'models': _models_payload(),
        'routes': _routes_payload(),
        'default_routes': _default_routes_payload(),
        'src_dir': src_dir,
        'out_root': str(settings.OUT_ROOT),
        'web_port': settings.WEB_PORT,
        'orchestrator_ready': _orchestrator_path().is_file(),
        'route_labels': dict(contracts.ROUTE_LABELS),
        'reference_parts': list(contracts.REFERENCE_PARTS),
    })


@entity_bp.route('/parts', methods=['GET'])
def entity_parts():
    try:
        settings = _settings()
        parts, src_dir = _scan_parts()
    except Exception as exc:
        return _error(f'扫描原始管件失败：{exc}', 500)
    return jsonify({
        'success': True,
        'parts': parts,
        'src_dir': src_dir,
        'out_root': str(settings.OUT_ROOT),
    })


@entity_bp.route('/parts/<part>', methods=['GET'])
def entity_part_flow(part):
    """单件全流程：默认参数、5 类模型的默认路线、可下载产物。"""
    part = (part or '').strip()
    if not part:
        return _error('缺少管件名称', 404)
    try:
        settings = _settings()
    except Exception as exc:
        return _error(f'实体化模块不可用：{exc}', 500)
    try:
        payload = _part_flow(part, settings.OUT_ROOT)
    except Exception as exc:
        return _error(f'读取管件流程失败：{exc}', 500)
    if payload is None:
        return _error(f'管件不存在：{part}', 404)
    return jsonify(payload)


@entity_bp.route('/parts/<part>/profile', methods=['GET'])
def entity_part_profile(part):
    """单件实测型线 / 壁厚曲线（供页面画图）。"""
    part = (part or '').strip()
    if not part:
        return _error('缺少管件名', 404)
    try:
        settings = _settings()
        contracts = _contracts()
        parts, _src = _scan_parts()
        meta = next((item for item in parts if item['name'] == part), None)
        end_treatment = meta['end_treatment'] if meta else contracts.end_treatment_for(part)
        out_root = Path(settings.OUT_ROOT)
        measured = Path(settings.measured_path(part, end_treatment, out_root))
        if not measured.is_file():
            return _error(f'未找到 {part} 的测量缓存（先跑一次测量）', 404)
        return jsonify(_profile_for(part, end_treatment, out_root, measured))
    except Exception as exc:  # noqa: BLE001
        return _error(f'读取型线失败：{exc}', 500)


@entity_bp.route('/parts/<part>/design', methods=['POST'])
def entity_part_design(part):
    """按推荐路线补算该件的上游工艺设计（幂等：已登记直接返回，只补缺）。"""
    part = (part or '').strip()
    if not part:
        return _error('缺少管件名', 404)
    try:
        parts, _src = _scan_parts()
    except Exception as exc:  # noqa: BLE001
        return _error(f'扫描管件失败：{exc}', 500)
    if part not in [item['name'] for item in parts]:
        return _error(f'未知管件：{part}', 404)
    data = request.get_json(silent=True) or {}
    try:
        design_gen = _design_gen()
    except Exception as exc:  # noqa: BLE001
        return _error(f'补算模块不可用：{type(exc).__name__}: {exc}', 500)
    try:
        result = design_gen.create_default_design(
            part,
            _settings().OUT_ROOT,
            method=(str(data.get('method')).strip() or None) if data.get('method') else None,
            force=bool(data.get('force')),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(f'补算设计失败：{type(exc).__name__}: {exc}', 500)
    payload = {key: value for key, value in result.items() if key != 'best'}
    return jsonify({'success': True, 'part': part, **payload})


@entity_bp.route('/plan', methods=['GET'])
def entity_plan():
    try:
        contracts = _contracts()
        parts, _src_dir = _scan_parts()
    except Exception as exc:
        return _error(f'生成计划失败：{exc}', 500)
    part_names = [p['name'] for p in parts]
    models = list(contracts.MODEL_KEYS)
    raw_routes = (request.args.get('routes') or '').strip()
    try:
        requested = [item.strip() for item in raw_routes.replace('，', ',').split(',') if item.strip()]
        routes = contracts.normalize_routes(requested) if requested else None
    except ValueError as exc:
        return _error(str(exc), 400)
    units = [
        {'part': part, 'key': key, 'route': route}
        for part in part_names
        for key in models
        for route in (routes or (contracts.default_route(key),))
    ]
    return jsonify({
        'success': True,
        'parts': part_names,
        'models': _models_payload(),
        'routes': _routes_payload(),
        'default_routes': _default_routes_payload(),
        'explicit_routes': list(routes) if routes else None,
        'units': units,
        'count': len(units),
    })


# ---------------------------------------------------------------- 路由：运行


@entity_bp.route('/run', methods=['POST'])
def entity_run():
    data = request.get_json(silent=True)
    if data is None:
        return _error(
            '请求体必须是 JSON：{"parts": [...], "models": [...], '
            '"routes": [...], "force": false}')
    if not isinstance(data, dict):
        return _error('请求体必须是 JSON 对象')
    try:
        contracts = _contracts()
        scanned, _src_dir = _scan_parts()
    except Exception as exc:
        return _error(f'实体化模块不可用：{exc}', 500)

    available_parts = [p['name'] for p in scanned]
    raw_parts = data.get('parts')
    if raw_parts is None:
        selected_parts = list(available_parts)
    else:
        if not isinstance(raw_parts, (list, tuple)):
            return _error('parts 必须是管件名称数组')
        selected_parts = [str(p).strip() for p in raw_parts if str(p).strip()]
        if not selected_parts:
            # 空数组视同缺省：跑全部管件（与 CLI 语义一致）
            selected_parts = list(available_parts)
    if not selected_parts:
        return _error('没有可运行的管件：源目录为空或不存在')
    unknown_parts = [p for p in selected_parts if p not in available_parts]
    if unknown_parts:
        return _error(f'未知管件：{", ".join(unknown_parts)}（可选：{", ".join(available_parts)}）')

    all_models = list(contracts.MODEL_KEYS)
    raw_models = data.get('models')
    if raw_models is None:
        selected_models = list(all_models)
    else:
        if not isinstance(raw_models, (list, tuple)):
            return _error('models 必须是模型名称数组')
        selected_models = [str(m).strip() for m in raw_models if str(m).strip()]
        if not selected_models:
            # 空数组视同缺省：跑全部模型（与 CLI 语义一致）
            selected_models = list(all_models)
    unknown_models = [m for m in selected_models if m not in all_models]
    if unknown_models:
        return _error(f'未知模型：{", ".join(unknown_models)}（可选：{", ".join(all_models)}）')

    all_routes = list(contracts.ROUTES)
    raw_routes = data.get('routes')
    if raw_routes is None:
        selected_routes = None  # 按模型默认：外径形腔 c1、其余 pipe
    else:
        if not isinstance(raw_routes, (list, tuple)):
            return _error('routes 必须是路线名称数组（省略则按模型默认路线）')
        selected_routes = [str(r).strip() for r in raw_routes if str(r).strip()]
        if not selected_routes:
            selected_routes = None
    if selected_routes:
        unknown_routes = [r for r in selected_routes if r not in all_routes]
        if unknown_routes:
            return _error(f'未知路线：{", ".join(unknown_routes)}（可选：{", ".join(all_routes)}）')

    if not _orchestrator_path().is_file():
        return _error(
            'orchestrator 尚未就绪：core/entity/orchestrator.py 不存在（S7 并行开发中）', 503)
    try:
        orchestrator = _import_orchestrator()
    except Exception as exc:
        return _error(f'orchestrator 导入失败：{type(exc).__name__}: {exc}', 503)
    if not (callable(getattr(orchestrator, 'run', None))
            or callable(getattr(orchestrator, 'run_part', None))):
        return _error('orchestrator 未提供 run(ctx) 或 run_part(ctx, part)', 503)

    force = bool(data.get('force'))
    ensure_design = bool(data.get('ensure_design', True))
    with _JOBS_LOCK:
        active = _active_job_locked()
        if active:
            return _error(f'已有流水线任务在运行（{active["id"]}），请先停止或等待完成', 409)
        job = _new_job(selected_parts, selected_models, selected_routes, force, ensure_design)
        _JOBS[job['id']] = job
        _prune_jobs_locked()

    thread = threading.Thread(
        target=_run_job, args=(job['id'],), name=f'entity-{job["id"]}', daemon=True)
    job['_thread'] = thread
    thread.start()
    cells = sum(
        1
        for _part in selected_parts
        for key in selected_models
        for _route in (selected_routes or (contracts.default_route(key),))
    )
    _append_log(job, f'任务已创建：{len(selected_parts)} 件 × '
                     f'{len(selected_models)} 模型 × '
                     f'{"默认路线（外径形腔 c1 / 其余 pipe）" if not selected_routes else ",".join(selected_routes)}'
                     f' = {cells} 格（force={force}，补算上游设计={ensure_design}）')
    with _JOBS_LOCK:
        payload = _job_summary(job)
    return jsonify({'success': True, 'job_id': job['id'], 'job': payload})


@entity_bp.route('/stop', methods=['POST'])
def entity_stop():
    with _JOBS_LOCK:
        active = _active_job_locked()
        if not active:
            return _error('当前没有运行中的流水线任务', 409)
        job_id = active['id']
        active['stop_requested'] = True
        active['_stop_event'].set()
        _append_log(active, '[stop] 已置停止标志：orchestrator 会在当前单元结束后的安全检查点退出')

    # 尽量通知 orchestrator 自己的停止钩子（有就调，没有/签名不符就忽略）。
    try:
        orchestrator = _import_orchestrator()
        for name in ('request_stop', 'request_cancel', 'cancel', 'stop'):
            hook = getattr(orchestrator, name, None)
            if callable(hook):
                try:
                    hook()
                except TypeError:
                    pass
                except Exception:
                    pass
    except Exception:
        pass

    return jsonify({
        'success': True,
        'job_id': job_id,
        'message': '已请求停止：orchestrator 会在当前「件 × 模型 × 路线」单元结束后的安全检查点退出，'
                   '已完成的单元保留；几何调用本身不可中断（单件测量最长约 6 分钟）。',
    })


# ---------------------------------------------------------------- 路由：任务查询


@entity_bp.route('/jobs', methods=['GET'])
def entity_jobs():
    limit = request.args.get('limit', type=int) or _MAX_JOBS
    limit = max(1, min(limit, _MAX_JOBS))
    with _JOBS_LOCK:
        summaries = [_job_summary(job) for job in _JOBS.values()]
        active = _active_job_locked()
        active_id = active['id'] if active else None
    summaries.sort(key=lambda j: j.get('created') or '', reverse=True)
    return jsonify({
        'success': True,
        'jobs': summaries[:limit],
        'active_job_id': active_id,
        'count': len(summaries),
    })


@entity_bp.route('/jobs/<job_id>', methods=['GET'])
def entity_job_detail(job_id):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return _error(f'任务不存在：{job_id}', 404)
        try:
            _collect_if_needed_locked(job)
        except Exception as exc:
            job['error'] = job.get('error') or f'读取进度失败：{exc}'
        payload = _job_detail(job)
    return jsonify({'success': True, 'job': payload})


@entity_bp.route('/jobs/<job_id>/files', methods=['GET'])
def entity_job_files(job_id):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return _error(f'任务不存在：{job_id}', 404)
        parts = list(job['parts'])
        out_root = job['out_root']

    root = Path(out_root)
    files = []
    for part in parts:
        base = root / part
        if not base.is_dir():
            continue
        try:
            candidates = sorted(base.rglob('*'))
        except OSError:
            continue
        for file_path in candidates:
            if not file_path.is_file():
                continue
            if file_path.suffix.lower() not in _DOWNLOAD_SUFFIXES:
                continue
            rel_path = _rel_to(out_root, file_path)
            if not rel_path:
                continue
            try:
                relative_parts = file_path.relative_to(base).parts
            except ValueError:
                relative_parts = ()
            if relative_parts and relative_parts[0] == '00_models':
                kind = 'model'
            elif relative_parts and relative_parts[0] == '10_c1':
                kind = 'c1'
            elif relative_parts and relative_parts[0] == '20_pipe':
                kind = 'pipe'
            elif relative_parts and relative_parts[0] == 'logs':
                kind = 'log'
            else:
                kind = 'report'
            files.append({
                'part': part,
                'name': file_path.name,
                'rel_path': rel_path,
                'size': _size_of(file_path),
                'mtime': _mtime_of(file_path),
                'kind': kind,
            })
            if len(files) >= 2000:
                break
        if len(files) >= 2000:
            break
    return jsonify({'success': True, 'job_id': job_id, 'files': files, 'count': len(files)})


def _friendly_download_name(resolved, out_root):
    """按 `件号_工序_模型__路线.step` 规则生成下载名；不认识的保持原名。"""
    try:
        rel_parts = resolved.relative_to(Path(out_root)).parts
    except (OSError, ValueError):
        return resolved.name
    if not rel_parts:
        return resolved.name
    part = _safe_name(rel_parts[0])
    try:
        contracts = _contracts()
    except Exception:
        return resolved.name
    if len(rel_parts) >= 3:
        sub, filename = rel_parts[-2], rel_parts[-1]
        stem = Path(filename).stem
        if sub in ('10_c1', '20_pipe'):
            route = 'c1' if sub == '10_c1' else 'pipe'
            key = stem.rsplit('__', 1)[0]
            for model in contracts.MODELS:
                if model.key == key:
                    return f'{part}_{model.op_label}_{model.name}__{route}{resolved.suffix}'
        if sub == '00_models':
            for model in contracts.MODELS:
                if model.slug == stem:
                    return f'{part}_{model.op_label}_{model.name}{resolved.suffix}'
    if len(rel_parts) == 2 and rel_parts[-1].startswith('report'):
        return f'{part}_报告{resolved.suffix}'
    return resolved.name


# ---------------------------------------------------------------- 路由：下载


@entity_bp.route('/download', methods=['GET'])
def entity_download():
    rel_path = (request.args.get('path') or request.args.get('file') or '').strip()
    if not rel_path:
        return _error('缺少 path 参数（相对 out_root 的路径）')
    try:
        settings = _settings()
        out_root = Path(settings.OUT_ROOT).resolve()
    except Exception as exc:
        return _error(f'读取输出目录失败：{exc}', 500)

    candidate = Path(rel_path)
    if candidate.is_absolute() or candidate.drive:
        return _error('path 必须是相对 out_root 的路径')
    try:
        resolved = (out_root / candidate).resolve()
        resolved.relative_to(out_root)
    except (OSError, ValueError):
        return _error('path 越界：只允许下载 out_root 内的文件', 403)

    if not resolved.is_file():
        return _error(f'文件不存在：{rel_path}', 404)
    if resolved.suffix.lower() not in _DOWNLOAD_SUFFIXES:
        return _error(f'不允许下载该类型文件：{resolved.suffix or "(无后缀)"}', 403)

    download_name = (request.args.get('name') or '').strip()
    if not download_name:
        download_name = _friendly_download_name(resolved, out_root)
    return send_file(
        str(resolved),
        as_attachment=True,
        download_name=download_name,
        mimetype='application/octet-stream',
    )
