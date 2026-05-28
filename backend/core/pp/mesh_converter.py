"""Convert STEP/B-rep shapes to triangle mesh for Three.js rendering.

Uses CadQuery's tessellation (which internally uses Open CASCADE's
BRepMesh_IncrementalMesh) to produce vertices and triangle indices.
"""

CADQUERY_AVAILABLE = False
try:
    from cadquery import Shape
    CADQUERY_AVAILABLE = True
except ImportError:
    pass


def shape_to_mesh(shape, tolerance: float = 0.3, angular_tolerance: float = 0.2) -> dict:
    """Convert a TopoDS_Shape to a mesh dict for Three.js.

    Args:
        shape: TopoDS_Shape from OCP
        tolerance: Maximum mesh edge length (mm). Smaller = finer mesh.
        angular_tolerance: Maximum angular deviation (rad). Smaller = smoother curves.

    Returns:
        dict with 'vertices' (flat Float32 list), 'faces' (flat Int list),
        'vertex_count', 'face_count'
    """
    if not CADQUERY_AVAILABLE:
        raise ImportError("cadquery is required for shape_to_mesh")

    cq_shape = Shape(shape)
    verts, tris = cq_shape.tessellate(tolerance, angular_tolerance)

    vertices_flat = []
    for v in verts:
        vertices_flat.extend([v.x, v.y, v.z])

    faces_flat = []
    for t in tris:
        faces_flat.extend([t[0], t[1], t[2]])

    return {
        "vertices": vertices_flat,
        "faces": faces_flat,
        "vertex_count": len(verts),
        "face_count": len(tris),
    }
