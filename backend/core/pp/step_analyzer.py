"""STEP file reading and bounding-box helpers (OCP optional).

The brute-force centerline / cross-section analysis chain that used to
live in this module has been removed; STEP analysis is now handled by
``core.pp.tube.stp_engine``.  Only the small read-only API that the HTTP
layer still imports is kept here.

The OCP import block below is intentionally kept unchanged so that
``OCP_AVAILABLE`` detection keeps its previous semantics.
"""

import numpy as np
# OCP (PythonOCC / cadquery) is optional — only needed for STP analysis
OCP_AVAILABLE = False
try:
    from OCP.STEPControl import STEPControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.gp import gp_Pln, gp_Ax3, gp_Pnt, gp_Dir, gp_Trsf, gp_Ax1, gp_Vec
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.gp import gp_Lin
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GeomAdaptor import GeomAdaptor_Curve
    from OCP.TColgp import TColgp_Array1OfPnt
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.GeomLProp import GeomLProp_CurveTool
    OCP_AVAILABLE = True
except ImportError:
    pass

def read_step(filepath: str):
    """Read a STEP file and return the TopoDS_Shape."""
    reader = STEPControl_Reader()
    status = reader.ReadFile(filepath)
    if status != IFSelect_RetDone:
        raise ValueError(f"Failed to read STEP file: {filepath}")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError("STEP file produced null shape")
    return shape


def get_bounding_box(shape):
    """Return (xmin, ymin, zmin, xmax, ymax, zmax) from shape vertices."""
    bbox = Bnd_Box()
    BRepBndLib.Add_s(shape, bbox)
    xmin, ymin, zmin, xmax, ymax, zmax = bbox.Get()

    # If bbox is uninitialized (±1e100), compute from sample points instead
    if xmax - xmin > 1e50 or ymax - ymin > 1e50 or zmax - zmin > 1e50:
        pts = _sample_points(shape, max_points=10000)
        if pts is not None and len(pts) > 0:
            xmin, ymin, zmin = pts.min(axis=0)
            xmax, ymax, zmax = pts.max(axis=0)

    return xmin, ymin, zmin, xmax, ymax, zmax


def _sample_points(shape, max_points: int = 5000) -> np.ndarray:
    """Sample points from the shape for PCA analysis.

    Uses edge midpoints and vertices to get a better representation of the
    shape's geometry, since STEP B-rep models may have few vertices on
    smooth curved surfaces.
    """
    pts = []
    seen = set()

    def _add(x, y, z):
        key = (round(x, 3), round(y, 3), round(z, 3))
        if key not in seen:
            seen.add(key)
            pts.append([x, y, z])

    # Sample vertices
    v_exp = TopExp_Explorer(shape, TopAbs_VERTEX)
    while v_exp.More():
        v = TopoDS.Vertex_s(v_exp.Current())
        pnt = BRep_Tool.Pnt_s(v)
        _add(pnt.X(), pnt.Y(), pnt.Z())
        v_exp.Next()
        if len(pts) >= max_points:
            break

    # Sample edge midpoints
    if len(pts) < max_points:
        e_exp = TopExp_Explorer(shape, TopAbs_EDGE)
        while e_exp.More():
            edge = TopoDS.Edge_s(e_exp.Current())
            from OCP.BRepAdaptor import BRepAdaptor_Curve
            from OCP.GCPnts import GCPnts_UniformAbscissa
            adaptor = BRepAdaptor_Curve(edge)
            umin = adaptor.FirstParameter()
            umax = adaptor.LastParameter()
            # Sample midpoint and quartile points
            for frac in [0.25, 0.5, 0.75]:
                u = umin + frac * (umax - umin)
                p = adaptor.Value(u)
                _add(p.X(), p.Y(), p.Z())
                if len(pts) >= max_points:
                    break
            e_exp.Next()
            if len(pts) >= max_points:
                break

    return np.array(pts) if pts else None
