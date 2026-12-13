"""一体化流水线 · 成型芯轴新路线（基于原始 STEP 提取内腔并重建 3 面连续侧壁，对齐坐标）。"""
from __future__ import annotations

import os
import time
from typing import Any, Optional

try:
    from .. import orchestrator, settings
    from ..contracts import ModelSpec, PipelineContext, RouteResult
except Exception:  # pragma: no cover
    from core.entity import orchestrator, settings  # type: ignore
    from core.entity.contracts import ModelSpec, PipelineContext, RouteResult  # type: ignore

__all__ = ["ROUTE", "available", "run"]

ROUTE = "c1"


def available() -> bool:
    try:
        from core.rfm.mandrel import build_mandrel_solid  # noqa: F401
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
    from core.rfm.mandrel import MandrelError, build_mandrel_solid

    started = time.perf_counter()
    logs: list[str] = []
    log_cb = ctx.log if (ctx is not None and callable(ctx.log)) else None

    def _log(msg: str) -> None:
        logs.append(str(msg))
        if log_cb is not None:
            try:
                log_cb(f"[{spec.part}/mandrel] {msg}")
            except Exception:  # noqa: BLE001
                pass

    try:
        src_step = _find_source_step(spec, ctx)
        res = build_mandrel_solid(
            src_step,
            coordinates="aligned",
            progress=_log,
            include_preview=False,
        )
    except (MandrelError, FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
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

    meta: dict[str, Any] = res.metadata_dict()
    meta["source_step"] = src_step

    return RouteResult(
        part=spec.part,
        key=spec.key,
        route=ROUTE,
        status="ok",
        step=out_step,
        volume_mm3=round(float(res.volume_mm3), 3),
        ref_volume_mm3=None,
        faces=res.faces,
        edges=res.edges,
        solids=1,
        free_edges=0,
        parting_edges=0,
        valid=True,
        bbox=[
            [res.bbox[0], res.bbox[1], res.bbox[2]],
            [res.bbox[3], res.bbox[4], res.bbox[5]],
        ]
        if len(res.bbox) == 6
        else None,
        direction="aligned",
        direction_label="整面芯轴 · 3面连续侧壁（对齐坐标）",
        rule="mandrel",
        seconds=round(time.perf_counter() - started, 3),
        logs=logs,
        artifacts=meta,
        problems=[],
    )
