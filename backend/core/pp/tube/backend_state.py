# -*- coding: utf-8 -*-
"""三态计算后端（local_ocp / local_gpu / cloud_gpu）的运行时状态机。

规则（与 SPEC.md 一致）：
- 单次调用显式传参 ``compute_backend`` 优先级最高；旧参数 ``use_gpu`` 作为兼容
  覆盖（True -> cloud_gpu，False -> local_ocp）同样属于单次调用覆盖。
- 其次读取运行时文件 ``DATA_DIR/gpu_tube_runtime.json``（前端切换即时写入）；
  旧格式仅含 ``enabled`` 布尔时迁移写回新结构：
  ``enabled=true -> cloud_gpu``，``false -> local_ocp``。
- 再次环境变量 ``GTAPP_COMPUTE_BACKEND``；兼容旧 ``GTAPP_GPU_TUBE=0/1``
  与 ``GTAPP_GPU_TUBE_URL``（显式设置的旧环境变量按旧语义映射到 cloud_gpu）。
- 无任何配置时自动默认：探测 local_gpu，可用则 local_gpu，否则 local_ocp
  （不自动选 cloud_gpu，本地图纸默认不出网）。
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from typing import Optional

logger = logging.getLogger(__name__)

COMPUTE_BACKENDS = ("local_ocp", "cloud_gpu", "local_gpu")
_ENV_BACKEND = "GTAPP_COMPUTE_BACKEND"


def normalize_compute_backend(value, *, strict: bool = True) -> Optional[str]:
    """Normalize a backend name; returns None for empty when ``strict`` is False."""
    if value is None:
        if strict:
            raise ValueError("compute_backend 不能为空")
        return None
    text = str(value).strip().lower()
    if not text:
        if strict:
            raise ValueError("compute_backend 不能为空")
        return None
    aliases = {
        "ocp": "local_ocp",
        "cpu": "local_ocp",
        "local": "local_ocp",
        "local_ocp": "local_ocp",
        "local_gpu": "local_gpu",
        "localgpu": "local_gpu",
        "cloud_gpu": "cloud_gpu",
        "cloud": "cloud_gpu",
        "gpu": "cloud_gpu",
        "gpu_service": "cloud_gpu",
    }
    if text not in aliases:
        raise ValueError(
            f"未知计算后端：{value!r}（可选 local_ocp / local_gpu / cloud_gpu）"
        )
    return aliases[text]


def _backend_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def runtime_state_path() -> str:
    override = (os.environ.get("GTAPP_GPU_TUBE_STATE_FILE") or "").strip()
    if override:
        return os.path.abspath(override)
    data_override = (os.environ.get("GTAPP_DATA_DIR") or "").strip()
    if data_override:
        return os.path.join(os.path.abspath(data_override), "gpu_tube_runtime.json")
    try:
        from config import DATA_DIR
        return os.path.join(DATA_DIR, "gpu_tube_runtime.json")
    except Exception:  # noqa: BLE001
        return os.path.join(_backend_dir(), "data", "gpu_tube_runtime.json")


def _write_json_atomic(path: str, payload: dict) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def write_runtime_state(
    backend: str,
    *,
    strict_fallback: Optional[bool] = None,
    updated_at: Optional[str] = None,
) -> str:
    """Persist selected backend (keeps legacy ``enabled`` in sync)."""
    name = normalize_compute_backend(backend)
    path = runtime_state_path()
    existing = _read_runtime_raw(path) or {}
    if strict_fallback is None:
        strict_fallback = bool(existing.get("strict_fallback", False))
    payload = {
        "backend": name,
        "enabled": name != "local_ocp",
        "strict_fallback": bool(strict_fallback),
        "updated_at": updated_at or time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _write_json_atomic(path, payload)
    return path


def _read_runtime_raw(path: str) -> Optional[dict]:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict):
            return data
        logger.warning("GPU 运行时配置文件不是 JSON 对象，已忽略：%s", path)
    except Exception as exc:  # noqa: BLE001 - 损坏文件不阻断主流程
        logger.warning("读取 GPU 运行时配置失败（将回退环境变量/默认）：%s", exc)
    return None


def read_runtime_state(*, migrate: bool = True) -> Optional[dict]:
    """Return normalized runtime state ``{backend, enabled, strict_fallback, source}``.

    Old-format files (only ``enabled`` boolean) are migrated and written back
    on first read: ``enabled=true -> cloud_gpu``, ``false -> local_ocp``.
    """
    path = runtime_state_path()
    data = _read_runtime_raw(path)
    if data is None:
        return None
    raw_backend = data.get("backend")
    raw_enabled = data.get("enabled")
    legacy_format = not raw_backend or not isinstance(raw_backend, str)
    backend = None
    if not legacy_format:
        try:
            backend = normalize_compute_backend(raw_backend)
        except ValueError:
            logger.warning("GPU 运行时配置 backend 非法（%r），已忽略", raw_backend)
            legacy_format = True
    if legacy_format:
        enabled = bool(raw_enabled) if isinstance(raw_enabled, bool) else False
        backend = "cloud_gpu" if enabled else "local_ocp"
        if migrate:
            try:
                write_runtime_state(
                    backend,
                    strict_fallback=bool(data.get("strict_fallback", False)),
                    updated_at=str(data.get("updated_at") or "") or None,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("迁移旧 GPU 运行时配置失败（继续使用内存值）：%s", exc)
    strict_fallback = bool(data.get("strict_fallback", False))
    # enabled 字段以 backend 为准，保证两套字段永不自相矛盾。
    return {
        "backend": backend,
        "enabled": backend != "local_ocp",
        "strict_fallback": strict_fallback,
        "source": "runtime",
    }


def _local_gpu_status(probe: bool = True) -> dict:
    try:
        from .local_gpu_engine import probe_local_gpu
        info = probe_local_gpu(force=bool(probe))
        if isinstance(info, dict):
            return {
                "available": bool(info.get("available")),
                "gpu_name": info.get("gpu_name") or "",
                "vram_mb": info.get("vram_mb"),
                "compute_cap": info.get("compute_cap"),
                "driver_version": info.get("driver_version"),
                "dll_loaded": bool(info.get("dll_loaded")),
                "native_dir": info.get("native_dir") or "",
                "reason": info.get("reason"),
            }
    except Exception as exc:  # noqa: BLE001 - 探测失败仅报告不可用
        logger.debug("local_gpu 探测失败：%s", exc)
        return {
            "available": False, "gpu_name": "", "vram_mb": None,
            "compute_cap": None, "driver_version": None, "dll_loaded": False,
            "native_dir": "", "reason": f"本地 GPU 探测失败：{exc}",
        }
    return {
        "available": False, "gpu_name": "", "vram_mb": None,
        "compute_cap": None, "driver_version": None, "dll_loaded": False,
        "native_dir": "", "reason": "本地 GPU 探测模块不可用",
    }


def _cloud_gpu_status(probe: bool = False) -> dict:
    """Cloud GPU plugin status (never leaks token)."""
    from . import _import_gpu_plugin

    status = {
        "installed": False,
        "url": "",
        "has_token": False,
        "fallback": True,
        "version": "",
        "reachable": None,
        "service_version": None,
        "capabilities": [],
        "slots": [],
        "health_error": None,
    }
    plugin = _import_gpu_plugin()
    if plugin is None:
        status["health_error"] = "未安装 gpu_tube_plugin 插件"
        return status
    status["installed"] = True
    try:
        cfg = plugin.load_config()
    except Exception as exc:  # noqa: BLE001
        status["health_error"] = f"读取云端 GPU 配置失败：{exc}"
        return status
    status["url"] = str(cfg.get("url") or "")
    status["has_token"] = bool(str(cfg.get("token") or "").strip())
    try:
        status["fallback"] = bool(plugin.fallback_enabled())
    except Exception:  # noqa: BLE001
        status["fallback"] = True
    status["version"] = str(getattr(plugin, "__version__", ""))
    try:
        # Never trigger a network probe for capabilities unless this status
        # call itself is a probe: reuse the plugin's cached health payload.
        health_meta = getattr(plugin, "_health_info_cache", None)
        cached = health_meta[1] if isinstance(health_meta, tuple) and len(health_meta) >= 2 else None
        caps = cached.get("capabilities") if isinstance(cached, dict) else None
        if not probe and not caps and hasattr(plugin, "_health_cache"):
            # Legacy fake/plugin objects without health cache fall back to the
            # plugin helper only when it is cheap (no client health available).
            caps = None
        if isinstance(caps, (list, tuple, set)):
            status["capabilities"] = [str(c) for c in caps]
        elif isinstance(caps, str) and caps.strip():
            status["capabilities"] = [caps.strip()]
    except Exception:  # noqa: BLE001
        pass
    if probe:
        try:
            health = plugin.get_client().health(
                timeout=min(2.5, float(cfg.get("health_timeout_s") or 2.5))
            )
            status["reachable"] = bool(health.get("ok"))
            status["service_version"] = health.get("version")
            status["slots"] = health.get("slots") or []
            caps = health.get("capabilities")
            if isinstance(caps, (list, tuple, set)):
                status["capabilities"] = [str(c) for c in caps]
            if not status["reachable"]:
                status["health_error"] = str(health.get("error") or "健康检查返回 ok=false")
        except Exception as exc:  # noqa: BLE001
            status["reachable"] = False
            status["health_error"] = str(exc)
    return status


def _local_ocp_status() -> dict:
    try:
        from .section_pool import measurement_workers
        workers = int(measurement_workers())
    except Exception:  # noqa: BLE001
        workers = 1
    return {"available": True, "workers": max(1, workers)}


def resolve_compute_backend(
    compute_backend=None,
    use_gpu: Optional[bool] = None,
    *,
    probe_local_gpu_now: bool = True,
) -> tuple[str, str]:
    """Resolve the effective backend for this call. Returns ``(backend, source)``."""
    if compute_backend is not None:
        return normalize_compute_backend(compute_backend), "request"
    if use_gpu is not None:
        return ("cloud_gpu" if bool(use_gpu) else "local_ocp"), "request"
    runtime = read_runtime_state()
    if runtime is not None:
        return str(runtime["backend"]), "runtime"
    env_backend = (os.environ.get(_ENV_BACKEND) or "").strip()
    if env_backend:
        try:
            return normalize_compute_backend(env_backend), "env"
        except ValueError as exc:
            logger.warning("忽略非法的 %s=%r：%s", _ENV_BACKEND, env_backend, exc)
    flag = (os.environ.get("GTAPP_GPU_TUBE") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return "cloud_gpu", "env"
    if flag in ("0", "false", "no", "off"):
        return "local_ocp", "env"
    if (os.environ.get("GTAPP_GPU_TUBE_URL") or "").strip():
        return "cloud_gpu", "env"
    local = _local_gpu_status(probe=bool(probe_local_gpu_now))
    if local.get("available"):
        return "local_gpu", "default"
    return "local_ocp", "default"


def get_compute_backend_status(probe_cloud: bool = False) -> dict:
    """Full three-engine status (legacy flat fields kept at top level)."""
    configured, source = resolve_compute_backend(probe_local_gpu_now=True)
    local_ocp = _local_ocp_status()
    local_gpu = _local_gpu_status(probe=bool(probe_cloud))
    cloud_gpu = _cloud_gpu_status(probe=bool(probe_cloud))
    # ``active_backend`` is the backend that will actually execute: a selected
    # local_gpu without its native DLL/GPU, or a selected cloud_gpu whose
    # plugin is not installed, safely executes on local OCP instead.
    active = configured
    fallback_reason = None
    if configured == "local_gpu" and not local_gpu.get("available"):
        active = "local_ocp"
        fallback_reason = local_gpu.get("reason") or "本地 GPU 不可用"
    elif configured == "cloud_gpu" and not cloud_gpu.get("installed"):
        active = "local_ocp"
        fallback_reason = cloud_gpu.get("health_error") or "未安装 gpu_tube_plugin 插件"
    # legacy top-level fields
    status = {
        "installed": bool(cloud_gpu.get("installed")),
        "enabled": active != "local_ocp",
        "source": source,
        "url": cloud_gpu.get("url") or "",
        "has_token": bool(cloud_gpu.get("has_token")),
        "fallback": bool(cloud_gpu.get("fallback", True)),
        "version": cloud_gpu.get("version") or "",
        "reachable": cloud_gpu.get("reachable"),
        "service_version": cloud_gpu.get("service_version"),
        "slots": cloud_gpu.get("slots") or [],
        "health_error": cloud_gpu.get("health_error"),
        # new three-state fields
        "active_backend": active,
        "configured_backend": configured,
        "active_fallback_reason": fallback_reason,
        "local_ocp": local_ocp,
        "local_gpu": local_gpu,
        "cloud_gpu": cloud_gpu,
    }
    return status


def set_compute_backend(backend: str, *, probe_cloud: bool = False) -> dict:
    name = normalize_compute_backend(backend)
    write_runtime_state(name)
    return get_compute_backend_status(probe_cloud=probe_cloud)


def runtime_strict_fallback() -> bool:
    runtime = read_runtime_state()
    return bool(runtime and runtime.get("strict_fallback"))


__all__ = [
    "COMPUTE_BACKENDS",
    "normalize_compute_backend",
    "runtime_state_path",
    "read_runtime_state",
    "write_runtime_state",
    "resolve_compute_backend",
    "get_compute_backend_status",
    "set_compute_backend",
    "runtime_strict_fallback",
]
