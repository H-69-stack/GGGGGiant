"""GPU tube-cutting plugin for the Giant-Unified measurement host.

Drop this folder next to the backend (or anywhere on ``PYTHONPATH``), start the
C++ service, and set::

    GTAPP_GPU_TUBE=1
    GTAPP_GPU_TUBE_URL=http://127.0.0.1:5888
    # optional
    GTAPP_GPU_TUBE_TOKEN=...
    GTAPP_GPU_TUBE_PLUGIN=/path/to/the/folder/containing/gpu_tube_plugin

The host hook in ``core.pp.tube.analyze_tube`` calls :func:`analyze_stp` for
STEP inputs and falls back to the native OCP engine when the service is down or
the request uses an unsupported option.  The return value is the same dict
shape as ``analyze_stp_tube``; no host-side schema changes are needed.

No third-party Python packages are required.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .client import GpuTubeClient, GpuTubeError, GpuTubeUnsupported
from .convert import (
    _unsupported_end_options,
    custom_planes_to_analysis_payload,
    to_analysis_payload,
)

__version__ = "1.1.0"

logger = logging.getLogger(__name__)

_DEFAULTS = {
    "url": "http://127.0.0.1:5888",
    "token": "",
    "timeout_s": 1800.0,
    "health_timeout_s": 3.0,
    "poll_s": 0.4,
    "step_mode": "base64",
    "fallback": True,
}

_ENV = {
    "url": "GTAPP_GPU_TUBE_URL",
    "token": "GTAPP_GPU_TUBE_TOKEN",
    "timeout_s": "GTAPP_GPU_TUBE_TIMEOUT",
    "health_timeout_s": "GTAPP_GPU_TUBE_HEALTH_TIMEOUT",
    "poll_s": "GTAPP_GPU_TUBE_POLL",
    "step_mode": "GTAPP_GPU_TUBE_STEP_MODE",
    "fallback": "GTAPP_GPU_TUBE_FALLBACK",
}

_config_lock = threading.Lock()
_config: Optional[dict] = None
_client_lock = threading.Lock()
_client: Optional[GpuTubeClient] = None
_health_cache: tuple[float, bool] = (0.0, False)
_health_info_cache: tuple[float, Optional[dict], object] = (0.0, None, None)
_health_ttl_s = 5.0

__all__ = [
    "GpuTubeClient",
    "GpuTubeError",
    "GpuTubeUnsupported",
    "analyze_stp",
    "section_planes_stp",
    "available",
    "get_capabilities",
    "configure",
    "fallback_enabled",
    "load_config",
    "to_analysis_payload",
    "__version__",
]


def _as_bool(value, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_config() -> dict:
    """Plugin config = defaults < config.json < environment."""
    global _config
    if _config is not None:
        return _config
    with _config_lock:
        if _config is not None:
            return _config
        config = dict(_DEFAULTS)
        path = Path(__file__).with_name("config.json")
        if path.is_file():
            try:
                with open(path, encoding="utf-8") as stream:
                    file_config = json.load(stream)
                if isinstance(file_config, dict):
                    config.update(file_config)
            except Exception as exc:  # noqa: BLE001 - bad config must not break import
                logger.warning("GPU 切管插件配置读取失败（用默认值）：%s", exc)
        for key, env_name in _ENV.items():
            raw = os.environ.get(env_name)
            if raw is None or not str(raw).strip():
                continue
            if key == "fallback":
                config[key] = _as_bool(raw)
            elif key in ("timeout_s", "health_timeout_s", "poll_s"):
                try:
                    config[key] = float(raw)
                except ValueError:
                    logger.warning("忽略非法的 %s=%r", env_name, raw)
            else:
                config[key] = str(raw).strip()
        config["url"] = str(config.get("url") or _DEFAULTS["url"]).rstrip("/")
        config["fallback"] = _as_bool(config.get("fallback"), True)
        _config = config
        return config


def configure(**overrides) -> None:
    """Replace the config (tests / embedding).  Call before the first request."""
    global _config, _client, _health_cache, _health_info_cache
    config = dict(load_config())
    config.update(overrides)
    with _config_lock:
        _config = config
    with _client_lock:
        _client = None
    _health_cache = (0.0, False)
    _health_info_cache = (0.0, None, None)


def get_client() -> GpuTubeClient:
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            _client = GpuTubeClient(load_config())
        return _client


def fallback_enabled() -> bool:
    return _as_bool(load_config().get("fallback"), True)


def _probe_health(timeout_s: Optional[float] = None) -> Optional[dict]:
    """Probe /v1/health with a short TTL cache synchronized with ``_health_cache``."""
    global _health_cache, _health_info_cache
    config = load_config()
    client = get_client()
    now = time.monotonic()
    if (
        _health_cache[0]
        and _health_info_cache[0] == _health_cache[0]
        and _health_info_cache[2] is client
        and now - _health_cache[0] < _health_ttl_s
    ):
        return _health_info_cache[1]
    try:
        health = client.health(
            timeout=timeout_s or float(config.get("health_timeout_s") or 3.0))
        ok = isinstance(health, dict) and bool(health.get("ok"))
        cached_health = health if isinstance(health, dict) else None
    except Exception as exc:  # noqa: BLE001 - the hook decides whether to fall back
        logger.info("GPU 切管服务不可用：%s", exc)
        ok = False
        cached_health = None
    _health_cache = (now, ok)
    _health_info_cache = (now, cached_health, client)
    return cached_health


def available(timeout_s: Optional[float] = None) -> bool:
    """Cheap health probe used by the host hook (cached for 5 s)."""
    health = _probe_health(timeout_s=timeout_s)
    return bool(isinstance(health, dict) and health.get("ok"))


def get_capabilities(timeout_s: Optional[float] = None) -> set[str]:
    """Return advertised capability flags from /v1/health."""
    health = _probe_health(timeout_s=timeout_s)
    if not isinstance(health, dict) or not health.get("ok"):
        return set()
    caps = health.get("capabilities")
    if isinstance(caps, (list, tuple, set)):
        return {str(c) for c in caps}
    return set()


def _require_capability(capability: str, timeout_s: Optional[float] = None) -> None:
    """Ensure the remote GPU service advertises ``capability`` before submitting a job."""
    client = get_client()
    if not hasattr(client, "health"):
        return
    health = _probe_health(timeout_s=timeout_s)
    if not isinstance(health, dict) or not health.get("ok"):
        raise GpuTubeError("GPU 切管服务不可用或健康检查未通过")
    caps = health.get("capabilities")
    if not isinstance(caps, (list, tuple, set)) or capability not in caps:
        version = health.get("version") or "1.0"
        raise GpuTubeUnsupported(
            f"GPU 服务（v{version}）不支持 {capability}，请升级服务端或回退本地 OCP",
            status=501,
        )


def _option(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def measurement_options(end_treatment, algorithm: str = "A") -> dict:
    """Map the host's station settings to the service's engine options."""
    return {
        "station_step_mm": max(0.5, min(20.0, _option("GTAPP_STATION_MM", 1.0))),
        "coarse_step_mm": max(1.0, min(50.0, _option("GTAPP_COARSE_STEP_MM", 5.0))),
        "corrections": int(max(1, min(5, _option("GTAPP_CORRECTION_ROUNDS", 3)))),
        "processes": 0,
        "deflection_mm": 0.003,
        "end_treatment": _end_method(end_treatment),
        "algorithm": str(algorithm or "A").strip().upper(),
        # 3D outlines are exactly rebuildable from 2D + section frame; keep the
        # default transfer small.  Set GTAPP_GPU_TUBE_OMIT_3D=0 to request full.
        "omit_3d_outlines": _as_bool(
            os.environ.get("GTAPP_GPU_TUBE_OMIT_3D"), True),
    }


def _end_method(end_treatment) -> str:
    if isinstance(end_treatment, dict):
        method = end_treatment.get("shape_extrapolation")
    elif isinstance(end_treatment, str):
        method = end_treatment
    else:
        method = None
    method = str(method or "c1").strip().lower()
    return method if method in ("c1", "v1") else "c1"


def _progress(callback: Optional[Callable[[int, str], None]], pct: int, message: str) -> None:
    if callback is None:
        return
    try:
        callback(int(pct), str(message))
    except Exception:  # noqa: BLE001 - UI callback never breaks a measurement
        pass


def analyze_stp(
    file_path: str,
    *,
    algorithm: str = "A",
    sparse_step_mm: float = 25.0,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    end_treatment=None,
    timeout_s: Optional[float] = None,
    skip_start_end_treatment: bool = False,
) -> dict:
    """Measure one STEP file through the GPU service.

    ``algorithm="B"`` retains the legacy A/B service request compatibility;
    new fixed-X measurements use :func:`section_planes_stp`.  Raises
    :class:`GpuTubeUnsupported` for non-default end trim/window or an unknown
    algorithm, and :class:`GpuTubeError` for transport/job failures.  The host
    hook translates both into either a fallback (default) or an exception.
    """
    if not file_path or not os.path.isfile(file_path):
        raise GpuTubeError(f"找不到 STEP 文件：{file_path}")
    algorithm = str(algorithm or "A").strip().upper()
    if algorithm not in ("A", "B"):
        raise GpuTubeUnsupported(
            f"未知测量算法 {algorithm}，请回退原生引擎")
    unsupported = _unsupported_end_options(end_treatment)
    if unsupported:
        raise GpuTubeUnsupported(
            f"GPU 切管暂不支持非默认端部参数 {unsupported}，请回退原生引擎")

    options = measurement_options(end_treatment, algorithm)
    options["skip_start_end_treatment"] = bool(skip_start_end_treatment)
    if skip_start_end_treatment:
        _require_capability("skip_start_end_treatment")
    _progress(progress_callback, 1, "连接 GPU 切管服务")
    client = get_client()
    raw, service_meta = client.measure_file(
        file_path,
        options=options,
        progress=progress_callback,
        timeout_s=timeout_s,
    )
    _progress(progress_callback, 98, "整理测量结果")
    payload = to_analysis_payload(
        raw,
        sparse_step_mm=sparse_step_mm,
        end_treatment=end_treatment,
        source_path=file_path,
        service_meta=service_meta,
    )
    _progress(progress_callback, 100, "GPU 切管完成")
    return payload


def section_planes_stp(
    file_path: str,
    planes: list[dict],
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    timeout_s: Optional[float] = None,
) -> dict:
    """Use one GPU batch for caller-defined planes, preserving invalid stations."""
    if not file_path or not os.path.isfile(file_path):
        raise GpuTubeError(f"找不到 STEP 文件：{file_path}")
    if not isinstance(planes, list) or not 1 <= len(planes) <= 20000:
        raise ValueError("planes 必须包含 1～20000 个切面")
    import math

    normalized = []
    for index, plane in enumerate(planes):
        if not isinstance(plane, dict):
            raise ValueError(f"planes[{index}] 必须是对象")
        try:
            origin = [float(value) for value in plane["origin"]]
            normal = [float(value) for value in plane["normal"]]
            values = origin + normal + [float(plane.get("s", index))]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"planes[{index}] 的 origin/normal/s 无效") from exc
        if len(origin) != 3 or len(normal) != 3 or not all(math.isfinite(v) for v in values):
            raise ValueError(f"planes[{index}] 必须使用有限三维坐标与法向")
        if math.sqrt(sum(v * v for v in normal)) <= 1e-12:
            raise ValueError(f"planes[{index}] 法向不可为零")
        normalized.append({
            "index": int(plane.get("index", index)),
            "s": float(plane.get("s", index)),
            "origin": origin,
            "normal": normal,
            "details": bool(plane.get("details", True)),
            **({key: [float(v) for v in plane[key]] for key in ("basis_u", "basis_v") if key in plane}),
        })
    options = measurement_options(None, "A")
    options["planes"] = normalized
    _require_capability("custom_planes")
    _progress(progress_callback, 1, "连接 GPU 自定义平面切面服务")
    try:
        raw, service_meta = get_client().measure_file(
            file_path,
            options=options,
            progress=progress_callback,
            timeout_s=timeout_s,
        )
    except GpuTubeError as exc:
        if exc.status in (400, 501):
            raise GpuTubeUnsupported(
                f"GPU 服务未升级，不支持自定义平面切面：{exc}", status=exc.status) from exc
        raise
    _progress(progress_callback, 98, "整理自定义平面切面结果")
    payload = custom_planes_to_analysis_payload(
        raw,
        planes=normalized,
        source_path=file_path,
        service_meta=service_meta,
    )
    _progress(progress_callback, 100, "GPU 自定义平面切面完成")
    return payload
