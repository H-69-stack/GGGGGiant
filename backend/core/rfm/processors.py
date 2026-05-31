"""
RFM (Rigid Film Forming) processors.
All four algorithms are ported from the old Streamlit program:
  13_rfm_belling.py  – 扩口芯轴旋转体
  14_rfm_bending.py  – 压弯圆形/椭圆截面管件
  15_rfm_flattening.py – 压扁椭圆截面管件（压扁段+过渡段+圆形段）
  16_rfm_shaping.py   – 成型模具（外壁形腔+实心内壁）
"""
import os
import io
import numpy as np
import trimesh
from config import DATA_DIR
from core.common.mesh_utils import mesh_to_step_bytes


# ─── Shared helpers ───────────────────────────────────────────────────────────

def ellipse_params_from_perimeter(perimeter: float, short_axis: float = None) -> tuple:
    """Return (a, b) ellipse semi-axes from perimeter and short axis length."""
    from scipy.optimize import fsolve

    if short_axis is not None:
        b = short_axis / 2.0
        def eq(a):
            h = ((a - b) / (a + b)) ** 2
            p = np.pi * (a + b) * (1 + 3 * h / (10 + np.sqrt(4 - 3 * h)))
            return p - perimeter
        a0 = b * 1.5
        try:
            a = fsolve(eq, a0, full_output=False)[0]
            a = max(a, b)
        except Exception:
            a = perimeter / (2 * np.pi)
    else:
        a = perimeter / (2 * np.pi)
        b = a
    return a, b


def create_circle_section(radius: float, n: int = 32) -> np.ndarray:
    theta = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([radius * np.cos(theta), radius * np.sin(theta)])


def create_ellipse_section(a: float, b: float, n: int = 32) -> np.ndarray:
    theta = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.column_stack([a * np.cos(theta), b * np.sin(theta)])


def make_local_frame(direction: np.ndarray):
    """Return orthonormal (u, v) basis for a tube section at `direction`."""
    direction = np.asarray(direction, dtype=float)
    norm = np.linalg.norm(direction)
    if norm < 1e-8:
        direction = np.array([0.0, 0.0, 1.0])
    else:
        direction = direction / norm

    if abs(direction[2]) > 0.9:
        u = np.array([1.0, 0.0, 0.0])
    else:
        u = np.array([0.0, 0.0, 1.0])
    v = np.cross(direction, u)
    vn = np.linalg.norm(v)
    if vn < 1e-8:
        v = np.array([1.0, 0.0, 0.0])
    else:
        v = v / vn
    u = np.cross(v, direction)
    un = np.linalg.norm(u)
    if un > 1e-8:
        u = u / un
    return u, v


def loft_sections(centerline: np.ndarray, sections: list, closed: bool = True) -> trimesh.Trimesh:
    """
    Create a mesh by lofting `sections` (list of (n,3) point arrays) along `centerline`.
    Assumes each section is already positioned in 3D.
    """
    n_sections = len(sections)
    n_pts = len(sections[0])
    vertices, faces = [], []

    # Build vertex rings
    for i, sec in enumerate(sections):
        for p in sec:
            vertices.append(p)

    # Side faces
    for i in range(n_sections - 1):
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            a = i * n_pts + j
            b = i * n_pts + j1
            c = (i + 1) * n_pts + j
            d = (i + 1) * n_pts + j1
            faces.append([a, c, b])
            faces.append([b, c, d])

    # Bottom cap
    if closed:
        center = sections[0].mean(axis=0)
        ci = len(vertices)
        vertices.append(center)
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            faces.append([ci, j, j1])

    # Top cap
    if closed:
        center = sections[-1].mean(axis=0)
        ci = len(vertices)
        vertices.append(center)
        base = (n_sections - 1) * n_pts
        for j in range(n_pts):
            j1 = (j + 1) % n_pts
            faces.append([ci, base + j1, base + j])

    mesh = trimesh.Trimesh(vertices=np.array(vertices), faces=np.array(faces))
    mesh.remove_duplicate_faces()
    mesh.remove_degenerate_faces()
    mesh.fix_normals()
    return mesh


# ─── Belling ─────────────────────────────────────────────────────────────────

class BellingProcessor:
    """扩口 – generates a mandrel (芯轴) model as a surface of revolution.

    Algorithm (from 13_rfm_belling.py):
      1. Take perimeter data from PP session, slice to [0, belling_length].
      2. r(z) = perimeter(z) / (2π), resample at resample_step.
      3. Rotate r(z) around Z axis (96 segments).
      4. Cap both ends → closed STL.
    """

    def __init__(self):
        self.centerline = None          # (N,3)
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.belling_length = 200.0     # mm
        self.wall_thickness = 2.0      # mm
        self.length_allowance = 0.0    # mm
        self.mesh = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def generate_model(self) -> trimesh.Trimesh:
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        # Sort by length
        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]

        # De-duplicate: keep last entry per z
        _, uidx = np.unique(z_arr, return_index=True)
        z_arr = z_arr[np.sort(uidx)]
        p_arr = p_arr[np.sort(uidx)]

        # Slice to [0, belling_length]
        target = self.belling_length
        mask = (z_arr >= 0) & (z_arr <= target)
        z_s = z_arr[mask]
        p_s = p_arr[mask]
        if len(z_s) < 2:
            # Fallback: constant radius tube
            r0 = p_s[0] / (2 * np.pi) if len(p_s) > 0 else 10.0
            z_s = np.array([0.0, target])
            p_s = np.array([r0 * 2 * np.pi, r0 * 2 * np.pi])

        # Ensure endpoints
        if z_s[0] > 0:
            z_s = np.concatenate([[0.0], z_s])
            p_s = np.concatenate([[p_s[0]], p_s])
        if z_s[-1] < target:
            z_s = np.concatenate([z_s, [target]])
            p_s = np.concatenate([p_s, [p_s[-1]]])

        # Resample
        resample_step = max(0.2, 2.0)
        z_grid = np.arange(0.0, target + 1e-9, resample_step)
        if len(z_grid) < 2:
            z_grid = np.array([0.0, target])
        p_grid = np.interp(z_grid, z_s, p_s, left=p_s[0], right=p_s[-1])
        r_grid = np.maximum(p_grid / (2 * np.pi), 0.05)

        # Build surface of revolution
        segments = 96
        theta = np.linspace(0, 2 * np.pi, segments, endpoint=False)
        cos_t, sin_t = np.cos(theta), np.sin(theta)

        vertices, faces = [], []
        ring_starts = []
        for zi, ri in zip(z_grid, r_grid):
            ring_starts.append(len(vertices))
            for ct, st in zip(cos_t, sin_t):
                vertices.append([ct * ri, st * ri, zi])

        for k in range(len(ring_starts) - 1):
            a0 = ring_starts[k]
            b0 = ring_starts[k + 1]
            for i in range(segments):
                j = (i + 1) % segments
                faces.append([a0 + i, b0 + i, a0 + j])
                faces.append([a0 + j, b0 + i, b0 + j])

        # Bottom cap (z=0)
        bc = len(vertices)
        vertices.append([0.0, 0.0, 0.0])
        for i in range(segments):
            j = (i + 1) % segments
            faces.append([bc, ring_starts[0] + j, ring_starts[0] + i])

        # Top cap (z=target)
        tc = len(vertices)
        vertices.append([0.0, 0.0, float(target)])
        for i in range(segments):
            j = (i + 1) % segments
            faces.append([tc, ring_starts[-1] + i, ring_starts[-1] + j])

        self.mesh = trimesh.Trimesh(vertices=np.array(vertices), faces=np.array(faces), process=False)
        self.mesh.merge_vertices()
        self.mesh.remove_duplicate_faces()
        self.mesh.remove_degenerate_faces()
        self.mesh.remove_unreferenced_vertices()
        self.mesh.fix_normals()
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_belling', 'belling_mandrel.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        """Return the model as STEP file bytes."""
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return mesh_to_step_bytes(self.mesh)


# ─── Bending ─────────────────────────────────────────────────────────────────

class BendingProcessor:
    """压弯 – generates a tube model with circular or elliptical sections.

    Algorithm (from 14_rfm_bending.py):
      1. Use centerline + perimeter data from PP session.
      2. If flattening_already_executed → ellipse sections (aspect=0.6).
         Else → circle sections.
      3. Build mesh by lofting sections along centerline (num_sections=152).
    """

    def __init__(self):
        self.centerline = None          # (N,3)
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm) }, ...]
        self.flattening_executed = False
        self.num_sections = 152
        self.mesh = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def generate_model(self) -> trimesh.Trimesh:
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]
        _, uidx = np.unique(z_arr, return_index=True)
        z_arr = z_arr[np.sort(uidx)]
        p_arr = p_arr[np.sort(uidx)]

        cl = self.centerline
        if cl is None or len(cl) < 2:
            # Fallback straight tube
            length = z_arr[-1] if len(z_arr) > 0 else 100.0
            cl = np.column_stack([np.zeros(int(self.num_sections)),
                                   np.zeros(int(self.num_sections)),
                                   np.linspace(0, length, int(self.num_sections))])

        # Interpolate centerline to num_sections
        from scipy.interpolate import interp1d
        cumlen = [0.0]
        for i in range(1, len(cl)):
            cumlen.append(cumlen[-1] + np.linalg.norm(cl[i] - cl[i - 1]))
        cumlen = np.array(cumlen)
        if cumlen[-1] < 1.0:
            cumlen[-1] = z_arr[-1] if len(z_arr) > 0 else 100.0

        z_interp = np.linspace(cumlen[0], cumlen[-1], int(self.num_sections))
        cx = interp1d(cumlen, cl[:, 0], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        cy = interp1d(cumlen, cl[:, 1], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        cz = interp1d(cumlen, cl[:, 2], kind='cubic', bounds_error=False, fill_value='extrapolate')(z_interp)
        centerline_sampled = np.column_stack([cx, cy, cz])

        # Interpolate perimeters
        p_interp = interp1d(z_arr, p_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
        p_sampled = p_interp(z_interp)

        # Build 3D sections
        sections = []
        n_pts = 32
        for i in range(int(self.num_sections)):
            center = centerline_sampled[i]
            perimeter = p_sampled[i]
            if perimeter <= 0 or np.isnan(perimeter):
                perimeter = 10.0

            if self.flattening_executed:
                a, b = ellipse_params_from_perimeter(perimeter, short_axis=None)
                a, b = a * 1.0, b * 0.6   # apply flattening aspect ratio
                section_2d = create_ellipse_section(a, b, n_pts)
            else:
                r = perimeter / (2 * np.pi)
                section_2d = create_circle_section(r, n_pts)

            # Local frame
            if i < int(self.num_sections) - 1:
                direction = centerline_sampled[i + 1] - center
            else:
                direction = center - centerline_sampled[i - 1]
            u, v = make_local_frame(direction)

            section_3d = np.array([center + section_2d[k, 0] * u + section_2d[k, 1] * v
                                    for k in range(n_pts)])
            sections.append(section_3d)

        self.mesh = loft_sections(centerline_sampled, sections)
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_bending', 'bending_tube.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return mesh_to_step_bytes(self.mesh)


# ─── Flattening ───────────────────────────────────────────────────────────────

class FlatteningProcessor:
    """压扁 – generates an ellipse-section tube (压扁段 + 过渡段 + 圆形段).

    Algorithm (from 15_rfm_flattening.py `generate_complete_flattening_tube_model`):
      1. Flattened segment (z ≤ flattening_length): ellipse with short_axis = max(x_len, y_len) - allowance
      2. Transition segment (flattening_length < z ≤ flattening_length + transition_length):
         linearly interpolate ellipse → circle
      3. Circular segment (z > flattening_length + transition_length): circle
      4. Each ellipse is sized from perimeter + short_axis using the exact old formula.
    """

    def __init__(self):
        self.centerline = None
        self.perimeter_data = []        # [{ 中心线长度(mm), 外径周长(mm), x_length, y_length }, ...]
        self.flattening_length = 200.0   # mm
        self.flattening_allowance = 0.0  # mm
        self.transition_length = 5.0    # mm
        self.num_sections = 200
        self.mesh = None

    def set_session_data(self, centerline: np.ndarray, perimeter_data: list):
        self.centerline = centerline
        self.perimeter_data = perimeter_data

    def _get_xy_lengths(self, z: float, z_arr, x_arr, y_arr):
        """Interpolate x/y lengths at position z."""
        if len(z_arr) < 2:
            return 20.0, 20.0
        x = float(np.interp(z, z_arr, x_arr, left=x_arr[0], right=x_arr[-1]))
        y = float(np.interp(z, z_arr, y_arr, left=y_arr[0], right=y_arr[-1]))
        return x, y

    def generate_model(self) -> trimesh.Trimesh:
        df_z = [row['中心线长度(mm)'] for row in self.perimeter_data]
        df_p = [row['外径周长(mm)'] for row in self.perimeter_data]
        z_arr = np.array(df_z, dtype=float)
        p_arr = np.array(df_p, dtype=float)

        # Try to get x_length / y_length
        has_xy = all('x_length' in row for row in self.perimeter_data) and \
                  all('y_length' in row for row in self.perimeter_data)
        if has_xy:
            df_x = [row['x_length'] for row in self.perimeter_data]
            df_y = [row['y_length'] for row in self.perimeter_data]
            x_arr = np.array(df_x, dtype=float)
            y_arr = np.array(df_y, dtype=float)
        else:
            x_arr = y_arr = np.zeros_like(z_arr) + 20.0

        sort_idx = np.argsort(z_arr)
        z_arr = z_arr[sort_idx]
        p_arr = p_arr[sort_idx]
        if has_xy:
            x_arr = x_arr[sort_idx]
            y_arr = y_arr[sort_idx]

        # Straight Z-axis centerline
        total_len = float(z_arr[-1]) if len(z_arr) > 0 else self.flattening_length
        n_total = int(self.num_sections)
        z_positions = np.linspace(0, total_len, n_total)
        centerline_sampled = np.column_stack([np.zeros(n_total),
                                               np.zeros(n_total),
                                               z_positions])

        # Interpolate perimeter & xy
        from scipy.interpolate import interp1d
        p_interp = interp1d(z_arr, p_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
        p_sampled = p_interp(z_positions)
        if has_xy:
            x_interp = interp1d(z_arr, x_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
            y_interp = interp1d(z_arr, y_arr, kind='cubic', bounds_error=False, fill_value='extrapolate')
            x_sampled = x_interp(z_positions)
            y_sampled = y_interp(z_positions)
        else:
            x_sampled = y_sampled = np.zeros(n_total) + 20.0

        fl = self.flattening_length
        tl = self.transition_length
        fa = self.flattening_allowance

        # Precompute ellipse params at flattening end
        if has_xy:
            x_fl = float(np.interp(fl, z_positions, x_sampled, left=x_sampled[0], right=x_sampled[-1]))
            y_fl = float(np.interp(fl, z_positions, y_sampled, left=y_sampled[0], right=y_sampled[-1]))
            short_fl = max(x_fl, y_fl) - fa
            a_fl, b_fl = ellipse_params_from_perimeter(p_interp(fl), short_fl)
        else:
            short_fl = None
            a_fl = b_fl = p_interp(fl) / (2 * np.pi)

        circ_r = p_interp(fl + tl) / (2 * np.pi)

        sections = []
        n_pts = 32

        for i in range(n_total):
            z_pos = z_positions[i]
            perimeter = p_sampled[i]
            if perimeter <= 0 or np.isnan(perimeter):
                perimeter = 10.0

            if z_pos <= fl:
                # Flattened segment
                if has_xy:
                    short_axis = max(x_sampled[i], y_sampled[i]) - fa
                    a, b = ellipse_params_from_perimeter(perimeter, short_axis)
                else:
                    a, b = ellipse_params_from_perimeter(perimeter, None)
                    a, b = a, b * 0.6   # default flattening aspect
            elif z_pos <= fl + tl:
                # Transition segment
                t = (z_pos - fl) / tl
                if has_xy:
                    short_axis = max(x_sampled[i], y_sampled[i]) - fa
                    a_end, b_end = ellipse_params_from_perimeter(perimeter, short_axis)
                else:
                    a_end, b_end = ellipse_params_from_perimeter(perimeter, None)
                    a_end, b_end = a_end, b_end * 0.6
                a = a_fl + (circ_r - a_fl) * t
                b = b_fl + (circ_r - b_fl) * t
            else:
                # Circular segment
                a = b = perimeter / (2 * np.pi)

            section_2d = create_ellipse_section(a, b, n_pts)
            center = centerline_sampled[i]
            direction = np.array([0.0, 0.0, 1.0])
            u, v = make_local_frame(direction)
            section_3d = np.array([center + section_2d[k, 0] * u + section_2d[k, 1] * v
                                    for k in range(n_pts)])
            sections.append(section_3d)

        self.mesh = loft_sections(centerline_sampled, sections)
        return self.mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_flattening', 'flattening_tube.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return mesh_to_step_bytes(self.mesh)


# ─── Shaping ─────────────────────────────────────────────────────────────────

class ShapingProcessor:
    """成型 – generates two mold models:
      1. Outer cavity mold  – the original tube shape
      2. Solid inner mold  – rebuilt from inner-wall sections

    Algorithm (from 16_rfm_shaping.py):
      1. Extract sections at delta=5mm.
      2. Separate inner/outer wall points per section (convex-hull centroid method).
      3. Build solid mesh from inner-wall sections.
      4. Outer cavity = original mesh.
    """

    def __init__(self):
        self.mesh = None          # original mesh (outer cavity)
        self.inner_mesh = None    # solid inner mold
        self.sections = []        # raw 2D section points

    def set_mesh(self, mesh: trimesh.Trimesh):
        self.mesh = mesh.copy()

    def set_stl_path(self, stl_path: str, algorithm: str = "A"):
        """Load mesh from an STL file on disk.
        
        Args:
            stl_path: Path to the STL file.
            algorithm: 'A' (PCA-rotate to Z) or 'B' (no rotation).
        """
        import trimesh
        if not os.path.exists(stl_path):
            raise FileNotFoundError(f"STL file not found: {stl_path}")

        # Use load_mesh with explicit file_type to avoid cascadio dependency in newer trimesh
        mesh = trimesh.load_mesh(stl_path, file_type='stl', process=True)
        if algorithm.upper() == "A":
            # Align to Z axis like the analysis engine does
            from scipy.linalg import eigh
            centered = mesh.vertices - mesh.vertices.mean(axis=0)
            _, eigvecs = eigh(centered.T @ centered)
            long_axis = eigvecs[:, -1]
            long_axis = long_axis / np.linalg.norm(long_axis)
            rot44 = trimesh.geometry.align_vectors(long_axis, np.array([0.0, 0.0, 1.0]))
            rotated = trimesh.transformations.transform_points(mesh.vertices, rot44)
            self.mesh = trimesh.Trimesh(vertices=rotated, faces=mesh.faces, process=True)
        else:
            self.mesh = mesh
        self.extract_sections(delta=5.0)

    def extract_sections(self, delta: float = 5.0):
        """Extract 2D section point clouds from mesh at `delta` mm intervals."""
        if self.mesh is None:
            raise ValueError("No mesh loaded for section extraction")
        bounds = self.mesh.bounds
        if bounds is None:
            raise ValueError("Mesh has no bounds — possible degenerate mesh")
        bounds = self.mesh.bounds
        z_min, z_max = bounds[0][2], bounds[1][2]
        z_positions = np.arange(z_min + delta / 2, z_max, delta)
        self.sections = []
        for z in z_positions:
            try:
                sec = self.mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
                if sec is not None:
                    planar = sec.to_planar()
                    if planar and len(planar) > 0 and planar[0] is not None:
                        pts = planar[0].vertices
                        if len(pts) > 0:
                            self.sections.append(pts[:, :2])  # (N, 2)
                            continue
                self.sections.append(np.zeros((0, 2)))
            except Exception:
                self.sections.append(np.zeros((0, 2)))
        return self.sections

    def identify_inner_outer(self, shrink_ratio: float = 0.99):
        """Separate each section into outer / inner wall points (convex-hull centroid method)."""
        from scipy.spatial import ConvexHull
        from scipy.interpolate import splprep, splev

        outer_list, inner_list = [], []
        for section_2d in self.sections:
            if section_2d.ndim != 2 or section_2d.shape[1] != 2 or len(section_2d) < 4:
                outer_list.append(np.zeros((0, 2)))
                inner_list.append(np.zeros((0, 2)))
                continue

            try:
                centroid = section_2d.mean(axis=0)
                hull = ConvexHull(section_2d)
                hull_pts = section_2d[hull.vertices]

                angles = np.arctan2(hull_pts[:, 1] - centroid[1], hull_pts[:, 0] - centroid[0])
                sorted_idx = np.argsort(angles)
                sorted_hull = hull_pts[sorted_idx]
                closed = np.vstack([sorted_hull, sorted_hull[0]])

                tck, u = splprep([closed[:, 0], closed[:, 1]], s=0, k=3, per=True)
                u_new = np.linspace(0, 1, 100)
                smooth_curve = np.column_stack(splev(u_new, tck))

                vectors = smooth_curve - centroid
                shrunk = centroid + vectors * shrink_ratio

                def point_in_polygon(pt, poly):
                    x, y = pt
                    inside = False
                    p1x, p1y = poly[0]
                    for i in range(len(poly)):
                        p2x, p2y = poly[i % len(poly)]
                        if min(p1y, p2y) < y <= max(p1y, p2y):
                            if p1y != p2y:
                                xi = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                            else:
                                xi = p1x
                            if x <= xi:
                                inside = not inside
                        p1x, p1y = p2x, p2y
                    return inside

                mask = np.array([point_in_polygon(p, shrunk) for p in section_2d])
                outer_list.append(section_2d[~mask])
                inner_list.append(section_2d[mask])
            except Exception:
                outer_list.append(np.zeros((0, 2)))
                inner_list.append(np.zeros((0, 2)))

        return outer_list, inner_list

    def generate_model(self) -> trimesh.Trimesh:
        """Generate outer cavity mold = original mesh."""
        if self.mesh is None:
            raise ValueError("No mesh loaded")
        return self.mesh

    def generate_inner_mold(self) -> trimesh.Trimesh:
        """Generate solid inner mold from inner-wall sections."""
        if not self.sections:
            self.extract_sections()
        _, inner_sections = self.identify_inner_outer()

        # Filter valid sections
        valid = [s for s in inner_sections if len(s) >= 3]
        if len(valid) < 5:
            # Fallback: solid cylinder
            bounds = self.mesh.bounds if self.mesh else None
            if bounds is not None:
                height = bounds[1][2] - bounds[0][2]
                center_xy = bounds.mean(axis=0)[:2]
                r = float(np.mean(np.linalg.norm(self.mesh.vertices[:, :2] - center_xy, axis=1)) * 0.75)
                cyl = trimesh.creation.cylinder(radius=r, height=height, sections=32)
                cyl.apply_translation([center_xy[0], center_xy[1], height / 2 + bounds[0][2]])
                self.inner_mesh = cyl
                return cyl
            raise ValueError("Cannot generate inner mold: insufficient section data")

        # Resample each section to fixed number of points
        from scipy.interpolate import splprep, splev

        def resample_section(pts, n_target=250):
            if len(pts) < 3:
                return np.zeros((n_target, 2))
            centroid = pts.mean(axis=0)
            angles = np.arctan2(pts[:, 1] - centroid[1], pts[:, 0] - centroid[0])
            sorted_idx = np.argsort(angles)
            sorted_pts = pts[sorted_idx]
            closed = np.vstack([sorted_pts, sorted_pts[0]])
            try:
                tck, u = splprep([closed[:, 0], closed[:, 1]], s=3, k=3, per=True)
                u_new = np.linspace(u.min(), u.max(), n_target)
                x_new, y_new = splev(u_new, tck)
                result = np.column_stack([x_new, y_new])
                if not self._is_clockwise(result[:-1]):
                    result = result[::-1]
                return result[:-1]
            except Exception:
                return pts[:n_target] if len(pts) >= n_target else np.pad(pts, ((0, n_target - len(pts)), (0, 0)))

        def is_clockwise(pts):
            s = 0.0
            for i in range(len(pts)):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % len(pts)]
                s += (x2 - x1) * (y2 + y1)
            return s > 0

        self._is_clockwise = is_clockwise

        resampled = [resample_section(s) for s in valid]
        # Align sections
        aligned = [resampled[0]]
        for sec in resampled[1:]:
            best_shift, best_dist = 0, float('inf')
            for shift in range(len(sec)):
                rolled = np.roll(sec, shift, axis=0)
                dist = np.sum(np.linalg.norm(aligned[-1] - rolled, axis=1))
                if dist < best_dist:
                    best_dist = dist
                    best_shift = shift
            aligned.append(np.roll(sec, best_shift, axis=0))

        # Build 3D sections
        z_start = 0.0
        z_step = (self.mesh.bounds[1][2] - self.mesh.bounds[0][2]) / len(aligned) if self.mesh else 10.0
        sections_3d = []
        n_pts = len(aligned[0])
        for i, sec_2d in enumerate(aligned):
            z = z_start + i * z_step
            sec_3d = np.column_stack([sec_2d[:, 0], sec_2d[:, 1], np.full(n_pts, z)])
            sections_3d.append(sec_3d)

        self.inner_mesh = loft_sections(np.array([[0, 0, z] for z in
                                 np.linspace(z_start, z_start + (len(aligned) - 1) * z_step, len(aligned))]),
                                 sections_3d)
        return self.inner_mesh

    def export_stl(self, output_path=None):
        if self.mesh is None:
            raise ValueError("No mesh generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_shaping', 'shaping_outer_cavity.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.mesh.export(output_path)
        return output_path

    def get_step_bytes(self) -> bytes:
        """Return outer mold as STEP bytes."""
        if self.mesh is None:
            raise ValueError("No mesh generated")
        return mesh_to_step_bytes(self.mesh)

    def export_inner_stl(self, output_path=None):
        if self.inner_mesh is None:
            raise ValueError("No inner mold generated")
        if output_path is None:
            output_path = os.path.join(DATA_DIR, 'rfm_shaping', 'shaping_solid_inner.stl')
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        self.inner_mesh.export(output_path)
        return output_path

    def get_inner_step_bytes(self) -> bytes:
        """Return inner mold as STEP bytes."""
        if self.inner_mesh is None:
            raise ValueError("No inner mold generated")
        return mesh_to_step_bytes(self.inner_mesh)


# ─── Factory ──────────────────────────────────────────────────────────────────

PROCESSOR_MAP = {
    'belling':    BellingProcessor,
    'bending':    BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping':    ShapingProcessor,
}


def get_processor(operation: str):
    cls = PROCESSOR_MAP.get(operation)
    if cls is None:
        raise ValueError(f"Unknown RFM operation: {operation}")
    return cls()
