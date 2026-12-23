"""一体化流水线 · 外径形腔新路线（直接基于原始 STEP 提取外壁与分型重建，固定对齐坐标）。"""
from __future__ import annotations

import os
import time
from typing import Any, Optional

try:
    from .. import orchestrator, route_prefs, settings
    from ..contracts import ModelSpec, PipelineContext, RouteResult
except Exception:  # pragma: no cover
    from core.entity import orchestrator, route_prefs, settings  # type: ignore
    from core.entity.contracts import ModelSpec, PipelineContext, RouteResult  # type: ignore

__all__ = ["ROUTE", "available", "run"]

ROUTE = "c1"


def available() -> bool:
    try:
        from core.rfm.outer_envelope import build_outer_cavity  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _find_source_step(spec: ModelSpec, ctx: Optional[PipelineContext]) -> str:
    src_dir = getattr(ctx, "src_dir", None) or str(settings.SRC_PARTS_DIR)
    step_map = orchestrator.scan_step_files(src_dir)
    if spec.part not in step_map:
        raise FileNotFoundError(
            f"未找到件号 {spec.part} 的原始 STEP 文件（搜索目录：{src_dir}）"
        )
    return step_map[spec.part]


def run(spec: ModelSpec, ctx: Optional[PipelineContext] = None) -> RouteResult:
    from core.rfm.outer_envelope import EnvelopeError, build_outer_cavity

    started = time.perf_counter()
    logs: list[str] = []
    log_cb = ctx.log if (ctx is not None and callable(ctx.log)) else None

    def _log(msg: str) -> None:
        logs.append(str(msg))
        if log_cb is not None:
            try:
                log_cb(f"[{spec.part}/outer_envelope] {msg}")
            except Exception:  # noqa: BLE001
                pass

    options = getattr(ctx, "options", None) if ctx is not None else None
    prefs = options.get("route_prefs") if isinstance(options, dict) else None
    spref = route_prefs.resolve_shaping_pref(prefs, spec.part, spec.key)
    parting_mode = spref["parting_mode"]
    parting_topology = spref["parting_topology"]
    parting_angle = float(spref["parting_angle"])

    try:
        src_step = _find_source_step(spec, ctx)
        res = build_outer_cavity(
            src_step,
            parting=parting_mode,
            angle=parting_angle,
            parting_topology=parting_topology,
            coordinates="aligned",
            progress=_log,
            include_preview=False,
        )
    except (EnvelopeError, FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        return RouteResult(
            part=spec.part,
            key=spec.key,
            route=ROUTE,
            status="error",
            error=str(exc),
            seconds=round(time.perf_counter() - started, 3),
            logs=logs,
        )

    out_step = spec.out_path(ROUTE)
    os.makedirs(os.path.dirname(out_step), exist_ok=True)
    with open(out_step, "wb") as stream:
        stream.write(res.step_bytes)

    mode_text = {
        "ab": "1-2 最长竖直线段",
        "cd": f"C-D 斜对角({parting_angle:g}°)",
        "none": "仅外壁实体",
    }.get(res.parting_mode, res.parting_mode)
    topo_text = {"three": "三面实体", "four": "四面实体", "exact": "保留原曲面"}.get(str(res.parting_topology), "")
    label = f"{mode_text} · {topo_text}（对齐坐标）" if topo_text else f"{mode_text}（对齐坐标）"

    meta: dict[str, Any] = res.metadata_dict()
    meta["source_step"] = src_step

    return RouteResult(
        part=spec.part,
        key=spec.key,
        route=ROUTE,
        status="ok",
        step=out_step,
        volume_mm3=round(float(res.output_volume_mm3), 3),
        ref_volume_mm3=round(float(res.source_volume_mm3), 3),
        faces=res.output_faces,
        edges=res.output_edges,
        solids=1,
        free_edges=0,
        parting_edges=res.parting_edges,
        valid=True,
        bbox=[
            [res.bbox[0], res.bbox[1], res.bbox[2]],
            [res.bbox[3], res.bbox[4], res.bbox[5]],
        ]
        if len(res.bbox) == 6
        else None,
        direction="aligned",
        direction_label=label,
        rule="outer_envelope",
        seconds=round(time.perf_counter() - started, 3),
        logs=logs,
        artifacts=meta,
        problems=[],
    )
