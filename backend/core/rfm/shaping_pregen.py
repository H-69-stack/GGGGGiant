"""硬模成型自适应后台预生成调度器。

资源调度原则：
- 当存在进行中的本地 CPU 管件测量（``local_ocp``）时，预生成任务保持在 ``queued`` 状态
  等待测量结束，避免与测量进程池争抢 8 物理核与 16 GB 内存；一旦 CPU 测量完成立刻全速唤醒。
- 当测量使用 GPU（``local_gpu`` / ``cloud_gpu``）时，不占用 CPU 测量门禁，预生成立即并发启动。
- 按内容 SHA-256（含原文件 ↔ canonical 别名）自动去重：批量测量多算法仅预生成 1 次。
- 前台点击「生成外径型腔与芯轴」若命中正在排队或运行中的任务，自动提权并等待其完成（不重算）。
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Optional

from core.rfm import shaping_cache
from core.rfm.shaping_parallel import build_shaping_pair

logger = logging.getLogger(__name__)

_COND = threading.Condition(threading.RLock())
_CPU_MEASURE_COUNT = 0
_QUEUE: deque[str] = deque()
_TASKS_BY_KEY: dict[str, dict[str, Any]] = {}
_WORKER_THREAD: Optional[threading.Thread] = None
_DEFAULT_MODE = ("ab", "three", 45.0)
_STAGING_DIR: Optional[str] = None
_KEEP_FINISHED = 40


def _staging_root() -> str:
    global _STAGING_DIR
    if not _STAGING_DIR or not os.path.isdir(_STAGING_DIR):
        _STAGING_DIR = os.path.join(shaping_cache.cache_root(), ".staging")
        os.makedirs(_STAGING_DIR, exist_ok=True)
    return _STAGING_DIR


def is_auto_pregen_enabled(*, app_testing: bool = False) -> bool:
    """判断是否启用导入自动后台预生成。

    默认生产/开发开启；pytest ``TESTING=True`` 时除非显式设置 ``GTAPP_SHAPING_PREGEN=1``，
    否则自动关闭，避免干扰既有上传单元测试。
    """
    raw = os.environ.get("GTAPP_SHAPING_PREGEN", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return not bool(app_testing)


def begin_cpu_measurement() -> None:
    """标记一个本地 CPU（local_ocp）管件测量开始（可嵌套计数）。"""
    global _CPU_MEASURE_COUNT
    with _COND:
        _CPU_MEASURE_COUNT += 1


def end_cpu_measurement() -> None:
    """标记一个本地 CPU 管件测量结束；归零时立刻唤醒后台预生成调度器。"""
    global _CPU_MEASURE_COUNT
    with _COND:
        if _CPU_MEASURE_COUNT > 0:
            _CPU_MEASURE_COUNT -= 1
        if _CPU_MEASURE_COUNT == 0:
            _COND.notify_all()


def cpu_measurement_active() -> bool:
    with _COND:
        return _CPU_MEASURE_COUNT > 0


@contextmanager
def cpu_measurement_guard(is_cpu: bool):
    if is_cpu:
        begin_cpu_measurement()
    try:
        yield
    finally:
        if is_cpu:
            end_cpu_measurement()


def _task_public(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": task.get("status", "none"),
        "progress": int(task.get("progress") or 0),
        "message": str(task.get("message") or ""),
        "elapsed_seconds": task.get("elapsed_seconds"),
        "error": task.get("error"),
        "cache_key": task.get("cache_key"),
        "part_label": task.get("part_label") or "",
        "trigger": task.get("trigger") or "",
        "urgent": bool(task.get("urgent")),
    }


def _ensure_worker_started() -> None:
    global _WORKER_THREAD
    with _COND:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return
        _WORKER_THREAD = threading.Thread(
            target=_scheduler_loop,
            name="rfm-shaping-pregen",
            daemon=True,
        )
        _WORKER_THREAD.start()


def _pick_next_task_unlocked() -> Optional[dict[str, Any]]:
    if not _QUEUE:
        return None
    # 前台急需（urgent=True）可无视 CPU 测量门禁并插队先跑
    for key in list(_QUEUE):
        task = _TASKS_BY_KEY.get(key)
        if task is None or task.get("status") != "queued":
            _QUEUE.remove(key)
            continue
        if task.get("urgent"):
            _QUEUE.remove(key)
            return task
    if _CPU_MEASURE_COUNT > 0:
        return None
    while _QUEUE:
        key = _QUEUE.popleft()
        task = _TASKS_BY_KEY.get(key)
        if task is not None and task.get("status") == "queued":
            return task
    return None


def _prune_finished_unlocked() -> None:
    finished = [
        (task.get("finished_at") or 0.0, key)
        for key, task in _TASKS_BY_KEY.items()
        if task.get("status") in ("ready", "error")
    ]
    if len(finished) <= _KEEP_FINISHED:
        return
    finished.sort()
    for _ts, key in finished[: len(finished) - _KEEP_FINISHED]:
        _TASKS_BY_KEY.pop(key, None)


def _scheduler_loop() -> None:
    while True:
        with _COND:
            task = _pick_next_task_unlocked()
            if task is None:
                _COND.wait(timeout=5.0)
                continue
            task["status"] = "running"
            task["progress"] = 2
            task["message"] = "正在启动成型并行预生成…"
            staged_path = task["staged_path"]
            primary_hash = task["primary_hash"]
            mode, topo, angle = task["mode"], task["topo"], task["angle"]
            force = bool(task.get("force"))
            alias_hashes = list(task.get("alias_hashes") or ())
            done_event = task["done_event"]
            cache_key = task["cache_key"]
            part_label = task.get("part_label") or ""

        started = time.perf_counter()
        try:
            # 运行前再次确认磁盘是否已有缓存（防止并发/外部刚写完）
            if not force:
                ok, _k, meta = shaping_cache.has_cache_by_hash(
                    primary_hash,
                    parting_mode=mode,
                    parting_topology=topo,
                    parting_angle=angle,
                )
                if ok and meta is not None:
                    with _COND:
                        task["status"] = "ready"
                        task["progress"] = 100
                        task["elapsed_seconds"] = float(meta.get("elapsed_seconds") or 0.0)
                        task["message"] = "成型缓存已就绪"
                        task["error"] = None
                        task["finished_at"] = time.time()
                        done_event.set()
                    continue

            def on_progress(pct: int, msg: str) -> None:
                with _COND:
                    if task.get("status") == "running":
                        task["progress"] = max(int(task.get("progress") or 0), min(99, int(pct)))
                        task["message"] = str(msg or "")

            result = build_shaping_pair(
                staged_path,
                parting_mode=mode,
                parting_topology=topo,
                parting_angle=angle,
                include_preview=True,
                progress_cb=on_progress,
            )
            shaping_cache.save_cache(
                staged_path,
                result,
                parting_mode=mode,
                parting_topology=topo,
                parting_angle=angle,
                file_sha256=primary_hash,
                extra_alias_hashes=alias_hashes,
            )
            elapsed = round(time.perf_counter() - started, 2)
            with _COND:
                task["status"] = "ready"
                task["progress"] = 100
                task["elapsed_seconds"] = elapsed
                task["message"] = f"成型缓存已就绪（{elapsed:.1f}s）"
                task["error"] = None
                task["finished_at"] = time.time()
                _prune_finished_unlocked()
                done_event.set()
            logger.info("[shaping_pregen] 完成 %s (%s) 用时 %.2fs", part_label or cache_key[:12], cache_key[:12], elapsed)
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time.perf_counter() - started, 2)
            with _COND:
                task["status"] = "error"
                task["progress"] = 0
                task["elapsed_seconds"] = elapsed
                task["error"] = str(exc)
                task["message"] = f"后台预生成失败：{exc}"
                task["finished_at"] = time.time()
                _prune_finished_unlocked()
                done_event.set()
            logger.warning("[shaping_pregen] 失败 %s: %s", part_label or cache_key[:12], exc)
        finally:
            try:
                if staged_path and os.path.isfile(staged_path) and os.path.dirname(staged_path) == _staging_root():
                    os.remove(staged_path)
            except OSError:
                pass


def _copy_to_staging(step_path: str, cache_key: str) -> str:
    ext = os.path.splitext(step_path)[1].lower()
    if ext not in (".stp", ".step"):
        ext = ".step"
    dst = os.path.join(_staging_root(), f"{cache_key}_{uuid.uuid4().hex[:8]}{ext}")
    shutil.copy2(step_path, dst)
    return dst


def bind_canonical_step(raw_step_path: str, canonical_step_path: str) -> tuple[str, str]:
    """将原始上传 STEP 与规范化/持久保存副本绑定为同一成型缓存别名。"""
    if not raw_step_path or not canonical_step_path:
        return "", ""
    if not os.path.isfile(raw_step_path) or not os.path.isfile(canonical_step_path):
        return "", ""
    try:
        alias_hash, primary_hash = shaping_cache.register_path_alias(canonical_step_path, raw_step_path)
        if alias_hash:
            with _COND:
                for task in _TASKS_BY_KEY.values():
                    if task.get("primary_hash") == shaping_cache.resolve_primary_hash(primary_hash):
                        aliases = task.setdefault("alias_hashes", set())
                        aliases.add(alias_hash)
        return alias_hash, primary_hash
    except Exception as exc:  # noqa: BLE001
        logger.debug("[shaping_pregen] 绑定别名失败：%s", exc)
        return "", ""


def submit_pregen(
    step_path: str,
    *,
    part_label: str = "",
    trigger: str = "upload",
    force: bool = False,
    urgent: bool = False,
    parting_mode: str = _DEFAULT_MODE[0],
    parting_topology: str = _DEFAULT_MODE[1],
    parting_angle: float = _DEFAULT_MODE[2],
    extra_alias_hashes: tuple[str, ...] = (),
) -> dict[str, Any]:
    """提交一个成型后台预生成任务（按内容哈希去重，自动感知 CPU 测量门禁）。"""
    if not step_path or not os.path.isfile(step_path):
        return {"status": "unavailable", "progress": 0, "message": "未找到有效 STEP 文件"}
    ext = os.path.splitext(step_path)[1].lower()
    if ext not in (".stp", ".step"):
        try:
            with open(step_path, "rb") as fh:
                if b"ISO-10303-21" not in fh.read(128):
                    return {"status": "unavailable", "progress": 0, "message": "非 STEP 格式，跳过成型预生成"}
        except OSError:
            return {"status": "unavailable", "progress": 0, "message": "无法读取源 STEP 文件"}

    file_hash = shaping_cache.sha256_file(step_path)
    primary_hash = shaping_cache.resolve_primary_hash(file_hash)
    cache_key = shaping_cache.make_cache_key(
        primary_hash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
    )

    if not force:
        ok, _k, meta = shaping_cache.has_cache_by_hash(
            primary_hash,
            parting_mode=parting_mode,
            parting_topology=parting_topology,
            parting_angle=parting_angle,
        )
        if ok and meta is not None:
            return {
                "status": "ready",
                "progress": 100,
                "message": f"成型缓存已就绪（点击生成可秒出）",
                "elapsed_seconds": float(meta.get("elapsed_seconds") or 0.0),
                "cache_key": cache_key,
                "part_label": part_label,
            }

    with _COND:
        existing = _TASKS_BY_KEY.get(cache_key)
        if existing is not None and existing.get("status") in ("queued", "running"):
            if extra_alias_hashes:
                existing.setdefault("alias_hashes", set()).update(h for h in extra_alias_hashes if h)
            if urgent and not existing.get("urgent"):
                existing["urgent"] = True
                _COND.notify_all()
            return _task_public(existing)

        staged = _copy_to_staging(step_path, cache_key)
        waiting_cpu = _CPU_MEASURE_COUNT > 0 and not urgent
        task: dict[str, Any] = {
            "cache_key": cache_key,
            "primary_hash": primary_hash,
            "mode": str(parting_mode).lower(),
            "topo": str(parting_topology).lower(),
            "angle": float(parting_angle),
            "staged_path": staged,
            "part_label": str(part_label or os.path.splitext(os.path.basename(step_path))[0]),
            "trigger": str(trigger),
            "force": bool(force),
            "urgent": bool(urgent),
            "alias_hashes": set(h for h in extra_alias_hashes if h),
            "status": "queued",
            "progress": 0,
            "message": "已排队，等待 CPU 测量完成后自动预生成…" if waiting_cpu else "已加入后台预生成队列…",
            "elapsed_seconds": None,
            "error": None,
            "done_event": threading.Event(),
            "finished_at": None,
        }
        _TASKS_BY_KEY[cache_key] = task
        _QUEUE.append(cache_key)
        _ensure_worker_started()
        _COND.notify_all()
        return _task_public(task)


def get_status_for_step(
    step_path: str,
    *,
    parting_mode: str = _DEFAULT_MODE[0],
    parting_topology: str = _DEFAULT_MODE[1],
    parting_angle: float = _DEFAULT_MODE[2],
) -> dict[str, Any]:
    """查询指定 STEP 当前成型预生成状态或磁盘缓存状态。"""
    if not step_path or not os.path.isfile(step_path):
        return {"status": "unavailable", "progress": 0, "message": "未关联有效 STEP 文件"}
    file_hash = shaping_cache.sha256_file(step_path)
    primary_hash = shaping_cache.resolve_primary_hash(file_hash)
    cache_key = shaping_cache.make_cache_key(
        primary_hash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
    )
    with _COND:
        task = _TASKS_BY_KEY.get(cache_key)
        if task is not None and task.get("status") in ("queued", "running"):
            info = _task_public(task)
            if info["status"] == "queued" and _CPU_MEASURE_COUNT > 0 and not info.get("urgent"):
                info["message"] = "已排队，等待 CPU 测量完成后自动预生成…"
            return info

    ok, _k, meta = shaping_cache.has_cache_by_hash(
        primary_hash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
    )
    if ok and meta is not None:
        return {
            "status": "ready",
            "progress": 100,
            "message": "成型缓存已就绪（点击生成可秒出）",
            "elapsed_seconds": float(meta.get("elapsed_seconds") or 0.0),
            "cache_key": cache_key,
        }

    with _COND:
        task = _TASKS_BY_KEY.get(cache_key)
        if task is not None and task.get("status") == "error":
            return _task_public(task)

    return {
        "status": "none",
        "progress": 0,
        "message": "尚未缓存（首次生成后自动持久化复用）",
        "cache_key": cache_key,
    }


def acquire_shaping_result(
    step_path: str,
    *,
    parting_mode: str = _DEFAULT_MODE[0],
    parting_topology: str = _DEFAULT_MODE[1],
    parting_angle: float = _DEFAULT_MODE[2],
    force: bool = False,
    part_label: str = "",
) -> tuple[dict[str, Any], bool]:
    """获取成型外径型腔与成型芯轴结果（优先命中缓存 → 附着等待后台任务 → 立即多进程计算并落盘）。

    返回 ``(result_dict, cache_hit)``。
    """
    file_hash = shaping_cache.sha256_file(step_path)
    primary_hash = shaping_cache.resolve_primary_hash(file_hash)
    cache_key = shaping_cache.make_cache_key(
        primary_hash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
    )

    if not force:
        cached = shaping_cache.load_cache(
            step_path,
            parting_mode=parting_mode,
            parting_topology=parting_topology,
            parting_angle=parting_angle,
            file_sha256=primary_hash,
        )
        if cached is not None:
            return cached, True

        # 若后台已有同哈希任务正在排队/运行：立即提权并等待，避免重复算两遍
        wait_task = None
        with _COND:
            existing = _TASKS_BY_KEY.get(cache_key)
            if existing is not None and existing.get("status") in ("queued", "running"):
                existing["urgent"] = True
                wait_task = existing
                _COND.notify_all()
        if wait_task is not None:
            wait_task["done_event"].wait()
            if wait_task.get("status") == "ready":
                cached_after = shaping_cache.load_cache(
                    step_path,
                    parting_mode=parting_mode,
                    parting_topology=parting_topology,
                    parting_angle=parting_angle,
                    file_sha256=primary_hash,
                )
                if cached_after is not None:
                    return cached_after, True
            elif wait_task.get("error"):
                raise RuntimeError(str(wait_task["error"]))

    result = build_shaping_pair(
        step_path,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        include_preview=True,
    )
    shaping_cache.save_cache(
        step_path,
        result,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        file_sha256=primary_hash,
    )
    return result, False
