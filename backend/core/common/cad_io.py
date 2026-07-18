"""Smooth NURBS-based STEP I/O via OpenCASCADE (cadquery-ocp).

This module produces a *truly* parametric STEP file from a stack of 3D rings.
Unlike ``mesh_utils.mesh_to_step`` which writes triangulated POLYLOOP entries
(visually identical to STL when opened in CAD), this exporter builds:

  1. A periodic cubic B-spline curve through each ring (closed contour).
  2. A B-spline surface lofted through all rings via ``BRepOffsetAPI_ThruSections``
     in ``IsSolid=True`` mode (automatically caps both ends).
  3. A ``MANIFOLD_SOLID_BREP`` written through ``STEPControl_Writer``.

CAD software opens the result as continuous-curvature surfaces — no facets,
no orange-peel render artifacts.
"""
from __future__ import annotations

import logging
import os
import tempfile
from typing import List, Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)


def _import_ocp():
    """Lazy-import the OpenCASCADE bindings; returns ``None`` if missing.

    Keeping this lazy keeps unit tests on hosts without ``cadquery-ocp``
    runnable, and lets ``mesh_utils.mesh_to_step`` continue to act as
    fallback when OCP is not installed (offline or stripped-down deploy).
    """
    try:
        from OCP.gp import gp_Pnt
        from OCP.TColgp import TColgp_HArray1OfPnt
        from OCP.GeomAPI import GeomAPI_Interpolate
        from OCP.BRepBuilderAPI import (
            BRepBuilderAPI_MakeEdge,
            BRepBuilderAPI_MakeWire,
        )
        from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
        from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
        from OCP.IFSelect import IFSelect_RetDone
        return {
            "gp_Pnt": gp_Pnt,
            "TColgp_HArray1OfPnt": TColgp_HArray1OfPnt,
            "GeomAPI_Interpolate": GeomAPI_Interpolate,
            "BRepBuilderAPI_MakeEdge": BRepBuilderAPI_MakeEdge,
            "BRepBuilderAPI_MakeWire": BRepBuilderAPI_MakeWire,
            "BRepOffsetAPI_ThruSections": BRepOffsetAPI_ThruSections,
            "STEPControl_Writer": STEPControl_Writer,
            "STEPControl_AsIs": STEPControl_AsIs,
            "IFSelect_RetDone": IFSelect_RetDone,
        }
    except Exception as exc:  # pragma: no cover - module level
        logger.debug("OCP 不可用，光滑 STEP 导出无法使用: %s", exc)
        return None


def _subsample(arr: np.ndarray, step: int) -> np.ndarray:
    """Keep every ``step``-th row, always preserving first and last."""
    if step <= 1 or arr.shape[0] <= 2:
        return arr
    keep = list(range(0, arr.shape[0], step))
    if keep[-1] != arr.shape[0] - 1:
        keep.append(arr.shape[0] - 1)
    return arr[keep]


def _build_periodic_bspline_wire(
    ring: np.ndarray,
    ocp,
    angular_step: int = 1,
    tol: float = 1e-4,
):
    """Build a ``TopoDS_Wire`` with one closed periodic B-spline edge."""
    pts = _subsample(np.asarray(ring, dtype=float), max(1, int(angular_step)))
    n = pts.shape[0]
    if n < 4:
        raise ValueError(f"ring needs at least 4 points, got {n}")

    arr = ocp["TColgp_HArray1OfPnt"](1, n)
    for i in range(n):
        arr.SetValue(i + 1, ocp["gp_Pnt"](float(pts[i, 0]), float(pts[i, 1]), float(pts[i, 2])))

    interp = ocp["GeomAPI_Interpolate"](arr, True, float(tol))  # True → periodic
    interp.Perform()
    if not interp.IsDone():
        raise RuntimeError("GeomAPI_Interpolate failed for ring")
    curve = interp.Curve()

    edge = ocp["BRepBuilderAPI_MakeEdge"](curve).Edge()
    wire = ocp["BRepBuilderAPI_MakeWire"](edge).Wire()
    return wire


def rings_to_step_bspline_bytes(
    rings_3d: Sequence[np.ndarray],
    *,
    axial_subsample: int = 1,
    angular_subsample: int = 1,
    is_ruled: bool = False,
    interpolation_tol: float = 1e-4,
) -> Optional[bytes]:
    """Build a NURBS solid from stacked rings and return STEP file bytes.

    Args:
        rings_3d: ordered list of (n_angular, 3) arrays. Each ring is one
            closed cross-section; rings are stacked along the centerline.
            Index ``k`` must point to the same angular slot across all rings
            (which is what ``_resample_by_polar_angle`` guarantees).
        axial_subsample: keep every Nth ring before lofting. ThruSections
            then interpolates a continuous B-spline surface through them, so
            cutting density to e.g. 1/4 typically has no visible quality
            cost while making the STEP file 4× smaller and the build 4×
            faster. First and last ring are always kept.
        angular_subsample: same idea but along the ring perimeter. 1 keeps
            every angular sample; 2 halves it; etc.
        is_ruled: when True the loft is C0 between rings (ruled surface);
            when False (default) it is a single C2 B-spline surface — much
            smoother visually and usually preferred.
        interpolation_tol: tolerance for the per-ring B-spline interpolation
            in mm.

    Returns:
        STEP file bytes, or ``None`` if OCP is unavailable / the build
        fails. Callers should fall back to ``mesh_to_step_bytes``.
    """
    ocp = _import_ocp()
    if ocp is None:
        return None
    if not rings_3d or len(rings_3d) < 2:
        return None

    rings = list(rings_3d)
    if int(axial_subsample) > 1:
        keep = list(range(0, len(rings), int(axial_subsample)))
        if keep[-1] != len(rings) - 1:
            keep.append(len(rings) - 1)
        rings = [rings[i] for i in keep]
    if len(rings) < 2:
        return None

    try:
        wires = []
        for r in rings:
            wires.append(_build_periodic_bspline_wire(
                r, ocp,
                angular_step=int(angular_subsample),
                tol=float(interpolation_tol),
            ))

        loft = ocp["BRepOffsetAPI_ThruSections"](True, bool(is_ruled))  # IsSolid=True
        for w in wires:
            loft.AddWire(w)
        loft.Build()
        shape = loft.Shape()
        if shape.IsNull():
            return None

        # Write to a temporary STEP file then read back as bytes (the OCP
        # writer wants a path, not a file-like object).
        fd, path = tempfile.mkstemp(suffix=".step")
        os.close(fd)
        try:
            writer = ocp["STEPControl_Writer"]()
            status = writer.Transfer(shape, ocp["STEPControl_AsIs"])
            if status != ocp["IFSelect_RetDone"]:
                return None
            if writer.Write(path) != ocp["IFSelect_RetDone"]:
                return None
            with open(path, "rb") as f:
                return f.read()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    except Exception as exc:
        logger.warning("NURBS STEP 导出失败，回退到三角面 STEP: %s", exc)
        return None
