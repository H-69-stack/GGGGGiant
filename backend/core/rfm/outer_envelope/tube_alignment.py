"""Find a rigid frame with the tube's small opening at the origin."""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.spatial import cKDTree

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Trsf

from .tube_diagonal import subshapes


@dataclass(frozen=True)
class Opening:
    area: float
    center: np.ndarray
    normal: np.ndarray


def openings(solid, axis):
    from .parting_measure import end_planes

    transverse = [i for i in range(3) if i != axis]
    planes = end_planes(solid, axis, transverse)
    planar = []
    for item in subshapes(solid, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            planar.append((face, surface.Plane()))

    ends = []
    for support in planes:
        normal = np.empty(3)
        normal[[axis, *transverse]] = support.normal_components
        area = 0.
        moment = np.zeros(3)
        for face, plane in planar:
            if np.linalg.norm(np.cross(normal, plane.Axis().Direction().Coord())) > 1e-6:
                continue
            point = plane.Location().Coord()
            if abs(point[axis] - support.axial_position(*(point[i] for i in transverse))) > 1e-4:
                continue
            properties = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, properties, 1e-7, False)
            weight = properties.Mass()
            area += weight
            moment += weight * np.array(properties.CentreOfMass().Coord())
        if area <= 0:
            raise ValueError("无法识别端口外轮廓的面积中心。")
        ends.append(Opening(area, moment / area, normal))
    return sorted(ends, key=lambda end: end.area)


def unit(vector):
    return vector / np.linalg.norm(vector)


def local_frame(origin, x, y, z):
    rotation = np.stack((x, y, z))
    transform = gp_Trsf()
    transform.SetValues(*np.column_stack((rotation, -rotation @ origin)).ravel())
    return transform


def transformed(shape, motion):
    return BRepBuilderAPI_Transform(shape, motion, False).Shape()


class SectionSamples:
    def __init__(self, profile):
        start = profile[:-1, 1:]
        edges = np.diff(profile[:, 1:], axis=0)
        self.starts = start
        self.edges = edges
        self.squared_lengths = np.einsum("ij,ij->i", edges, edges)
        lengths = np.sqrt(self.squared_lengths)
        perimeter = np.r_[0., np.cumsum(lengths)]
        stations = np.linspace(0, perimeter[-1], 768, endpoint=False)
        self.points = np.column_stack([np.interp(stations, perimeter, profile[:, k]) for k in (1, 2)])
        # Index the tessellated edges densely, then compute exact point-to-
        # segment distances on those candidate edges for each reflected sample.
        index_points = np.r_[start, start + edges / 2, start + edges, self.points]
        sampled_edges = np.searchsorted(perimeter[1:], stations, side="right")
        self.edge_indices = np.r_[np.tile(np.arange(len(edges)), 3), sampled_edges]
        self.index = cKDTree(index_points)

    def gaps(self, normal):
        mirrored = self.points - 2 * (self.points @ normal)[:, None] * normal
        _, hits = self.index.query(mirrored, k=5)
        indices = self.edge_indices[hits]
        offsets = mirrored[:, None, :] - self.starts[indices]
        edges = self.edges[indices]
        lengths = self.squared_lengths[indices]
        t = np.clip((offsets * edges).sum(axis=2) / np.maximum(lengths, 1e-24), 0., 1.)
        return np.linalg.norm(offsets - t[:, :, None] * edges, axis=2).min(axis=1)


def symmetry_normal(solid, small, length, chord, lateral, normal):
    from .four_face_parting import cut_profile

    local = transformed(solid, local_frame(small.center, chord, lateral, normal))
    sections = []
    for fraction in (.08, .20, .34, .49, .64, .79, .91):
        try:
            profile = cut_profile(local, (fraction * length, 0., 0.), .004)
        except ValueError:
            continue
        sections.append(SectionSamples(profile))
    if len(sections) < 3:
        raise ValueError("能用于检验对称面的完整截面不足。")

    def gaps(angle):
        direction = np.array([np.sin(angle), np.cos(angle)])
        return np.concatenate([section.gaps(direction) for section in sections])

    def score(angle):
        distances = gaps(angle)
        return float(np.sqrt(np.mean(distances**2)))

    step = np.pi / 36
    angles = np.arange(36) * step
    scores = [score(angle) for angle in angles]
    minima = [i for i in range(len(angles)) if scores[i] <= min(scores[i - 1], scores[(i + 1) % len(angles)])]
    candidates = [(score(0.), 0.)]
    for i in sorted(minima, key=scores.__getitem__)[:4]:
        result = minimize_scalar(score, bounds=(angles[i] - step, angles[i] + step),
                                 method="bounded", options={"xatol": 1e-8})
        candidates.append((result.fun, result.x))
    minimum = min(item[0] for item in candidates)
    # Prefer the frame defined by the two ends when the geometry gives
    # indistinguishable planes, for example on a round straight tube.
    angle = min((item[1] for item in candidates if item[0] < minimum + .001),
                key=lambda value: abs(np.sin(value)))
    angle = (angle + np.pi / 2) % np.pi - np.pi / 2
    return unit(np.sin(angle) * lateral + np.cos(angle) * normal), float(gaps(angle).max())


def align_tube(solid, axis):
    small, large = openings(solid, axis)
    offset = large.center - small.center
    length = np.linalg.norm(offset)
    if length <= 1e-6:
        raise ValueError("两端口中心距离不足，无法对齐管件。")
    chord = offset / length
    x = small.normal if small.normal @ chord > 0 else -small.normal
    lateral = x - (x @ chord) * chord
    if np.linalg.norm(lateral) < 1e-5:
        lateral = large.normal - (large.normal @ chord) * chord
    if np.linalg.norm(lateral) < 1e-5:
        reference = np.eye(3)[min(range(3), key=lambda i: abs(chord[i]))]
        lateral = reference - (reference @ chord) * chord
    lateral = unit(lateral)
    normal = unit(np.cross(chord, lateral))
    if normal[np.abs(normal).argmax()] < 0:
        lateral, normal = -lateral, -normal
    normal, gap = symmetry_normal(solid, small, length, chord, lateral, normal)
    x = unit(x - (x @ normal) * normal)
    y = np.cross(normal, x)
    motion = local_frame(small.center, x, y, normal)
    return TopoDS.Solid_s(transformed(solid, motion)), motion, {
        "small_end_center_mm": [0., 0., 0.],
        "large_end_center_mm": [float(x @ offset), float(y @ offset), 0.],
        "symmetry_profile_sample_max_mm": gap,
    }


def mirror_gap(wires):
    from .surface_parting import curve_gap, wire_curves

    supports = [list(wire_curves(wire)) for wire in wires]
    deviation = 0.
    for current, opposite in ((0, 1), (1, 0)):
        for curve, start, end in supports[current]:
            for parameter in np.linspace(start, end, 73):
                x, y, z = curve.Value(float(parameter)).Coord()
                deviation = max(deviation, curve_gap(gp_Pnt(x, y, -z), supports[opposite]))
    return deviation
