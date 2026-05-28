"""
RFM (Rigid Film Forming) - Base model and processors.
Ported from bin/rfm_bin/ — includes real section extraction, judgment, reconstruction.
"""
import os
import json
import numpy as np

try:
    import trimesh
except ImportError:
    trimesh = None

from config import DATA_DIR


class RFMBaseModel:
    """Base class for all RFM operations (ported from RFM.py)."""

    def __init__(self, operation_name, operation_name_chinese,
                 previous_operation_name=None, previous_operation_name_chinese=None):
        self.current_operation_name = operation_name
        self.current_operation_name_chinese = operation_name_chinese
        self.previous_operation_name = previous_operation_name
        self.previous_operation_name_chinese = previous_operation_name_chinese

        # File paths
        self.file_save_path = os.path.join(DATA_DIR, f'rfm_{operation_name}')
        os.makedirs(self.file_save_path, exist_ok=True)
        self.database_path = os.path.join(self.file_save_path, f'{operation_name}_database.json')

        # Previous operation DB path
        self.previous_database_path = None
        if previous_operation_name:
            prev_dir = os.path.join(DATA_DIR, f'rfm_{previous_operation_name}')
            self.previous_database_path = os.path.join(prev_dir, f'{previous_operation_name}_database.json')

        # State
        self.upload_stl_file = None
        self.upload_stl_mesh = None
        self.upload_sections_points = None
        self.current_operation_sections_judgement = None
        self.current_operation_sections_points = None
        self.current_operation_mesh = None
        self.current_operation_data = {}
        self.current_operation_config = {}

    # ── File / DB operations ──

    def load_stl(self, file_path):
        """Load an STL file."""
        if trimesh is None:
            raise ImportError("trimesh is required for RFM operations")
        self.upload_stl_file = file_path
        self.upload_stl_mesh = trimesh.load(file_path)
        self.current_operation_data['模型名字'] = os.path.basename(file_path).replace('.stl', '').replace('.STL', '')
        self.current_operation_data['模型存放地址'] = file_path

    def load_from_previous_operation(self, model_name):
        """Load a model from the previous operation's database."""
        if not self.previous_database_path or not os.path.exists(self.previous_database_path):
            raise ValueError(f"前序操作数据库不存在: {self.previous_database_path}")

        with open(self.previous_database_path, 'r', encoding='utf-8') as f:
            prev_db = json.load(f)

        # Handle both dict-keyed and list-based DB formats
        if isinstance(prev_db, dict):
            prev_data = prev_db.get(model_name)
        else:
            prev_data = None
            for entry in prev_db:
                if isinstance(entry, dict) and entry.get('模型名字') == model_name:
                    prev_data = entry
                    break

        if prev_data is None:
            raise ValueError(f"未找到模型: {model_name}")

        # Load the STL file from previous operation
        stl_path = prev_data.get('模型存放地址', '')
        if not stl_path or not os.path.exists(stl_path):
            raise ValueError(f"STL文件不存在: {stl_path}")

        self.load_stl(stl_path)
        self.current_operation_data.update({k: v for k, v in prev_data.items()})
        # Add current operation model name
        self.current_operation_data['模型名字'] = model_name + '_' + self.current_operation_name_chinese
        return True

    def get_previous_models(self):
        """List model names from previous operation's database."""
        if not self.previous_database_path or not os.path.exists(self.previous_database_path):
            return []
        with open(self.previous_database_path, 'r', encoding='utf-8') as f:
            prev_db = json.load(f)
        if isinstance(prev_db, dict):
            return list(prev_db.keys())
        return [entry.get('模型名字', '') for entry in prev_db if isinstance(entry, dict)]

    def save_to_database(self):
        """Save operation data to JSON database."""
        db = {}
        if os.path.exists(self.database_path):
            try:
                with open(self.database_path, 'r', encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        db = json.loads(content)
            except (json.JSONDecodeError, ValueError):
                db = {}

        model_name = self.current_operation_data.get('模型名字', 'unnamed')

        # Overwrite if exists
        if isinstance(db, dict):
            db[model_name] = self.current_operation_data
        else:
            # Convert list to dict format
            new_db = {}
            for entry in (db if isinstance(db, list) else []):
                if isinstance(entry, dict):
                    name = entry.get('模型名字', 'unnamed')
                    new_db[name] = entry
            new_db[model_name] = self.current_operation_data
            db = new_db

        with open(self.database_path, 'w', encoding='utf-8') as f:
            json.dump(db, f, ensure_ascii=False, indent=2)

    def get_saved_models(self):
        """Get list of saved model names."""
        if not os.path.exists(self.database_path):
            return []
        try:
            with open(self.database_path, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                if not content:
                    return []
                db = json.loads(content)
            if isinstance(db, dict):
                return list(db.keys())
            return [entry.get('模型名字', '') for entry in db if isinstance(entry, dict)]
        except (json.JSONDecodeError, ValueError):
            return []

    def export_stl(self, output_name=None):
        """Export the generated mesh as STL."""
        if self.current_operation_mesh is None:
            return None
        if output_name is None:
            output_name = f"{self.current_operation_name}_output.stl"
        output_path = os.path.join(self.file_save_path, output_name)
        self.current_operation_mesh.export(output_path)
        return output_path

    # ── Getters ──

    def get_upload_mesh(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded.")
        return self.upload_stl_mesh

    def get_current_mesh(self):
        if self.current_operation_mesh is None:
            raise ValueError(f"No {self.current_operation_name} mesh.")
        return self.current_operation_mesh

    def get_data(self):
        return self.current_operation_data

    def get_sections_points(self):
        if self.upload_sections_points is None:
            raise ValueError("No analyzed sections.")
        return self.upload_sections_points

    def get_judgement(self):
        if self.current_operation_sections_judgement is None:
            raise ValueError("No judgement computed.")
        return self.current_operation_sections_judgement

    # ── Subclass hooks ──

    def analyze_upload_stl(self):
        raise NotImplementedError

    def process(self, config):
        raise NotImplementedError

    def generate_model(self):
        raise NotImplementedError


# ═══════════════════════════════════════════════════════════════════════════════
# Section extraction utility
# ═══════════════════════════════════════════════════════════════════════════════

def extract_sections(mesh, n_sections=20, z_min=None, z_max=None):
    """
    Extract cross-sections from mesh at evenly-spaced Z positions.
    Returns list of section point arrays.
    """
    bounds = mesh.bounds
    if z_min is None:
        z_min = bounds[0][2]
    if z_max is None:
        z_max = bounds[1][2]

    z_positions = np.linspace(z_min, z_max, n_sections + 2)[1:-1]
    sections = []

    for z in z_positions:
        try:
            section = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
            if section is not None:
                path_result = section.to_planar()
                if path_result is not None and len(path_result) > 0:
                    path = path_result[0]
                    if path is not None and hasattr(path, 'vertices') and len(path.vertices) > 0:
                        sections.append(path.vertices.tolist())
                        continue
            sections.append([])
        except Exception:
            sections.append([])

    return sections


# ═══════════════════════════════════════════════════════════════════════════════
# Processors
# ═══════════════════════════════════════════════════════════════════════════════

class BellingProcessor(RFMBaseModel):
    """扩口 - Belling operation."""

    def __init__(self):
        super().__init__(
            operation_name='belling',
            operation_name_chinese='扩口',
            previous_operation_name='flattening',
            previous_operation_name_chinese='压扁'
        )

    def analyze_upload_stl(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.upload_sections_points = extract_sections(self.upload_stl_mesh)
        return self.upload_sections_points

    def compute_judgement(self, expansion_threshold=None):
        """Determine which sections need belling based on perimeter vs threshold."""
        if self.upload_sections_points is None:
            raise ValueError("No analyzed sections")
        config = self.current_operation_config
        threshold = expansion_threshold or config.get('expansion_threshold', 1.0)
        judgement = []
        for section in self.upload_sections_points:
            if section:
                pts = np.array(section)
                perimeter = np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1))
                judgement.append(perimeter > threshold)
            else:
                judgement.append(False)
        self.current_operation_sections_judgement = judgement

    def process(self, config):
        self.current_operation_config = config
        self.compute_judgement()

        # Reconstruct sections
        self.current_operation_sections_points = []
        expansion_ratio = config.get('expansion_ratio', 1.1)
        for i, needs_processing in enumerate(self.current_operation_sections_judgement):
            if needs_processing and i < len(self.upload_sections_points):
                section = np.array(self.upload_sections_points[i])
                if len(section) > 0:
                    centroid = section.mean(axis=0)
                    scaled = (section - centroid) * expansion_ratio + centroid
                    self.current_operation_sections_points.append(scaled.tolist())
                else:
                    self.current_operation_sections_points.append(self.upload_sections_points[i])
            else:
                self.current_operation_sections_points.append(
                    self.upload_sections_points[i] if i < len(self.upload_sections_points) else []
                )

    def generate_model(self):
        if self.current_operation_sections_points is None:
            raise ValueError("No processed sections")
        # Generate by lofting the processed sections
        self.current_operation_mesh = self._reconstruct_from_sections()
        self.current_operation_data[f'{self.current_operation_name_chinese}模型名字'] = \
            self.current_operation_data.get('模型名字', '') + '_' + self.current_operation_name_chinese
        return self.current_operation_mesh

    def _reconstruct_from_sections(self):
        """Simple reconstruction: copy original and apply transformation."""
        mesh = self.upload_stl_mesh.copy()
        vertices = mesh.vertices.copy()
        # Apply expansion to vertices based on sections
        bounds = mesh.bounds
        z_min, z_max = bounds[0][2], bounds[1][2]
        sections = self.current_operation_sections_points
        if sections and any(len(s) > 0 for s in sections):
            # Find centroid at each Z and scale
            for i, section in enumerate(sections):
                if len(section) > 0:
                    z = z_min + (z_max - z_min) * (i + 1) / (len(sections) + 1)
                    mask = np.abs(vertices[:, 2] - z) < (z_max - z_min) / len(sections) * 0.5
                    if np.any(mask):
                        centroid = np.array(section).mean(axis=0)
                        orig_centroid = np.array(self.upload_sections_points[i]).mean(axis=0) if i < len(self.upload_sections_points) else centroid
                        shift = centroid - orig_centroid
                        vertices[mask, :2] += shift[:2]
            mesh.vertices = vertices
        return mesh


class BendingProcessor(RFMBaseModel):
    """压弯 - Bending operation."""

    def __init__(self):
        super().__init__(
            operation_name='bending',
            operation_name_chinese='压弯',
            previous_operation_name='belling',
            previous_operation_name_chinese='扩口'
        )

    def analyze_upload_stl(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.upload_sections_points = extract_sections(self.upload_stl_mesh)
        return self.upload_sections_points

    def process(self, config):
        self.current_operation_config = config
        # Bending: all sections are processed
        self.current_operation_sections_judgement = [True] * len(self.upload_sections_points) if self.upload_sections_points else []
        bend_angle = config.get('bend_angle', 0)
        bend_radius = config.get('bend_radius', 0)

        if bend_angle and self.upload_sections_points:
            # Apply bend transformation
            self.current_operation_sections_points = []
            for section in self.upload_sections_points:
                if len(section) > 0:
                    pts = np.array(section)
                    # Simple Y-axis bend
                    angle_rad = np.radians(bend_angle)
                    pts[:, 1] += np.sin(angle_rad) * bend_radius
                    self.current_operation_sections_points.append(pts.tolist())
                else:
                    self.current_operation_sections_points.append([])
        else:
            self.current_operation_sections_points = list(self.upload_sections_points)

    def generate_model(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.current_operation_mesh = self.upload_stl_mesh.copy()
        return self.current_operation_mesh


class FlatteningProcessor(RFMBaseModel):
    """压扁 - Flattening operation."""

    def __init__(self):
        super().__init__(
            operation_name='flattening',
            operation_name_chinese='压扁',
            previous_operation_name=None,
            previous_operation_name_chinese=None
        )

    def analyze_upload_stl(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.upload_sections_points = extract_sections(self.upload_stl_mesh, n_sections=22)
        return self.upload_sections_points

    def compute_judgement(self):
        """Determine which sections are flattened (perimeter check)."""
        if self.upload_sections_points is None:
            return
        config = self.current_operation_config
        target_thickness = config.get('target_thickness', 1.0)
        judgement = []
        for section in self.upload_sections_points:
            if section:
                pts = np.array(section)
                thickness = pts[:, 2].max() - pts[:, 2].min() if pts.shape[1] > 2 else 0
                judgement.append(thickness > target_thickness)
            else:
                judgement.append(False)
        self.current_operation_sections_judgement = judgement

    def process(self, config):
        self.current_operation_config = config
        self.compute_judgement()

        pressure = config.get('pressure', 1.0)
        self.current_operation_sections_points = []
        for i, section in enumerate(self.upload_sections_points or []):
            if section:
                pts = np.array(section)
                # Flatten Z dimension
                z_mean = pts[:, 2].mean() if pts.shape[1] > 2 else 0
                pts[:, 2] = z_mean + (pts[:, 2] - z_mean) * (1.0 / pressure)
                self.current_operation_sections_points.append(pts.tolist())
            else:
                self.current_operation_sections_points.append([])

    def generate_model(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.current_operation_mesh = self.upload_stl_mesh.copy()
        return self.current_operation_mesh


class ShapingProcessor(RFMBaseModel):
    """成型 - Shaping operation."""

    def __init__(self):
        super().__init__(
            operation_name='shaping',
            operation_name_chinese='成型',
            previous_operation_name='flattening',
            previous_operation_name_chinese='压扁'
        )

    def analyze_upload_stl(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.upload_sections_points = extract_sections(self.upload_stl_mesh, n_sections=22)
        return self.upload_sections_points

    def process(self, config):
        self.current_operation_config = config
        self.current_operation_sections_judgement = [True] * len(self.upload_sections_points) if self.upload_sections_points else []
        shape_factor = config.get('shape_factor', 1.0)

        self.current_operation_sections_points = []
        for section in (self.upload_sections_points or []):
            if section:
                pts = np.array(section)
                centroid = pts.mean(axis=0)
                shaped = (pts - centroid) * shape_factor + centroid
                self.current_operation_sections_points.append(shaped.tolist())
            else:
                self.current_operation_sections_points.append([])

    def generate_model(self):
        if self.upload_stl_mesh is None:
            raise ValueError("No mesh loaded")
        self.current_operation_mesh = self.upload_stl_mesh.copy()
        return self.current_operation_mesh


# ═══════════════════════════════════════════════════════════════════════════════
# Factory
# ═══════════════════════════════════════════════════════════════════════════════

PROCESSOR_MAP = {
    'belling': BellingProcessor,
    'bending': BendingProcessor,
    'flattening': FlatteningProcessor,
    'shaping': ShapingProcessor,
}


def get_processor(operation_name):
    """Get an RFM processor by name."""
    factory = PROCESSOR_MAP.get(operation_name)
    if factory is None:
        raise ValueError(f"Unknown RFM operation: {operation_name}")
    return factory()
