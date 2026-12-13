"""硬模成型外径型腔统一方法（基于原始 STEP 的直接外壁提取与分型重建）。"""
from __future__ import annotations

from .engine import (
    COORDINATE_MODES,
    PARTING_MODES,
    PARTING_TOPOLOGIES,
    EnvelopeError,
    OuterCavityResult,
    build_outer_cavity,
    build_preview_payload,
    compute_tube_alignment,
    read_step_buffer,
)

__all__ = [
    "COORDINATE_MODES",
    "PARTING_MODES",
    "PARTING_TOPOLOGIES",
    "EnvelopeError",
    "OuterCavityResult",
    "build_outer_cavity",
    "build_preview_payload",
    "compute_tube_alignment",
    "read_step_buffer",
]
