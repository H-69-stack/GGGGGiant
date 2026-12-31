"""Tube analysis engine — A/B/C algorithm dispatcher with canonical preprocessing.

Import Canonical Preprocessing (default on):
    Before measurement, STEP / STL inputs are quickly located via coarse
    sections and rigidly transformed to the unified canonical frame:
    - Small-diameter end center at origin (0, 0, 0)
    - Small-end annular face lies in yOz, with its inward normal along +X
    - Bend plane in xOy (z = 0), arching toward +Y (symmetric about xOy)
    The original uploaded file is never overwritten.

Algorithm A (xOy profile normal, STEP only):
    Cuts sections normal to the outer xOy profile at the selected reference line.
    It is pure measurement (no end extrapolation) and supports large-end straight
    segment separation.

Algorithm B (fixed +X):
    Takes one measured cut per x=const plane with normal [-1, 0, 0],
    ordered from the large end to the small end; mileage is x_max-x.
    It never fits a centerline, cuts secondary normals, or extrapolates ends.

Algorithm C (PCA-guided centerline normal):
    Finds the long axis via PCA and cuts normal sections along the centerline.
    Supports STEP and STL, end C1/v1 extrapolation and large-end straight trim.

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
# Compute backend state (local_ocp / local_gpu / cloud_gpu).
#
# Priority (see core/pp/tube/backend_state.py):
#   1) per-request compute_backend (or legacy use_gpu=True/False -> cloud_gpu / local_ocp)
#   2) DATA_DIR/gpu_tube_runtime.json (frontend switch, shared across processes)
#   3) GTAPP_COMPUTE_BACKEND > legacy GTAPP_GPU_TUBE=0/1 > GTAPP_GPU_TUBE_URL
#   4) auto default: probe local_gpu -> local_gpu if available else local_ocp
#      (never auto-select cloud_gpu; local drawings stay offline)
#
# Legacy GPU plugin switch helpers are kept as compatibility wrappers:
#   gpu_tube_enabled() -> active backend != 'local_ocp'
#   set_gpu_tube_enabled(True/False) -> cloud_gpu / local_ocp
# ---------------------------------------------------------------------------
from .backend_state import (
    get_compute_backend_status,
    normalize_compute_backend,
    read_runtime_state,
    resolve_compute_backend,
    set_compute_backend,
)

_GPU_PLUGIN = None
_GPU_PLUGIN_IMPORT_FAILED = False


def _backend_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def gpu_tube_enabled() -> bool:
    """Legacy boolean view: any GPU backend active (cloud_gpu or local_gpu)."""
    try:
        backend, _source = resolve_compute_backend()
    except Exception:  # noqa: BLE001
        return False
    return backend != "local_ocp"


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
    return get_compute_backend_status(probe_cloud=bool(probe))


def set_gpu_tube_enabled(enabled: bool, *, probe: bool = True) -> dict:
    """动态切换 GPU 加速开关并持久化（主进程与子进程实时共享），返回最新状态。"""
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是布尔值")
    status = set_compute_backend(
        "cloud_gpu" if enabled else "local_ocp", probe_cloud=bool(probe and enabled)
    )
    plugin = _import_gpu_plugin()
    if plugin is not None and hasattr(plugin, "_health_cache"):
        plugin._health_cache = (0.0, False)
    return status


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
    compute_backend: Optional[str] = None,
    on_gpu_dispatch: Optional[Callable[[], None]] = None,
) -> tuple[Optional[dict], Optional[str]]:
    """Cloud GPU 切管插件调用（仅当解析出的后端为 ``cloud_gpu``）。

    返回 ``(payload, fallback_reason)``；``local_gpu`` / ``local_ocp`` 在调用方
    分流，这里绝不把 ``local_gpu`` 失败转到云端。
    """
    business_algorithm = str(algorithm or "C").strip().upper()
    if business_algorithm != "C":
        raise ValueError("云端 GPU 中心线法向仅支持算法 C")
    backend, _source = resolve_compute_backend(compute_backend, use_gpu)
    if backend != "cloud_gpu":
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

        if on_gpu_dispatch is not None:
            try:
                on_gpu_dispatch()
            except Exception:  # noqa: BLE001
                logger.debug("on_gpu_dispatch 回调异常（忽略）", exc_info=True)
        result = plugin.analyze_stp(
            file_path,
            # 云端插件沿用旧协议：其 algorithm="A" 表示 PCA 中心线法向。
            algorithm="A",
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            skip_start_end_treatment=skip_start_end_treatment,
        )
        if isinstance(result, dict):
            result["algorithm"] = "C"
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
        "coarse_centerline": canon.get("coarse_centerline"),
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
        quality.setdefault("backend", "local_ocp")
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


def _analyze_tube_impl(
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
    compute_backend: Optional[str] = None,
    on_aligned_shape: Optional[Callable[[object], None]] = None,
    on_cloud_gpu_dispatch: Optional[Callable[[], None]] = None,
):
    """Dispatch to the correct engine (with canonical preprocessing & straight-end trim).

    Args:
        file_path: absolute path to the uploaded STL/STP file.
        file_type: 'stl' or 'stp'.
        algorithm: 'A' (xOy profile normal sections, STEP only),
            'B' (measured x=const cuts along [-1, 0, 0]), or
            'C' (PCA-guided centerline normal sections, STEP/STL).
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
        compute_backend: optional per-request backend override
            ('local_ocp' | 'local_gpu' | 'cloud_gpu'); when omitted the
            runtime state / env / auto default is used (legacy use_gpu=True
            maps to cloud_gpu and use_gpu=False maps to local_ocp).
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
    if file_type == "stl" and algorithm == "A":
        return {"error": "算法 A（型线法向截面）仅支持 STEP 文件，不支持 STL"}
    try:
        profile_reference = normalize_profile_reference(profile_reference)
    except ValueError as exc:
        return {"error": str(exc)}
    try:
        resolved_backend, _backend_source = resolve_compute_backend(
            compute_backend, use_gpu)
    except ValueError as exc:
        return {"error": str(exc)}

    canon_info = None
    aligned_shape = None
    work_path = file_path
    if preprocess_canonical and file_path and os.path.isfile(file_path):
        try:
            canon_info = canonicalize_tube_file(
                file_path,
                file_type,
                output_path=canonical_output_path,
                progress_callback=progress_callback,
            )
            aligned_shape = canon_info.pop("_aligned_shape", None)
            work_path = canon_info["canonical_path"]
            if aligned_shape is not None and on_aligned_shape is not None:
                try:
                    on_aligned_shape(aligned_shape)
                except Exception:  # noqa: BLE001
                    logger.debug("on_aligned_shape 回调异常（忽略）", exc_info=True)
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
                        compute_backend=resolved_backend,
                        preloaded_shape=aligned_shape,
                        on_gpu_dispatch=on_cloud_gpu_dispatch,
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
                full_shape = aligned_shape if aligned_shape is not None else read_shape(work_path)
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

        if algorithm == "A":
            result = analyze_profile_tube(
                body_path,
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_callback,
                end_treatment=end_treatment,
                skip_start_end_treatment=skip_start,
                use_gpu=use_gpu,
                profile_reference=profile_reference,
                compute_backend=resolved_backend,
                preloaded_shape=(aligned_shape if body_path == work_path else None),
                on_gpu_dispatch=on_cloud_gpu_dispatch,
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
                result["algorithm"] = "A"
            return _attach_canonical_meta(result, canon_info)

        # Algorithm C can skip only the already measured large straight end.
        if skip_start:
            body_result, fallback_reason = _analyze_stp_with_gpu(
                body_path,
                algorithm="C",
                sparse_step_mm=sparse_step_mm,
                progress_callback=progress_callback,
                end_treatment=end_treatment,
                use_gpu=use_gpu,
                straight_probes=straight_probes,
                straight_fill=straight_fill,
                straight_end_mm=straight_end_mm,
                straight_span_mm=straight_span_mm,
                skip_start_end_treatment=True,
                compute_backend=resolved_backend,
                on_gpu_dispatch=on_cloud_gpu_dispatch,
            )
            if body_result is None:
                body_result = analyze_stp_tube(
                    body_path,
                    algorithm="C",
                    sparse_step_mm=sparse_step_mm,
                    progress_callback=progress_callback,
                    end_treatment=end_treatment,
                    straight_probes=straight_probes,
                    straight_fill=straight_fill,
                    straight_end_mm=straight_end_mm,
                    straight_span_mm=straight_span_mm,
                    skip_start_end_treatment=True,
                    compute_backend=resolved_backend,
                )
            elif isinstance(body_result, dict) and not body_result.get("error"):
                try:
                    from .hole_bridge import recover_cloud_gpu_gaps
                    body_result = recover_cloud_gpu_gaps(
                        body_result,
                        body_path,
                        shape=(aligned_shape if body_path == work_path else None),
                        sparse_step_mm=sparse_step_mm,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("云端 GPU（直管切分后主体）缺口本地 OCP 补切异常（保留原结果）：%s", exc)
            if isinstance(body_result, dict) and isinstance(body_result.get("analysis_quality"), dict):
                body_result["analysis_quality"].setdefault("backend", "local_ocp")
            body_result = _attach_fallback_note(body_result, fallback_reason)
            if straight_rows is not None and full_shape is not None and not (isinstance(body_result, dict) and body_result.get("error")):
                result = merge_straight_and_body_payload(
                    straight_rows, body_result, full_shape, detect_info,
                    sparse_step_mm=sparse_step_mm,
                )
            else:
                result = _attach_end_straight_meta(body_result, detect_info)
            if isinstance(result, dict) and "algorithm" in result:
                result["algorithm"] = "C"
            return _attach_canonical_meta(result, canon_info)

        gpu_result, fallback_reason = _analyze_stp_with_gpu(
            work_path,
            algorithm="C",
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            use_gpu=use_gpu,
            straight_probes=straight_probes,
            straight_fill=straight_fill,
            straight_end_mm=straight_end_mm,
            straight_span_mm=straight_span_mm,
            compute_backend=resolved_backend,
            on_gpu_dispatch=on_cloud_gpu_dispatch,
        )
        if gpu_result is not None:
            if isinstance(gpu_result, dict) and not gpu_result.get("error"):
                try:
                    from .hole_bridge import recover_cloud_gpu_gaps
                    gpu_result = recover_cloud_gpu_gaps(
                        gpu_result,
                        work_path,
                        shape=aligned_shape,
                        sparse_step_mm=sparse_step_mm,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("云端 GPU 缺口本地 OCP 补切异常（保留原结果）：%s", exc)
            gpu_result = _attach_end_straight_meta(gpu_result, detect_info)
            if isinstance(gpu_result, dict) and "algorithm" in gpu_result:
                gpu_result["algorithm"] = "C"
            return _attach_canonical_meta(gpu_result, canon_info)
        result = analyze_stp_tube(
            work_path,
            algorithm="C",
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
            end_treatment=end_treatment,
            straight_probes=straight_probes,
            straight_fill=straight_fill,
            straight_end_mm=straight_end_mm,
            straight_span_mm=straight_span_mm,
            compute_backend=resolved_backend,
        )
        if isinstance(result, dict) and isinstance(result.get("analysis_quality"), dict):
            result["analysis_quality"].setdefault("backend", "local_ocp")
        result = _attach_fallback_note(result, fallback_reason)
        if fallback_reason and isinstance(result, dict) and isinstance(result.get("analysis_quality"), dict):
            result["analysis_quality"].setdefault("backend", "local_ocp")
            result["analysis_quality"]["backend"] = "local_ocp"
            warnings = list(result["analysis_quality"].get("warnings") or [])
            if fallback_reason not in warnings:
                warnings.append(fallback_reason)
            result["analysis_quality"]["warnings"] = warnings
        if isinstance(result, dict) and "algorithm" in result:
            result["algorithm"] = "C"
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


def analyze_tube(*args, **kwargs):
    """Dispatch to the selected engine, then run the post-measurement alarms.

    The alarm audit runs only after the measurement payload is complete
    (including canonical transform, straight-end merge and fallback notes), so
    all algorithms share the same wall-thickness check and persisted schema.
    """
    result = _analyze_tube_impl(*args, **kwargs)
    try:
        from .measurement_alarms import attach_measurement_alarms
        return attach_measurement_alarms(result)
    except Exception:  # noqa: BLE001
        logger.exception("测量后异常报警审计失败（保留原始测量结果）")
        return result


__all__ = [
    "analyze_tube",
    "analyze_stl_tube",
    "analyze_stp_tube",
    "analyze_profile_tube",
    "canonicalize_tube_file",
    "detect_end_straight_segments",
    "get_compute_backend_status",
    "gpu_tube_enabled",
    "get_gpu_tube_status",
    "normalize_compute_backend",
    "set_compute_backend",
    "set_gpu_tube_enabled",
]
