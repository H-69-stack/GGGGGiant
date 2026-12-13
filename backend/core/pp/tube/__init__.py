"""Tube analysis engine — A/B algorithm dispatcher with canonical preprocessing.

Import Canonical Preprocessing (default on):
    Before measurement, STEP / STL inputs are quickly located via coarse
    sections and rigidly transformed to the unified canonical frame:
    - Small-diameter end center at origin (0, 0, 0)
    - Small-end annular face lies in yOz, with its inward normal along +X
    - Bend plane in xOy (z = 0), arching toward +Y (symmetric about xOy)
    The original uploaded file is never overwritten.

Algorithm A (PCA-guided):
    Finds the long axis via PCA and cuts normal sections along the centerline.

Algorithm B (fixed +X):
    Takes one measured cut per x=const plane with normal [-1, 0, 0],
    ordered from the large end to the small end; mileage is x_max-x.
    It never fits a centerline, cuts secondary normals, or extrapolates ends.

STEP inputs use native CAD sections via brep_engine (or the optional GPU
tube-cutting plugin), with measured quality metadata and no STL endpoint
flattening. Both formats produce a compatible output schema.
"""

import json
import logging
import os
import sys
import tempfile
import time
from typing import Callable, Optional

from .canonical import canonicalize_tube_file, write_step_shape
from .fixed_x_engine import analyze_fixed_x_tube
from .profile_engine import analyze_profile_tube, normalize_profile_reference
from .station_plan import station_step_mm
from .stl_engine import analyze_stl_tube
from .stp_engine import analyze_stp_tube
from .straight_trim import (
    cut_large_end_straight,
    detect_end_straight_segments,
    measure_straight_segment,
    merge_straight_and_body_payload,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional GPU tube-cutting plugin (see backend/plugins/gpu_tube_plugin).
#
# 开关优先级：
#   1) 单次调用显式传参 use_gpu=True/False
#   2) 运行时开关文件 DATA_DIR/gpu_tube_runtime.json（前端切换即时写入，主进程与
#      prepare_worker 子进程实时同步，免重启生效）
#   3) 环境变量 GTAPP_GPU_TUBE（1/true/yes/on 开；0/false/no/off 关）或 GTAPP_GPU_TUBE_URL
#   4) 插件配置文件 backend/plugins/gpu_tube_plugin/config.json（已配置有效 URL 时默认开启）
# ---------------------------------------------------------------------------
_GPU_PLUGIN = None
_GPU_PLUGIN_IMPORT_FAILED = False


def _backend_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def _runtime_switch_path() -> str:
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


def _read_runtime_switch() -> Optional[bool]:
    path = _runtime_switch_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
            return data["enabled"]
    except Exception as exc:  # noqa: BLE001 - 损坏文件不阻断主流程
        logger.warning("读取 GPU 运行时开关失败（将回退环境变量/配置）：%s", exc)
    return None


def _write_runtime_switch(enabled: bool) -> str:
    path = _runtime_switch_path()
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    payload = {
        "enabled": bool(enabled),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path


def _plugin_config_has_url() -> bool:
    cfg_path = os.path.join(_backend_dir(), "plugins", "gpu_tube_plugin", "config.json")
    if not os.path.isfile(cfg_path):
        return False
    try:
        with open(cfg_path, encoding="utf-8") as stream:
            data = json.load(stream)
        return isinstance(data, dict) and bool(str(data.get("url") or "").strip())
    except Exception:  # noqa: BLE001
        return False


def _gpu_tube_switch_state() -> tuple[bool, str]:
    """返回 (enabled, source)，source ∈ {'runtime', 'env', 'config', 'default'}。"""
    runtime_val = _read_runtime_switch()
    if runtime_val is not None:
        return runtime_val, "runtime"
    flag = (os.environ.get("GTAPP_GPU_TUBE") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True, "env"
    if flag in ("0", "false", "no", "off"):
        return False, "env"
    if (os.environ.get("GTAPP_GPU_TUBE_URL") or "").strip():
        return True, "env"
    if _plugin_config_has_url():
        return True, "config"
    return False, "default"


def gpu_tube_enabled() -> bool:
    return _gpu_tube_switch_state()[0]


def _import_gpu_plugin():
    global _GPU_PLUGIN, _GPU_PLUGIN_IMPORT_FAILED
    if _GPU_PLUGIN is not None:
        return _GPU_PLUGIN
    if _GPU_PLUGIN_IMPORT_FAILED:
        return None
    path = (os.environ.get("GTAPP_GPU_TUBE_PLUGIN") or "").strip()
    if path:
        path = os.path.abspath(path)
        if os.path.isfile(os.path.join(path, "gpu_tube_plugin", "__init__.py")):
            pass
        elif os.path.isfile(os.path.join(path, "__init__.py")) and \
                os.path.basename(path) == "gpu_tube_plugin":
            path = os.path.dirname(path)
        if path not in sys.path:
            sys.path.insert(0, path)
    plugins_dir = os.path.join(_backend_dir(), "plugins")
    if os.path.isfile(os.path.join(plugins_dir, "gpu_tube_plugin", "__init__.py")) and \
            plugins_dir not in sys.path:
        sys.path.append(plugins_dir)
    try:
        import gpu_tube_plugin as plugin  # noqa: WPS433 - optional dependency
    except Exception as exc:  # noqa: BLE001 - plugin is optional
        logger.warning("GPU 切管插件未加载，使用原生 STP 引擎：%s", exc)
        _GPU_PLUGIN_IMPORT_FAILED = True
        return None
    _GPU_PLUGIN = plugin
    return plugin


def get_gpu_tube_status(probe: bool = False) -> dict:
    """获取 GPU 切管插件状态（不泄露 token 明文），可选实时探测云端健康。"""
    enabled, source = _gpu_tube_switch_state()
    plugin = _import_gpu_plugin()
    status = {
        "installed": plugin is not None,
        "enabled": bool(enabled),
        "source": source,
        "url": "",
        "has_token": False,
        "fallback": True,
        "version": "",
        "reachable": None,
        "service_version": None,
        "slots": [],
        "health_error": None,
    }
    if plugin is None:
        status["health_error"] = "未安装 gpu_tube_plugin 插件"
        return status
    cfg = plugin.load_config()
    status["url"] = str(cfg.get("url") or "")
    status["has_token"] = bool(str(cfg.get("token") or "").strip())
    status["fallback"] = bool(plugin.fallback_enabled())
    status["version"] = str(getattr(plugin, "__version__", ""))
    if probe:
        try:
            health = plugin.get_client().health(
                timeout=min(2.5, float(cfg.get("health_timeout_s") or 2.5))
            )
            status["reachable"] = bool(health.get("ok"))
            status["service_version"] = health.get("version")
            status["slots"] = health.get("slots") or []
            if not status["reachable"]:
                status["health_error"] = str(health.get("error") or "健康检查返回 ok=false")
        except Exception as exc:  # noqa: BLE001
            status["reachable"] = False
            status["health_error"] = str(exc)
    return status


def set_gpu_tube_enabled(enabled: bool, *, probe: bool = True) -> dict:
    """动态切换 GPU 加速开关并持久化（主进程与子进程实时共享），返回最新状态。"""
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是布尔值")
    _write_runtime_switch(enabled)
    plugin = _import_gpu_plugin()
    if plugin is not None and hasattr(plugin, "_health_cache"):
        plugin._health_cache = (0.0, False)
    return get_gpu_tube_status(probe=bool(probe and enabled))


def _straight_premeasure_active(
    straight_probes,
    straight_fill,
    straight_end_mm,
    straight_span_mm,
) -> bool:
    """判断是否显式开启了直线段预测量（开启时按约定自动回退原生 OCP）。"""
    try:
        from .station_plan import straight_options
        opts = straight_options(
            probes=straight_probes,
            fill=straight_fill,
            end_mm=straight_end_mm,
            span_mm=straight_span_mm,
        )
    except Exception:  # noqa: BLE001
        return False
    if str(opts.get("fill_mode") or "off").lower() == "off":
        return False
    probes = opts.get("probes")
    return probes == "auto" or (isinstance(probes, (int, float)) and probes > 0)


def _analyze_stp_with_gpu(
    file_path: str,
    *,
    algorithm: str,
    sparse_step_mm: float,
    progress_callback: Optional[Callable[[int, str], None]],
    end_treatment,
    use_gpu: Optional[bool],
    straight_probes,
    straight_fill,
    straight_end_mm,
    straight_span_mm,
    skip_start_end_treatment: bool = False,
) -> tuple[Optional[dict], Optional[str]]:
    """尝试调用 GPU 切管插件；返回 ``(payload, fallback_reason)``。"""
    enabled = gpu_tube_enabled() if use_gpu is None else bool(use_gpu)
    if not enabled:
        return None, None
    if _straight_premeasure_active(
        straight_probes, straight_fill, straight_end_mm, straight_span_mm
    ):
        reason = "已开启直线段预测量，自动使用本地原生 OCP 引擎"
        logger.info("GPU 切管跳过：%s", reason)
        return None, reason
    plugin = _import_gpu_plugin()
    if plugin is None:
        return None, "GPU 切管插件未安装，已回退本地原生 OCP 引擎"
    try:
        if not plugin.available():
            if plugin.fallback_enabled():
                reason = "GPU 切管服务当前不可达，已自动回退本地原生 OCP 引擎"
                logger.warning(reason)
                return None, reason
            raise RuntimeError("GPU 切管服务不可用，且已禁用回退")

        result = plugin.analyze_stp(
            file_path,
            algorithm=algorithm,
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            skip_start_end_treatment=skip_start_end_treatment,
        )
        return result, None
    except Exception as exc:  # noqa: BLE001 - fallback is the whole point
        try:
            fallback = bool(plugin.fallback_enabled())
        except Exception:  # noqa: BLE001
            fallback = True
        if fallback:
            reason = f"GPU 切管失败（{exc}），已自动回退本地原生 OCP 引擎"
            logger.warning("GPU 切管失败，回退原生 STP 引擎：%s", exc)
            return None, reason
        raise


def _attach_canonical_meta(result, canon: Optional[dict]):
    if not canon or not isinstance(result, dict):
        return result
    public_meta = {
        "applied": bool(canon.get("applied", True)),
        "already_canonical": bool(canon.get("already_canonical", False)),
        "rotation_matrix": canon.get("rotation_matrix"),
        "translation": canon.get("translation"),
        "small_end_orig": canon.get("small_end_orig"),
        "large_end_orig": canon.get("large_end_orig"),
        "small_end_side": canon.get("small_end_side"),
        "chord_length_mm": canon.get("chord_length_mm"),
        "max_lateral_mm": canon.get("max_lateral_mm"),
        "is_bent": canon.get("is_bent"),
        "method": canon.get("method"),
        "convention": canon.get("convention"),
    }
    result["canonical_preprocessing"] = public_meta
    quality = result.get("analysis_quality")
    if isinstance(quality, dict):
        quality["canonical_preprocessing"] = public_meta
    return result


def _attach_fallback_note(result, reason: Optional[str]):
    if not reason or not isinstance(result, dict):
        return result
    quality = result.get("analysis_quality")
    if isinstance(quality, dict):
        quality["gpu_fallback_reason"] = reason
        warnings = list(quality.get("warnings") or [])
        if reason not in warnings:
            warnings.append(reason)
        quality["warnings"] = warnings
    return result


def _attach_end_straight_meta(result, seg_meta: Optional[dict]):
    if not seg_meta or not isinstance(result, dict):
        return result
    result["end_straight_segments"] = seg_meta
    quality = result.get("analysis_quality")
    if isinstance(quality, dict):
        quality["end_straight_segments"] = seg_meta
        tip = (seg_meta.get("small_end") or {}).get("tip")
        if tip:
            warnings = list(quality.get("warnings") or [])
            if tip not in warnings:
                warnings.append(tip)
            quality["warnings"] = warnings
    return result


def analyze_tube(
    file_path: str,
    file_type: str,
    algorithm: str = "A",
    *,
    n_sections: int = 30,
    sparse_step_mm: float = 25.0,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    end_treatment: Optional[dict] = None,
    straight_probes=None,
    straight_fill=None,
    straight_end_mm=None,
    straight_span_mm=None,
    use_gpu: Optional[bool] = None,
    preprocess_canonical: bool = True,
    canonical_output_path: Optional[str] = None,
    trim_large_straight: bool = True,
    profile_reference: str = "shorter",
):
    """Dispatch to the correct engine (with canonical preprocessing & straight-end trim).

    Args:
        file_path: absolute path to the uploaded STL/STP file.
        file_type: 'stl' or 'stp'.
        algorithm: 'A' (PCA-guided), 'B' (measured x=const cuts along [-1, 0, 0]),
            or 'C' (shorter xOy profile normal sections, STEP only).
        n_sections: deprecated; kept for backwards-compatibility.
        sparse_step_mm: arc-length step for the sparse sections used by
            the 3D viewport (default 25 mm).
        progress_callback: optional callable(pct:int, message:str).
        straight_probes / straight_fill / straight_end_mm / straight_span_mm:
            request-level 直线段预测量 parameters for the STEP engine (None
            falls back to GTAPP_STRAIGHT_* env vars; default is off). The STL
            engine cannot probe native sections, so explicit values are
            ignored with a warning there.
        use_gpu: optional per-request override for GPU tube-cutting plugin
            (None uses runtime switch / env / plugin config).
        preprocess_canonical: when True (default), rigidly align the imported
            STEP/STL entity into the canonical frame (small end at origin,
            small-end face in yOz with inward normal +X, bend plane in xOy arching toward +Y) into a
            separate file without touching the original file.
        canonical_output_path: optional destination path to keep the
            canonicalized STEP/STL copy (e.g. for 3D preview & DB archival).
        trim_large_straight: when True (default), detect end straight segments
            after canonical preprocessing, split & separately measure the large
            end straight segment along its own axis, and merge into 0..L_straight.
    """
    algorithm = (algorithm or "A").upper()
    if algorithm not in ("A", "B", "C"):
        return {"error": f"未知算法: {algorithm}"}

    file_type = (file_type or "").lower()
    if file_type not in ("stl", "stp", "step"):
        return {"error": f"不支持的文件类型: {file_type}"}
    if file_type == "stl" and algorithm == "C":
        return {"error": "算法 C（型线法向截面）仅支持 STEP 文件"}
    try:
        profile_reference = normalize_profile_reference(profile_reference)
    except ValueError as exc:
        return {"error": str(exc)}

    canon_info = None
    work_path = file_path
    if preprocess_canonical and file_path and os.path.isfile(file_path):
        try:
            canon_info = canonicalize_tube_file(
                file_path,
                file_type,
                output_path=canonical_output_path,
                progress_callback=progress_callback,
            )
            work_path = canon_info["canonical_path"]
        except Exception as exc:  # noqa: BLE001
            logger.exception("导入坐标系预处理失败: %s", file_path)
            return {"error": f"导入坐标系预处理失败：{exc}"}

    straight_args = (straight_probes, straight_fill, straight_end_mm, straight_span_mm)
    tmp_body_path = None
    try:
        if algorithm == "B":
            detect_info = {
                "enabled": False,
                "large_end": {"detected": False, "trimmed": False, "length_mm": 0.0},
                "small_end": {"detected": False, "trimmed": False, "length_mm": 0.0, "tip": None},
                "skipped_for_algorithm": "B",
            }
            if file_type == "stl":
                result = analyze_stl_tube(
                    work_path, algorithm="B", sparse_step_mm=sparse_step_mm,
                    progress_callback=progress_callback,
                )
            else:
                try:
                    result = analyze_fixed_x_tube(
                        work_path, sparse_step_mm=sparse_step_mm,
                        progress_callback=progress_callback, use_gpu=use_gpu,
                    )
                except Exception as exc:  # noqa: BLE001
                    result = {"error": f"算法 B 适用性校验或测量失败：{exc}"}
            result = _attach_end_straight_meta(result, detect_info)
            return _attach_canonical_meta(result, canon_info)

        if file_type == "stl":
            if any(value is not None for value in straight_args):
                logger.warning("STL 引擎不支持直线段预测量，已忽略 straight_* 参数: %s",
                               file_path)
            result = analyze_stl_tube(
                work_path,
                algorithm=algorithm,
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_callback,
            )
            result = _attach_end_straight_meta(
                result,
                {
                    "enabled": bool(trim_large_straight),
                    "large_end": {"detected": False, "trimmed": False, "length_mm": 0.0},
                    "small_end": {"detected": False, "trimmed": False, "length_mm": 0.0, "tip": None},
                },
            )
            return _attach_canonical_meta(result, canon_info)

        # STEP 路径：若开启直管段智能识别，先检测大/小径端直管段
        detect_info = {
            "enabled": bool(trim_large_straight),
            "large_end": {"detected": False, "trimmed": False, "length_mm": 0.0},
            "small_end": {"detected": False, "trimmed": False, "length_mm": 0.0, "tip": None},
        }
        full_shape = None
        straight_rows = None
        body_path = work_path
        skip_start = False

        if trim_large_straight and work_path and os.path.isfile(work_path):
            from .brep_sections import read_shape

            try:
                full_shape = read_shape(work_path)
                detect_info = detect_end_straight_segments(full_shape)
            except Exception as exc:  # noqa: BLE001
                logger.warning("端直管段识别失败（将按完整实体继续测量）：%s", exc)
                full_shape = None

            large_info = detect_info.get("large_end") or {}
            if full_shape is not None and large_info.get("detected"):
                try:
                    if progress_callback:
                        progress_callback(4, f"直管段识别：切分大径端 {large_info['length_mm']:.2f} mm 直管段...")
                    body_shape = cut_large_end_straight(full_shape, large_info)
                    straight_rows = measure_straight_segment(
                        full_shape,
                        large_info,
                        step_mm=float(station_step_mm()),
                    )
                    fd, tmp_body_path = tempfile.mkstemp(prefix="body_no_straight_", suffix=".stp")
                    os.close(fd)
                    write_step_shape(body_shape, tmp_body_path)
                    body_path = tmp_body_path
                    skip_start = True
                except Exception as exc:  # noqa: BLE001
                    logger.warning("大径端直管段切分/独立测量失败，回退完整实体测量：%s", exc)
                    straight_rows = None
                    body_path = work_path
                    skip_start = False
                    large_info["detected"] = False
                    large_info["trimmed"] = False
                    large_info["trim_error"] = str(exc)

        if algorithm == "C":
            result = analyze_profile_tube(
                body_path,
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_callback,
                end_treatment=end_treatment,
                skip_start_end_treatment=skip_start,
                use_gpu=use_gpu,
                profile_reference=profile_reference,
            )
            if straight_rows is not None and full_shape is not None and not (isinstance(result, dict) and result.get("error")):
                result = merge_straight_and_body_payload(
                    straight_rows,
                    result,
                    full_shape,
                    detect_info,
                    sparse_step_mm=sparse_step_mm,
                )
            else:
                result = _attach_end_straight_meta(result, detect_info)
            if isinstance(result, dict) and "algorithm" in result:
                result["algorithm"] = "C"
            return _attach_canonical_meta(result, canon_info)

        # Algorithm A can skip only the already measured large straight end.
        if skip_start:
            body_result, fallback_reason = _analyze_stp_with_gpu(
                body_path,
                algorithm="A",
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_callback,
                end_treatment=end_treatment,
                use_gpu=use_gpu,
                straight_probes=straight_probes,
                straight_fill=straight_fill,
                straight_end_mm=straight_end_mm,
                straight_span_mm=straight_span_mm,
                skip_start_end_treatment=True,
            )
            if body_result is None:
                body_result = analyze_stp_tube(
                    body_path,
                    algorithm="A",
                    sparse_step_mm=sparse_step_mm,
                    progress_callback=progress_callback,
                    end_treatment=end_treatment,
                    straight_probes=straight_probes,
                    straight_fill=straight_fill,
                    straight_end_mm=straight_end_mm,
                    straight_span_mm=straight_span_mm,
                    skip_start_end_treatment=True,
                )
            body_result = _attach_fallback_note(body_result, fallback_reason)
            if straight_rows is not None and full_shape is not None and not (isinstance(body_result, dict) and body_result.get("error")):
                result = merge_straight_and_body_payload(
                    straight_rows, body_result, full_shape, detect_info,
                    sparse_step_mm=sparse_step_mm,
                )
            else:
                result = _attach_end_straight_meta(body_result, detect_info)
            return _attach_canonical_meta(result, canon_info)

        gpu_result, fallback_reason = _analyze_stp_with_gpu(
            work_path,
            algorithm=algorithm,
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            use_gpu=use_gpu,
            straight_probes=straight_probes,
            straight_fill=straight_fill,
            straight_end_mm=straight_end_mm,
            straight_span_mm=straight_span_mm,
        )
        if gpu_result is not None:
            gpu_result = _attach_end_straight_meta(gpu_result, detect_info)
            return _attach_canonical_meta(gpu_result, canon_info)
        result = analyze_stp_tube(
            work_path,
            algorithm=algorithm,
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            straight_probes=straight_probes,
            straight_fill=straight_fill,
            straight_end_mm=straight_end_mm,
            straight_span_mm=straight_span_mm,
        )
        result = _attach_fallback_note(result, fallback_reason)
        result = _attach_end_straight_meta(result, detect_info)
        return _attach_canonical_meta(result, canon_info)
    finally:
        if tmp_body_path and os.path.exists(tmp_body_path):
            try:
                os.remove(tmp_body_path)
            except OSError:
                pass
        if canon_info and canon_info.get("created_temp"):
            tmp_canon = canon_info.get("canonical_path")
            if tmp_canon and tmp_canon != file_path and os.path.exists(tmp_canon):
                try:
                    os.remove(tmp_canon)
                except OSError:
                    pass


__all__ = [
    "analyze_tube",
    "analyze_stl_tube",
    "analyze_stp_tube",
    "analyze_profile_tube",
    "canonicalize_tube_file",
    "detect_end_straight_segments",
    "gpu_tube_enabled",
    "get_gpu_tube_status",
    "set_gpu_tube_enabled",
]
