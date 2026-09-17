"""STP tube analysis engine.

Strategy: tessellate the STP shape into a triangle mesh once, then run
the exact same pipeline as the STL engine. This makes the two file
formats indistinguishable from the front-end's point of view and lets
both benefit from the multiprocessing parallelism in the STL engine.

If `cadquery` is available we use its tessellation (much higher quality
than a naive triangulation). Otherwise we fall back to `OCP`'s
`BRepMesh_IncrementalMesh` directly.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from typing import Callable, Optional

import numpy as np

from .stl_engine import analyze_stl_tube

logger = logging.getLogger(__name__)


def _progress(cb, pct: int, msg: str) -> None:
    if cb is None:
        return
    try:
        cb(int(pct), str(msg))
    except Exception:
        pass


def _tessellate_to_stl_via_cadquery(stp_path: str, stl_path: str, tolerance: float = 0.3) -> bool:
    try:
        from cadquery import Shape
        from OCP.STEPControl import STEPControl_Reader
        from OCP.IFSelect import IFSelect_RetDone
    except Exception as exc:
        logger.debug("cadquery 不可用: %s", exc)
        return False

    reader = STEPControl_Reader()
    if reader.ReadFile(stp_path) != IFSelect_RetDone:
        return False
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        return False
    cq_shape = Shape(shape)
    verts, tris = cq_shape.tessellate(tolerance, 0.2)

    # Write a binary STL using trimesh
    try:
        import trimesh
        vertices = np.array([[v.x, v.y, v.z] for v in verts], dtype=np.float32)
        faces = np.array(tris, dtype=np.int32)
        mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
        mesh.export(stl_path, file_type="stl")
        return True
    except Exception as exc:
        logger.warning("trimesh 导出 STL 失败: %s", exc)
        return False


def _tessellate_to_stl_via_ocp(stp_path: str, stl_path: str, tolerance: float = 0.3) -> bool:
    try:
        from OCP.STEPControl import STEPControl_Reader
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.BRepMesh import BRepMesh_IncrementalMesh
        from OCP.StlAPI import StlAPI_Writer
    except Exception as exc:
        logger.debug("OCP 不可用: %s", exc)
        return False

    reader = STEPControl_Reader()
    if reader.ReadFile(stp_path) != IFSelect_RetDone:
        return False
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        return False

    mesher = BRepMesh_IncrementalMesh(shape, tolerance, False, 0.2, True)
    mesher.Perform()
    if not mesher.IsDone():
        return False

    writer = StlAPI_Writer()
    # cadquery-ocp 7.7+ exposes ASCIIMode as a property; older bindings used SetASCIIMode().
    if hasattr(writer, "SetASCIIMode"):
        writer.SetASCIIMode(False)
    elif hasattr(writer, "ASCIIMode"):
        writer.ASCIIMode = False
    return bool(writer.Write(shape, stl_path))


def _tessellate_step(stp_path: str, tolerance: float = 0.3) -> Optional[str]:
    """Convert an STP file into a temporary binary STL. Returns the STL path."""
    out_fd, out_path = tempfile.mkstemp(suffix=".stl")
    os.close(out_fd)
    try:
        if _tessellate_to_stl_via_cadquery(stp_path, out_path, tolerance=tolerance):
            return out_path
        if _tessellate_to_stl_via_ocp(stp_path, out_path, tolerance=tolerance):
            return out_path
    except Exception as exc:
        logger.warning("STP→STL 失败: %s", exc)
    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except OSError:
            pass
    return None


def analyze_stp_tube(
    file_path: str,
    *,
    algorithm: str = "A",
    sparse_step_mm: float = 25.0,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    tessellation_tolerance: float = 0.3,
) -> dict:
    t0 = time.monotonic()
    try:
        file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    except OSError:
        file_size_mb = -1.0
    logger.info("analyze_stp_tube 开始: file=%s size=%.1fMB tol=%.3f",
                file_path, file_size_mb, tessellation_tolerance)

    _progress(progress_callback, 2, "读取 STP 文件...")
    stl_path = _tessellate_step(file_path, tolerance=tessellation_tolerance)
    logger.info("STP→STL tessellation 完成: stl=%s, +%.2fs",
                bool(stl_path), time.monotonic() - t0)
    if stl_path is None:
        return {"error": "STP→STL 失败，请检查是否已安装 cadquery 或 OCP"}

    try:
        _progress(progress_callback, 8, "网格化完成，开始切割分析...")
        result = analyze_stl_tube(
            stl_path,
            algorithm=algorithm,
            sparse_step_mm=sparse_step_mm,
            progress_callback=progress_callback,
        )
        if "error" not in result:
            result["tessellation_tolerance"] = tessellation_tolerance
            result["source_format"] = "stp"
        logger.info("analyze_stp_tube 完成: 总耗时 %.2fs error=%s",
                    time.monotonic() - t0, result.get("error"))
        return result
    finally:
        try:
            os.remove(stl_path)
        except OSError:
            pass
