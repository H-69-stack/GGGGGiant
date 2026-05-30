"""
TP Shrink Tube Mold (抽套模) mesh generator.

Matches old FreeCAD TypeShrinkTubeMold.py geometry.

The mold is a HOLLOW SURFACE OF REVOLUTION:
  - Draw a closed 2D half-profile polygon (Z=axial mm, R=radius mm)
  - Revolve 360° around the Z axis
  - Because the axis is outside the polygon boundary (cavity wall passes
    through the axis at z=0), the revolution naturally creates a hollow bore

FreeCAD half-profile polygon:
  Outer wall (small end → large end):
    (0,0) → (0,47.5) → (5,47.5) → (T_L-27,47.5) → (T_L-27,62.5)
    → (T_L+19,62.5) → (T_L+19,T_D/2) → (T_L+9,T_D/2)
  Inner cavity (型线, reversed: large end → small end):
    (T_L+9,T_D/2) ← ... ← profile_points ← (9,T_d/2) ← (5,T_d/2) ← (0,T_d/2) ← (0,0)

The closed polygon is achieved by the cavity returning to the origin (0,0),
which matches the outer wall's starting point.
"""
import os
import io
import numpy as np
import trimesh
from config import DATA_DIR


# ─── Fixed outer-dimension constants (from old FreeCAD program) ─────────────────
_SMALL_END_OUTER_R = 47.5   # 95mm OD small-end cylinder
_LARGE_END_OUTER_R = 62.5   # 125mm OD large-end cylinder
_SMALL_END_X1 = 5.0          # small-end platform length
_LARGE_END_X0_OFFSET = 27.0  # large-end platform starts at T_L-27
_LARGE_END_X1_OFFSET = 19.0  # large-end inner→outer step: T_L+19


# ─── Surface of Revolution ─────────────────────────────────────────────────────

def _build_revolution_mesh(z_arr, r_arr, n_segments=96):
    """
    Build a surface of revolution by rotating a 2D polygon (z_arr, r_arr)
    around the Z axis.  The polygon forms a CLOSED loop.

    The revolution naturally creates a hollow surface when the polygon
    boundary passes through (or near) the axis at its ends.

    Args:
        z_arr: (N,) array of axial positions (mm).
        r_arr: (N,) array of radii (mm) at each z — may include r=0 points.
        n_segments: circumferential resolution.

    Returns:
        trimesh.Trimesh  (hollow tubular surface, open at seam)
    """
    z_arr = np.asarray(z_arr, dtype=float)
    r_arr = np.asarray(r_arr, dtype=float)

    if z_arr.shape != r_arr.shape:
        raise ValueError("z_arr and r_arr must have same length")
    if len(z_arr) < 2:
        raise ValueError("Profile must have at least 2 points")

    n_pts = len(z_arr)
    theta = np.linspace(0, 2 * np.pi, n_segments, endpoint=False)
    cos_t, sin_t = np.cos(theta), np.sin(theta)

    vertices, faces = [], []
    ring_starts = []

    for zi, ri in zip(z_arr, r_arr):
        ri = max(abs(ri), 0.01)
        ring_starts.append(len(vertices))
        for ct, st in zip(cos_t, sin_t):
            vertices.append([ct * ri, st * ri, zi])

    for k in range(n_pts - 1):
        a0 = ring_starts[k]
        b0 = ring_starts[k + 1]
        for i in range(n_segments):
            j = (i + 1) % n_segments
            faces.append([a0 + i, b0 + i, a0 + j])
            faces.append([a0 + j, b0 + i, b0 + j])

    mesh = trimesh.Trimesh(
        vertices=np.array(vertices, dtype=np.float64),
        faces=np.array(faces, dtype=np.int32),
        process=False,
    )
    mesh.merge_vertices()
    return mesh


# ─── Profile builder ─────────────────────────────────────────────────────────

def _build_mold_profile(T_L, T_d, T_D, profile_z, profile_r):
    """
    Build the full half-profile polygon arrays (Z and R) for the mold.

    Polygon traces (clockwise from origin in Z-R plane):
      1. Outer wall: origin → small-end outer → large-end outer
      2. Inner cavity: large-end inner → reversed profile → small-end inner → origin

    The cavity wall goes from r=T_D/2 at z=T_L+9 down to r=T_d/2 at z=0,
    passing through the axis at z=0.  Revolving around the Z axis at r=0
    creates a hollow bore through the mold.

    Returns:
        z_arr: (N,) array of Z coordinates
        r_arr: (N,) array of R coordinates
    """
    r_d = T_d / 2.0
    r_D = T_D / 2.0

    # ── 1. Outer wall (small end → large end) ──────────────────────────────
    outer_z = [
        0.0,                               # origin (small end, axis)
        0.0,                               # (0, 47.5)  — small end bottom
        float(_SMALL_END_X1),             # (5, 47.5)  — small end platform
        float(max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1 + 0.01)),  # (T_L-27, 47.5)
        float(max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1 + 0.01)),  # (T_L-27, 62.5) — step
        float(T_L + _LARGE_END_X1_OFFSET),  # (T_L+19, 62.5)
        float(T_L + _LARGE_END_X1_OFFSET),  # (T_L+19, T_D/2)
        float(T_L + 9.0),                  # (T_L+9, T_D/2)  — large end
    ]
    outer_r = [
        0.0,                   # (0, 0)
        float(_SMALL_END_OUTER_R),  # (0, 47.5)
        float(_SMALL_END_OUTER_R),  # (5, 47.5)
        float(_SMALL_END_OUTER_R),  # (T_L-27, 47.5)
        float(_LARGE_END_OUTER_R),  # (T_L-27, 62.5)
        float(_LARGE_END_OUTER_R),  # (T_L+19, 62.5)
        float(r_D),            # (T_L+19, T_D/2)
        float(r_D),           # (T_L+9, T_D/2)
    ]

    # ── 2. Inner cavity (型线, reversed: large end → small end → origin) ─
    # FreeCAD: points = points[::-1] — profile goes from large end back to small end
    # cx = T_L + 9 - z: reverse the profile direction
    m = len(profile_z)
    cavity_z = [float(T_L + 9.0)]   # large end cavity entrance
    cavity_r = [float(r_D)]
    for i in range(m - 1, -1, -1):
        cx = T_L + 9.0 - float(profile_z[i])
        cx = max(cx, 0.0)
        cavity_z.append(cx)
        cavity_r.append(max(float(profile_r[i]), 0.01))
    # Small end: tube exits the mold
    cavity_z.extend([9.0, float(_SMALL_END_X1), 0.0, 0.0])
    cavity_r.extend([float(r_d), float(r_d), float(r_d), 0.0])

    # ── 3. Combine: outer (origin→large end) + reversed cavity (large end→origin)
    all_z = outer_z + cavity_z[:-1]   # drop last (0,0) — duplicates outer start
    all_r = outer_r + cavity_r[:-1]

    return np.array(all_z, dtype=float), np.array(all_r, dtype=float)


# ─── STEP Export (AP214, pure Python) ─────────────────────────────────────────

def _write_step_header(f):
    f.write("ISO-10303-21;\n")
    f.write("HEADER;\n")
    f.write("FILE_DESCRIPTION(('Generated by TubeApp TP Mold Generator'),'2;1');\n")
    f.write("FILE_NAME('TPDrawMold.step','2026-05-31T00:00:00',('TubeApp'),(''),'','','');\n")
    f.write("FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\n")
    f.write("ENDSEC;\n")
    f.write("DATA;\n")


def _write_step_trailer(f):
    f.write("ENDSEC;\n")
    f.write("END-ISO-10303-21;\n")


def _next_entity_id(counter):
    counter[0] += 1
    return counter[0]


def mesh_to_step(mesh: trimesh.Trimesh, f):
    """
    Write a trimesh mesh to a STEP file (AP214 automotive schema).
    Writes as MANIFOLD_SOLID_BREP with OPEN_SHELL.
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    counter = [0]

    _write_step_header(f)

    prod_eid = _next_entity_id(counter)
    f.write(f"#{prod_eid}=PRODUCT("
            f"'TPDrawMold','TPDrawMold','Generated by TubeApp TP Mold',"
            f"#{_next_entity_id(counter)});\n")

    n_verts = len(verts)
    n_faces = len(faces)

    vert_ids = []
    for i in range(n_verts):
        eid = _next_entity_id(counter)
        vert_ids.append(eid)
        v = verts[i]
        f.write(f"#{eid}=CARTESIAN_POINT('',({v[0]:.6f},{v[1]:.6f},{v[2]:.6f}));\n")

    face_ids = []
    for i in range(n_faces):
        eid = _next_entity_id(counter)
        face_ids.append(eid)
        tri = faces[i]
        v1, v2, v3 = tri[0] + 1, tri[1] + 1, tri[2] + 1
        f.write(f"#{eid}=POLYLOOP(({vert_ids[v1-1]},{vert_ids[v2-1]},{vert_ids[v3-1]}));\n")

    bound_ids = []
    for i in range(n_faces):
        eid = _next_entity_id(counter)
        bound_ids.append(eid)
        f.write(f"#{eid}=FACE_BOUND('',#{face_ids[i]},.T.);\n")

    shell_eid = _next_entity_id(counter)
    bounds_str = ",".join(f"#{b}" for b in bound_ids)
    f.write(f"#{shell_eid}=OPEN_SHELL('',({bounds_str}));\n")

    brep_eid = _next_entity_id(counter)
    f.write(f"#{brep_eid}=MANIFOLD_SOLID_BREP('brep_1',#{shell_eid});\n")

    shape_eid = _next_entity_id(counter)
    f.write(f"#{shape_eid}=ADVANCED_BREP_SHAPE_REPRESENTATION('',"
            f"(#{brep_eid}),#{_next_entity_id(counter)});\n")

    _write_step_trailer(f)


# ─── Main Processor ─────────────────────────────────────────────────────────────

class TPMoldProcessor:
    """
    Generates a TP draw-mold (抽套模) as a hollow surface of revolution.
    Matches old FreeCAD TypeShrinkTubeMold.py exactly:
      - Draw closed 2D half-profile polygon
      - Revolve 360° around Z axis
      - Hollow bore forms naturally because the cavity wall passes through
        the axis at z=0 (small end of mold)
    """

    def __init__(self):
        self.profile_data = []   # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.T_L = None
        self.T_D = None
        self.T_d = None
        self.mesh = None

    def set_profile_data(self, profile_data: list):
        self.profile_data = list(profile_data)

    def set_tp_params(self, T_L: float, T_D: float, T_d: float):
        self.T_L = float(T_L)
        self.T_D = float(T_D)
        self.T_d = float(T_d)

    def _extract_profile(self):
        """Extract (z, r) profile curve from perimeter data."""
        if not self.profile_data:
            raise ValueError("profile_data not set")

        df_z = np.array([float(row['中心线长度(mm)']) for row in self.profile_data])
        df_p = np.array([float(row['外径周长(mm)']) for row in self.profile_data])
        df_r = df_p / (2 * np.pi)

        order = np.argsort(df_z)
        df_z, df_r = df_z[order], df_r[order]
        _, uidx = np.unique(df_z, return_index=True)
        df_z, df_r = df_z[uidx], df_r[uidx]

        z_min, z_max = df_z.min(), df_z.max()
        if z_max - z_min < 0.5:
            raise ValueError("TP segment too short")
        z_grid = np.arange(z_min, z_max + 1e-9, 0.5)
        r_grid = np.interp(z_grid, df_z, df_r, left=df_r[0], right=df_r[-1])

        return z_grid, r_grid

    def generate_model(self) -> trimesh.Trimesh:
        """Generate the hollow mold as a surface of revolution."""
        if self.T_L is None or self.T_D is None or self.T_d is None:
            raise ValueError("T_L, T_D, T_d must be set")

        profile_z, profile_r = self._extract_profile()

        z_arr, r_arr = _build_mold_profile(
            self.T_L, self.T_d, self.T_D, profile_z, profile_r
        )

        self.mesh = _build_revolution_mesh(z_arr, r_arr, n_segments=96)
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'tp_mold', 'TPDrawMold.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def export_step(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'tp_mold', 'TPDrawMold.step')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, 'w', encoding='utf-8') as f:
            mesh_to_step(self.mesh, f)
        return output_path

    def get_step_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        buf = io.StringIO()
        mesh_to_step(self.mesh, buf)
        return buf.getvalue().encode('utf-8')

    def get_stl_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        buf = io.BytesIO()
        self.mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        return buf.getvalue()
