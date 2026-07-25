"""
TP Shrink Tube Mold (抽套模) mesh generator.

Matches old FreeCAD TypeShrinkTubeMold.py geometry.

The mold is a HOLLOW SURFACE OF REVOLUTION:
  - Draw a closed 2D half-profile polygon (Z=axial mm, R=radius mm)
    that FULLY ENCLOSES the Z axis WITHOUT passing through it
  - Revolve 360° around the Z axis
  - Because the polygon surrounds the axis (axis is strictly OUTSIDE the polygon),
    the revolution naturally creates a hollow bore

FreeCAD half-profile polygon (clockwise from inner wall at small end):
  1. Inner cavity wall (small end inner edge):
       (9, T_d/2) → ...profile... → (T_L+9, T_D/2)
  2. Horizontal jump to outer wall at large end:
       (T_L+9, T_D/2) → (T_L+19, T_D/2) → (T_L+19, LARGE_R)
  3. Outer wall (large end → small end):
       (T_L+19, LARGE_R) → (T_L+27, LARGE_R) → (T_L+27, SMALL_R)
       → (5, SMALL_R) → (0, SMALL_R)
  4. Horizontal jump to inner wall at small end:
       (0, SMALL_R) → (0, T_d/2) → (5, T_d/2)
  5. Inner wall (small end → large end, reversed profile):
       (5, T_d/2) → (9, T_d/2)  ← closes back to start
"""
import os
import io
import numpy as np
import trimesh
from config import DATA_DIR
from core.common.cad_io import trimesh_to_step_bytes, rings_to_step_bspline_bytes


# ─── Fixed outer-dimension constants (from old FreeCAD program) ─────────────────
_SMALL_END_OUTER_R = 47.5   # 95mm OD small-end cylinder
_LARGE_END_OUTER_R = 62.5   # 125mm OD large-end cylinder
_SMALL_END_X1 = 5.0          # small-end platform end
_LARGE_END_X0_OFFSET = 27.0  # large-end platform starts at T_L-27
_LARGE_END_X1_OFFSET = 19.0  # large-end inner→outer step: T_L+19


# ─── Surface of Revolution ─────────────────────────────────────────────────────

def _build_revolution_mesh(z_arr, r_arr, n_segments=96):
    """
    Build a surface of revolution by rotating a 2D polygon (z_arr, r_arr)
    around the Z axis.  The polygon is a CLOSED loop that fully encloses the axis.

    Args:
        z_arr: (N,) array of axial positions (mm).
        r_arr: (N,) array of radii (mm) at each z — all > 0 (no r=0 points).
        n_segments: circumferential resolution.

    Returns:
        (trimesh.Trimesh, list[np.ndarray]): the mesh and the ordered list of
        (n_segments, 3) revolve rings. The rings feed the NURBS STEP exporter
        so a TP mold ships as a few-KB parametric surface instead of a
        20-60 MB triangulated STEP.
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
    rings_3d = []

    for zi, ri in zip(z_arr, r_arr):
        ri = max(abs(ri), 0.01)
        ring_starts.append(len(vertices))
        ring_pts = []
        for ct, st in zip(cos_t, sin_t):
            p = [ct * ri, st * ri, zi]
            vertices.append(p)
            ring_pts.append(p)
        rings_3d.append(np.array(ring_pts, dtype=float))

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
    return mesh, rings_3d


# ─── Polygon builder ─────────────────────────────────────────────────────────

def _build_mold_polygon(T_L, T_d, T_D, profile_z, profile_r):
    """
    Build the closed half-profile polygon (Z, R) that fully encloses the Z axis.

    Polygon trace (clockwise):
      1. Inner wall: (9, T_d/2) → ... profile reversed ... → (T_L+9, T_D/2)
      2. Jump to outer wall at large end:
           (T_L+9, T_D/2) → (T_L+19, T_D/2) → (T_L+19, LARGE_R)
      3. Outer wall (large end → small end):
           (T_L+19, LARGE_R) → (T_L+27, LARGE_R)
           → (T_L+27, SMALL_R) → (5, SMALL_R) → (0, SMALL_R)
      4. Jump to inner wall at small end:
           (0, SMALL_R) → (0, T_d/2) → (5, T_d/2)
      5. Inner wall back to start:
           (5, T_d/2) → (9, T_d/2)  ← closes polygon

    All radii are strictly > 0. The polygon encloses the axis (r=0) entirely.
    """
    r_d = T_d / 2.0
    r_D = T_D / 2.0

    # ── 1. Inner wall: start at small end, follow profile to large end ────────
    # Profile goes from z=0 (small end of TP segment) to z=T_L (large end).
    # We reverse it (large→small) and offset by +9 to get cavity wall coordinates.
    m = len(profile_z)
    inner_z = [float(T_L + 9.0)]   # large end cavity entrance
    inner_r = [float(r_D)]
    for i in range(m - 1, -1, -1):
        cx = T_L + 9.0 - float(profile_z[i])
        cx = max(cx, 0.0)
        inner_z.append(cx)
        inner_r.append(max(float(profile_r[i]), 0.01))

    # ── 2. Jump to outer wall at large end ────────────────────────────────────
    jump_z = [
        float(T_L + _LARGE_END_X1_OFFSET),   # (T_L+19, T_D/2)
        float(T_L + _LARGE_END_X1_OFFSET),   # (T_L+19, LARGE_R)
    ]
    jump_r = [float(r_D), float(_LARGE_END_OUTER_R)]

    # ── 3. Outer wall: large end → small end ─────────────────────────────────
    outer_z = [
        float(T_L + _LARGE_END_X0_OFFSET),   # (T_L+27, LARGE_R)
        float(T_L + _LARGE_END_X0_OFFSET),   # (T_L+27, SMALL_R)
        float(_SMALL_END_X1),                # (5, SMALL_R)
        0.0,                                  # (0, SMALL_R)
    ]
    outer_r = [
        float(_LARGE_END_OUTER_R),
        float(_SMALL_END_OUTER_R),
        float(_SMALL_END_OUTER_R),
        float(_SMALL_END_OUTER_R),
    ]

    # ── 4. Jump to inner wall at small end ────────────────────────────────────
    jump_back_z = [0.0, 0.0, float(_SMALL_END_X1)]   # (0, SMALL_R)→(0,T_d/2)→(5,T_d/2)
    jump_back_r = [float(_SMALL_END_OUTER_R), float(r_d), float(r_d)]

    # ── 5. Inner wall: small end back to start ───────────────────────────────
    # From (5, T_d/2) back to (9, T_d/2) — the inner wall at small end
    inner_return_z = [float(_SMALL_END_X1), 9.0]   # (5, T_d/2) → (9, T_d/2)
    inner_return_r = [float(r_d), float(r_d)]

    # ── Combine all segments ───────────────────────────────────────────────────
    all_z = (inner_z + jump_z + outer_z + jump_back_z + inner_return_z)
    all_r = (inner_r + jump_r + outer_r + jump_back_r + inner_return_r)

    return np.array(all_z, dtype=float), np.array(all_r, dtype=float)


# ─── STEP Export via OpenCASCADE (CAD-compatible B-rep) ──────────────────────


# ─── Main Processor ─────────────────────────────────────────────────────────────

class TPMoldProcessor:
    """
    Generates a TP draw-mold (抽套模) as a hollow surface of revolution.
    Matches old FreeCAD TypeShrinkTubeMold.py exactly.

    Key difference from old implementation:
      The polygon does NOT pass through the axis (r=0).
      Instead it fully encloses the axis, so revolving naturally creates a hollow bore.
    """

    def __init__(self):
        self.profile_data = []   # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.T_L = None
        self.T_D = None
        self.T_d = None
        self.mesh = None
        # 3D revolve rings stashed by generate_model for the NURBS STEP
        # exporter (true parametric surface, a few KB) — avoids triangulating
        # the mold into a 20-60 MB STEP.
        self._rings_3d = None
        # Axial re-sampling step (mm) used when interpolating the user-supplied
        # perimeter profile onto a uniform grid before revolving. Defaults to
        # 1.0 mm to match ``core.rfm.processors.BellingProcessor.resample_step_mm`` —
        # the previous hard-coded 0.5 mm step doubled mesh face counts (and STEP
        # file size) compared with the RFM module for no visible benefit on a
        # revolved surface of revolution. Override before calling
        # ``generate_model()`` if a finer mesh is needed.
        self.resample_step_mm = 1.0

    def set_profile_data(self, profile_data: list):
        self.profile_data = list(profile_data)

    def set_tp_params(self, T_L: float, T_D: float, T_d: float):
        self.T_L = float(T_L)
        self.T_D = float(T_D)
        self.T_d = float(T_d)

    def _extract_profile(self):
        """Extract (z, r) profile curve from perimeter data.

        Uses ``self.resample_step_mm`` as the axial interpolation grid
        spacing (default 1.0 mm; aligned with RFM's ``BellingProcessor``
        so mesh face counts and STEP file sizes match across modules).
        """
        if not self.profile_data:
            raise ValueError("profile_data not set")

        df_z = np.array([float(row['中心线长度(mm)']) for row in self.profile_data])
        df_p = np.array([float(row['外径周长(mm)']) for row in self.profile_data])
        df_r = df_p / (2 * np.pi)

        order = np.argsort(df_z)
        df_z, df_r = df_z[order], df_r[order]
        _, uidx = np.unique(df_z, return_index=True)
        df_z, df_r = df_z[uidx], df_r[uidx]

        step = float(self.resample_step_mm) if float(self.resample_step_mm) > 0 else 1.0
        z_min, z_max = df_z.min(), df_z.max()
        if z_max - z_min < step:
            raise ValueError("TP segment too short")
        z_grid = np.arange(z_min, z_max + 1e-9, step)
        r_grid = np.interp(z_grid, df_z, df_r, left=df_r[0], right=df_r[-1])

        return z_grid, r_grid

    def generate_model(self) -> trimesh.Trimesh:
        """Generate the hollow mold as a surface of revolution."""
        if self.T_L is None or self.T_D is None or self.T_d is None:
            raise ValueError("T_L, T_D, T_d must be set")

        profile_z, profile_r = self._extract_profile()

        z_arr, r_arr = _build_mold_polygon(
            self.T_L, self.T_d, self.T_D, profile_z, profile_r
        )

        self.mesh, self._rings_3d = _build_revolution_mesh(z_arr, r_arr, n_segments=96)
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'tp_mold', 'TPDrawMold.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def _step_bytes(self) -> bytes:
        """Return the mold as CAD-loadable STEP bytes.

        Prefers a true NURBS shell built from the revolve rings — small,
        parametric, opens in every CAD app. ``is_solid=False`` keeps the bore
        open (the mold is a hollow surface of revolution, matching the
        un-capped mesh).

        NURBS loft mode matters for robustness: B-spline (C2, is_ruled=False)
        fails on profiles with curvature/steps (the loft or the STEP write
        returns None), which used to fall back to a full-mesh triangular
        STEP that takes ~90s and ~600MB for a 628mm mold. Ruled (C0,
        is_ruled=True) succeeds where B-spline fails, so it is tried first;
        B-spline is the second try (smaller when it works). Only if both
        fail do we fall back to a *capped* triangular B-rep so a
        pathological profile can never trigger the multi-minute export again.
        """
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if self._rings_3d:
            for is_ruled in (True, False):
                try:
                    step_bytes = rings_to_step_bspline_bytes(
                        self._rings_3d,
                        axial_subsample=8,
                        angular_subsample=2,
                        is_ruled=is_ruled,
                        is_solid=False,
                    )
                    if step_bytes:
                        return step_bytes
                except Exception:
                    pass
        # Last-resort triangular B-rep. The full mold mesh writes ~4.8KB/face,
        # so a 120k-face mold is ~600MB / ~90s — cap the face count first.
        mesh = self.mesh
        _MAX_TRI_FACES = 15000
        if len(mesh.faces) > _MAX_TRI_FACES:
            stride = int(np.ceil(len(mesh.faces) / _MAX_TRI_FACES))
            mesh = trimesh.Trimesh(
                vertices=mesh.vertices, faces=mesh.faces[::stride], process=False)
        step_bytes = trimesh_to_step_bytes(mesh)
        if step_bytes is None:
            raise RuntimeError("OCP STEP 写出器不可用或构建失败")
        return step_bytes

    def export_step(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'tp_mold', 'TPDrawMold.step')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, 'wb') as f:
            f.write(self._step_bytes())
        return output_path

    def get_step_bytes(self) -> bytes:
        return self._step_bytes()

    def get_stl_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        buf = io.BytesIO()
        self.mesh.export(file_obj=buf, file_type='stl')
        buf.seek(0)
        return buf.getvalue()
