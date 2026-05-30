"""
TP Shrink Tube Mold (抽套模) mesh generator.

Matches the old program's FreeCAD TypeShrinkTubeMold.py exactly.

The mold is a SOLID surface-of-revolution with a CENTRAL HOLLOW CAVITY:
  - Outer shape: two-stage cylinder (small-end OD=95mm, large-end OD=125mm)
  - Inner cavity: hollow bore defined by the profile line data (型线)
  - FreeCAD sketch half-profile (X=axial mm, Y=radius mm):
      (0,0) → (0,47.5) → (T_L-27,47.5) → (T_L-27,62.5) → (T_L+19,62.5) → (T_L+19,T_D/2)
      ↕ inner cavity (型线, reversed from large→small)
      (T_L+9,T_D/2) ← ... ← (9,T_d/2) ← (5,T_d/2) ← (0,T_d/2) ← (0,0)
  - Revolve 360° around Z axis → solid hollow mold

Parameters required:
  T_L   : TP segment length (抽管段长度, mm)  — distance from small end to large end of inner cavity
  T_d   : small-end inner diameter (抽管小端内径, mm)
  T_D   : large-end inner diameter (抽管大端内径, mm)
  profile_data: [{中心线长度(mm), 外径周长(mm)}, ...] — the inner cavity profile curve
"""
import os
import io
import numpy as np
import trimesh
from config import DATA_DIR

# ─── Fixed outer-dimension constants (from old FreeCAD program) ─────────────────
_SMALL_END_OUTER_R = 47.5   # 95mm OD small-end cylinder
_LARGE_END_OUTER_R = 62.5   # 125mm OD large-end cylinder
_SMALL_END_PLAT_LEN = 5.0   # length of small-end platform (inner→outer step)
_SMALL_END_X0 = 0.0         # small-end axial start
_SMALL_END_X1 = 5.0         # small-end platform end
_LARGE_END_X0_OFFSET = 27.0  # large-end platform starts T_L-27
_LARGE_END_X1_OFFSET = 19.0 # large-end inner→outer step: T_L+19
_Fillet_R_SMALL = 5.0       # small-end fillet radius (approximated as geometry)
_Fillet_R_LARGE = 10.0      # large-end fillet radius


# ─── Half-profile geometry ─────────────────────────────────────────────────────

def _build_half_profile(T_L, T_d, T_D, profile_pts):
    """
    Build the complete half-profile polygon for the mold cross-section.

    Coordinate system: X = axial position (mm), Y = radius (mm).
    Profile goes clockwise from (0,0):
      outer base → small-end outer → large-end outer → large-end inner
      → (reverse profile_pts) → small-end inner → outer base → close

    Returns:
        xs: (N,) array of X coordinates
        ys: (N,) array of Y coordinates (radius)
    """
    r_d = T_d / 2.0
    r_D = T_D / 2.0

    # ── 1. Build inner-cavity profile (from large end → small end) ──────────
    # profile_pts are (z, r) where z=0 at the start of the TP segment.
    # The cavity in FreeCAD goes from (T_L+9, r_D) to (9, r_d).
    # We build points from large end down to small end.
    cavity_xs = [T_L + 9.0]   # large-end cavity entrance (free end of mold)
    cavity_ys = [r_D]

    for (z, r) in profile_pts:
        cx = T_L + 9.0 - z  # reverse z: 0→T_L becomes T_L→0, offset by +9
        cx = max(cx, 0.0)   # clamp
        cavity_xs.append(cx)
        cavity_ys.append(max(r, 0.05))

    # End at small-end inner wall (where tube exits the mold)
    cavity_xs.append(9.0)
    cavity_ys.append(r_d)
    cavity_xs.append(5.0)
    cavity_ys.append(r_d)
    cavity_xs.append(0.0)
    cavity_ys.append(r_d)

    # ── 2. Small-end vertical step (inner→outer) ────────────────────────────
    # (0, r_d) → (0, 0) → (0, 47.5)
    # closes inner wall at small end + connects to outer base
    outer_xs = [0.0]
    outer_ys = [0.0]
    outer_xs.append(0.0)
    outer_ys.append(_SMALL_END_OUTER_R)

    # ── 3. Small-end outer cylinder ─────────────────────────────────────────
    # (0, 47.5) → (T_L-27, 47.5)
    outer_xs.append(_SMALL_END_X1)
    outer_ys.append(_SMALL_END_OUTER_R)
    outer_xs.append(max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1))
    outer_ys.append(_SMALL_END_OUTER_R)

    # ── 4. Transition step (small→large outer) ──────────────────────────────
    # (T_L-27, 47.5) → (T_L-27, 62.5)
    outer_xs.append(max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1 + 0.01))
    outer_ys.append(_SMALL_END_OUTER_R)
    outer_xs.append(max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1 + 0.01))
    outer_ys.append(_LARGE_END_OUTER_R)

    # ── 5. Large-end outer cylinder ─────────────────────────────────────────
    # (T_L-27, 62.5) → (T_L+19, 62.5)
    outer_xs.append(T_L + _LARGE_END_X1_OFFSET)
    outer_ys.append(_LARGE_END_OUTER_R)

    # ── 6. Large-end vertical step (outer→inner) ────────────────────────────
    # (T_L+19, 62.5) → (T_L+19, T_D/2)
    outer_xs.append(T_L + _LARGE_END_X1_OFFSET)
    outer_ys.append(r_D)

    # ── 7. Close to large-end inner entrance ────────────────────────────────
    # (T_L+19, T_D/2) → (T_L+9, T_D/2)
    outer_xs.append(T_L + 9.0)
    outer_ys.append(r_D)

    # ── Combine: outer (0→T_L+9) then cavity (T_L+9→0) ────────────────────
    # The outer profile goes from small base to large-end free end.
    # The cavity profile (cavity_xs, cavity_ys) goes from large-end free end
    # back to small-end inner wall.
    # We need: outer then reversed cavity (excluding the last point = T_L+9,r_D
    # which is already the last point of outer).
    all_xs = outer_xs + list(reversed(cavity_xs[:-1]))
    all_ys = outer_ys + list(reversed(cavity_ys[:-1]))

    return np.array(all_xs, dtype=float), np.array(all_ys, dtype=float)


# ─── Surface of Revolution ─────────────────────────────────────────────────────

def _revolve_profile(z_profile, r_profile, n_segments=96):
    """
    Build a surface-of-revolution mesh by rotating (z, r) half-profile
    around the Z axis. Produces a CLOSED solid (with caps at both ends).

    Args:
        z_profile: (N,) array of axial positions (mm).
        r_profile: (N,) array of radii (mm) at each z.
        n_segments: circumferential resolution.

    Returns:
        trimesh.Trimesh
    """
    z_arr = np.asarray(z_profile, dtype=float)
    r_arr = np.asarray(r_profile, dtype=float)
    if z_arr.shape != r_arr.shape:
        raise ValueError("z_profile and r_profile must have same length")
    if len(z_arr) < 2:
        raise ValueError("Profile must have at least 2 points")

    # Ensure monotonic z
    if z_arr[-1] < z_arr[0]:
        z_arr, r_arr = z_arr[::-1], r_arr[::-1]

    n_z = len(z_arr)
    theta = np.linspace(0, 2 * np.pi, n_segments, endpoint=False)
    cos_t, sin_t = np.cos(theta), np.sin(theta)

    vertices, faces = [], []
    ring_starts = []

    for zi, ri in zip(z_arr, r_arr):
        ri = max(ri, 0.05)
        ring_starts.append(len(vertices))
        for ct, st in zip(cos_t, sin_t):
            vertices.append([ct * ri, st * ri, zi])

    for k in range(n_z - 1):
        a0 = ring_starts[k]
        b0 = ring_starts[k + 1]
        for i in range(n_segments):
            j = (i + 1) % n_segments
            faces.append([a0 + i, b0 + i, a0 + j])
            faces.append([a0 + j, b0 + i, b0 + j])

    # Bottom cap (z = z_arr[0], r = 0)
    bc = len(vertices)
    vertices.append([0.0, 0.0, float(z_arr[0])])
    for i in range(n_segments):
        j = (i + 1) % n_segments
        faces.append([bc, ring_starts[0] + j, ring_starts[0] + i])

    # Top cap (z = z_arr[-1], r = 0)
    tc = len(vertices)
    vertices.append([0.0, 0.0, float(z_arr[-1])])
    for i in range(n_segments):
        j = (i + 1) % n_segments
        faces.append([tc, ring_starts[-1] + i, ring_starts[-1] + j])

    return trimesh.Trimesh(
        vertices=np.array(vertices, dtype=np.float64),
        faces=np.array(faces, dtype=np.int32),
        process=False,
    )


# ─── STEP Export (AP214, pure Python) ─────────────────────────────────────────

def _write_step_header(f):
    f.write("ISO-10303-21;\n")
    f.write("HEADER;\n")
    f.write("FILE_DESCRIPTION(('Generated by TubeApp TP Mold Generator'),'2;1');\n")
    f.write("FILE_NAME('TPDrawMold.step','2026-05-30T12:00:00',('TubeApp'),(''),'','','');\n")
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
    Generates a TP draw-mold (抽套模) as a solid surface of revolution.

    Geometry (matches old FreeCAD TypeShrinkTubeMold.py):
      - Outer: two-stage cylinder (small-end 95mm OD, large-end 125mm OD)
      - Inner: hollow cavity defined by perimeter profile data (型线)
      - Half-profile (X=axial mm, Y=radius mm):
          (0,0) → (0,47.5) → (T_L-27,47.5) → (T_L-27,62.5)
          → (T_L+19,62.5) → (T_L+19,T_D/2)
          ↕ inner cavity (型线, reversed from large end → small end)
          (T_L+9,T_D/2) ← ... ← (9,T_d/2) ← (5,T_d/2) ← (0,T_d/2) ← (0,0)
    """

    def __init__(self):
        self.profile_data = []   # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.T_L = None        # TP segment length (抽管段长度, mm)
        self.T_D = None        # large-end inner diameter (抽管大端内径, mm)
        self.T_d = None        # small-end inner diameter (抽管小端内径, mm)
        self.mesh = None

    def set_profile_data(self, profile_data: list):
        self.profile_data = list(profile_data)

    def set_tp_params(self, T_L: float, T_D: float, T_d: float):
        """Set TP mold parameters."""
        self.T_L = float(T_L)
        self.T_D = float(T_D)
        self.T_d = float(T_d)

    def _build_profile_pts(self):
        """
        Extract (z, r) profile curve from perimeter data.
        z = distance from start of TP segment (small end),
        r = outer radius = perimeter / (2π).
        Returns sorted list of (z, r).
        """
        if not self.profile_data:
            raise ValueError("profile_data not set")

        df_z = np.array([float(row['中心线长度(mm)']) for row in self.profile_data])
        df_p = np.array([float(row['外径周长(mm)']) for row in self.profile_data])
        df_r = df_p / (2 * np.pi)

        # Sort by z (ascending)
        order = np.argsort(df_z)
        df_z, df_r = df_z[order], df_r[order]

        # Remove duplicate z values (keep first)
        _, uidx = np.unique(df_z, return_index=True)
        df_z = df_z[uidx]
        df_r = df_r[uidx]

        # Resample to 0.5mm step
        z_min, z_max = df_z.min(), df_z.max()
        if z_max - z_min < 0.5:
            raise ValueError("TP segment too short")
        z_grid = np.arange(z_min, z_max + 1e-9, 0.5)
        r_grid = np.interp(z_grid, df_z, df_r, left=df_r[0], right=df_r[-1])

        # Convert to list of (z, r)
        return [(float(z), float(r)) for z, r in zip(z_grid, r_grid)]

    def generate_model(self) -> trimesh.Trimesh:
        """Generate the solid hollow-tube mold mesh."""
        if self.T_L is None or self.T_D is None or self.T_d is None:
            raise ValueError("T_L, T_D, T_d must be set via set_tp_params()")

        # Build inner-cavity profile curve
        profile_pts = self._build_profile_pts()

        # Build complete half-profile
        xs, ys = _build_half_profile(self.T_L, self.T_d, self.T_D, profile_pts)

        # Ensure monotonic z
        if xs[-1] < xs[0]:
            xs, ys = xs[::-1], ys[::-1]

        # Revolve
        self.mesh = _revolve_profile(xs, ys, n_segments=96)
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
