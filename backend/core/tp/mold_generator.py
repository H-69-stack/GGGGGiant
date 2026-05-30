"""
TP Shrink Tube Mold (抽套模) mesh generator.

Geometry (matches old FreeCAD TypeShrinkTubeMold.py):
  The mold is a HOLLOW SOLID constructed via CSG boolean difference:
    outer_shell_solid - inner_cavity_solid = hollow mold

  Outer shell (two-stage cylinder):
    - Small-end cylinder: r=47.5mm (95mm OD), length=5mm
    - Transition zone: r=47.5→62.5mm step, length=27mm
    - Large-end cylinder: r=62.5mm (125mm OD), length=T_L+19mm
    - Small-end bottom: solid disc r=47.5mm
    - Large-end face: annular ring r=T_D/2→62.5mm

  Inner cavity (型线):
    - Profile curve defines the hollow bore from small-end to large-end
    - Top/bottom closed with end caps

  Z-axis revolution of the cavity profile naturally creates the hollow because
  the profile passes through the axis (r=0) at the ends.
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


# ─── Boolean mesh assembly ──────────────────────────────────────────────────────

def _union_all(meshes, engine='manifold'):
    """
    Boolean union of a list of meshes.
    Returns a single watertight mesh (or None on failure).
    """
    if not meshes:
        return None
    result = meshes[0]
    for m in meshes[1:]:
        try:
            result = result.union(m, engine=engine)
        except Exception:
            return None
    return result


# ─── Outer shell solid builder ────────────────────────────────────────────────

def _build_outer_shell_solid(T_L, T_D):
    """
    Build a watertight solid for the outer mold shell.
    Assembled from primitives via boolean union.
    """
    r_D = T_D / 2.0
    transition_z1 = max(T_L - _LARGE_END_X0_OFFSET, _SMALL_END_X1 + 0.01)

    parts = [
        # Small-end cylinder (r=47.5, height=5)
        _translate(trimesh.creation.cylinder(
            radius=_SMALL_END_OUTER_R, height=_SMALL_END_X1, sections=96),
            z=_SMALL_END_X1 / 2),

        # Transition section: r=47.5 constant from z=5 to z=T_L-27
        _translate(trimesh.creation.cylinder(
            radius=_SMALL_END_OUTER_R,
            height=max(transition_z1 - _SMALL_END_X1, 0.0),
            sections=96),
            z=_SMALL_END_X1 + (transition_z1 - _SMALL_END_X1) / 2),

        # Taper step: annular ring r=47.5→62.5
        _translate(trimesh.creation.annulus(
            r_min=_SMALL_END_OUTER_R, r_max=_LARGE_END_OUTER_R,
            height=0.1, sections=96),
            z=transition_z1 - 0.05),

        # Large-end outer cylinder (r=62.5, from z=T_L-27 to z=T_L+19)
        _translate(trimesh.creation.cylinder(
            radius=_LARGE_END_OUTER_R,
            height=max(T_L + _LARGE_END_X1_OFFSET - transition_z1, 0.0),
            sections=96),
            z=transition_z1 + (T_L + _LARGE_END_X1_OFFSET - transition_z1) / 2),

        # Large-end annular face cap: annular ring r=r_D→62.5 at z=T_L+19
        _translate(trimesh.creation.annulus(
            r_min=r_D, r_max=_LARGE_END_OUTER_R,
            height=0.1, sections=96),
            z=T_L + _LARGE_END_X1_OFFSET - 0.05),

        # Small-end bottom cap: solid disc r=47.5 at z=0
        _translate(trimesh.creation.annulus(
            r_min=0.0, r_max=_SMALL_END_OUTER_R,
            height=0.1, sections=96),
            z=-0.05),
    ]

    return _union_all(parts)


# ─── Inner cavity solid builder ────────────────────────────────────────────────

def _build_inner_cavity_solid(T_L, T_d, T_D, profile_pts):
    """
    Build a watertight solid for the inner cavity bore.
    Uses a main tapered cylinder approximated from profile data + end caps.
    """
    r_d = T_d / 2.0
    r_D = T_D / 2.0
    parts = []

    # Build z and r arrays from profile data
    if profile_pts:
        seg_z = [0.0]
        seg_r = [r_d]
        for (z, r) in profile_pts:
            cx = T_L + 9.0 - z
            cx = max(cx, 0.0)
            seg_z.append(cx)
            seg_r.append(max(r, 0.05))
        seg_z.extend([9.0, 5.0, 0.0])
        seg_r.extend([r_d, r_d, r_d])

        # Merge consecutive duplicates
        merged_z, merged_r = [seg_z[0]], [seg_r[0]]
        for z, r in zip(seg_z[1:], seg_r[1:]):
            if abs(z - merged_z[-1]) > 0.05:
                merged_z.append(z)
                merged_r.append(r)
            else:
                merged_r[-1] = r

        # Build cylindrical segments
        for i in range(len(merged_z) - 1):
            z0, z1 = merged_z[i], merged_z[i + 1]
            r0, r1 = merged_r[i], merged_r[i + 1]
            dz = z1 - z0
            if dz < 0.05:
                continue
            avg_r = (r0 + r1) / 2.0
            cyl = trimesh.creation.cylinder(radius=avg_r, height=dz, sections=96)
            cyl = _translate(cyl, z=z0 + dz / 2)
            parts.append(cyl)
    else:
        # Fallback: simple tapered tube
        main_height = T_L + 9.0
        avg_r = (r_d + r_D) / 2.0
        cyl = trimesh.creation.cylinder(radius=avg_r, height=main_height, sections=96)
        cyl = _translate(cyl, z=main_height / 2)
        parts.append(cyl)

    # Bottom cap: solid disc r=r_d at z=0
    parts.append(_translate(
        trimesh.creation.annulus(r_min=0.0, r_max=r_d, height=0.1, sections=96),
        z=-0.05))

    # Top cap: solid disc r=r_D at z=T_L+9
    parts.append(_translate(
        trimesh.creation.annulus(r_min=0.0, r_max=r_D, height=0.1, sections=96),
        z=T_L + 9.0 - 0.05))

    return _union_all(parts)


def _translate(mesh, x=0.0, y=0.0, z=0.0):
    """Translate mesh by (x, y, z)."""
    m = mesh.copy()
    m.apply_translation([x, y, z])
    return m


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
    """Write a trimesh mesh to a STEP file (AP214 automotive schema)."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    counter = [0]

    _write_step_header(f)

    prod_eid = _next_entity_id(counter)
    f.write(f"#{prod_eid}=PRODUCT("
            f"'TPDrawMold','TPDrawMold','Generated by TubeApp TP Mold',"
            f"#{_next_entity_id(counter)});\n")

    vert_ids = []
    for i in range(len(verts)):
        eid = _next_entity_id(counter)
        vert_ids.append(eid)
        v = verts[i]
        f.write(f"#{eid}=CARTESIAN_POINT('',({v[0]:.6f},{v[1]:.6f},{v[2]:.6f}));\n")

    face_ids = []
    for i in range(len(faces)):
        eid = _next_entity_id(counter)
        face_ids.append(eid)
        tri = faces[i]
        v1, v2, v3 = tri[0] + 1, tri[1] + 1, tri[2] + 1
        f.write(f"#{eid}=POLYLOOP(({vert_ids[v1-1]},{vert_ids[v2-1]},{vert_ids[v3-1]}));\n")

    bound_ids = []
    for i in range(len(faces)):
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
    Generates a hollow TP draw-mold (抽套模) via CSG boolean difference:
      outer_shell_solid - inner_cavity_solid = hollow mold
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

    def _build_profile_pts(self):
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

        return [(float(z), float(r)) for z, r in zip(z_grid, r_grid)]

    def generate_model(self) -> trimesh.Trimesh:
        """Generate the hollow mold via CSG boolean difference."""
        if self.T_L is None or self.T_D is None or self.T_d is None:
            raise ValueError("T_L, T_D, T_d must be set")

        profile_pts = self._build_profile_pts()

        # ── Outer shell solid ────────────────────────────────────────────────
        outer_solid = _build_outer_shell_solid(self.T_L, self.T_D)

        # ── Inner cavity solid ─────────────────────────────────────────────
        inner_solid = _build_inner_cavity_solid(
            self.T_L, self.T_d, self.T_D, profile_pts
        )

        # ── CSG: outer - inner → hollow mold ────────────────────────────────
        self.mesh = outer_solid.difference(inner_solid, engine='manifold')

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
