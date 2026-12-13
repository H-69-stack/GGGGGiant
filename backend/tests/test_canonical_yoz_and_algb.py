"""规范 yOz 小径端坐标系与算法 B 纯 X 向实测回归。"""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

from brep_fixtures import elbow, tube, write_step  # noqa: E402
from core.pp import tube as tube_mod  # noqa: E402
from core.pp.tube.canonical import compute_canonical_transform  # noqa: E402
from core.pp.tube.fixed_x_engine import analyze_fixed_x_tube  # noqa: E402
from core.rfm.processors import canonicalize_centerline_xoy  # noqa: E402


def test_compute_transform_uses_small_end_inward_face_normal():
    points = np.array([[0., 0., 0.], [4., 0., 0.], [10., 5., 0.]])
    transform = compute_canonical_transform(
        points,
        small_end_normal=[1., 0., 0.],
    )
    np.testing.assert_allclose(transform["R"][0], [1., 0., 0.], atol=1e-12)
    transformed = points @ transform["R"].T + transform["t"]
    np.testing.assert_allclose(transformed[0], [0., 0., 0.], atol=1e-12)
    np.testing.assert_allclose(transformed[1], [4., 0., 0.], atol=1e-12)
    assert np.linalg.det(transform["R"]) == pytest.approx(1.0)


def test_compute_transform_defaults_to_first_five_mm_tangent():
    points = np.array([[0., 0., 0.], [1., 4., 0.], [2.5, 10., 0.], [10., 10., 0.]])
    transform = compute_canonical_transform(points)
    tangent = transform["R"][0]
    np.testing.assert_allclose(tangent, [1 / math.sqrt(17), 4 / math.sqrt(17), 0.], atol=1e-12)


def test_rfm_centerline_uses_small_end_initial_tangent_not_chord():
    points = np.array([[0., 0., 0.], [1., 4., 0.], [2.5, 10., 0.], [10., 10., 0.]])
    aligned = canonicalize_centerline_xoy(points)
    tangent = aligned[1] / np.linalg.norm(aligned[1])
    np.testing.assert_allclose(tangent, [1., 0., 0.], atol=1e-12)


def test_step_fixed_x_is_measured_only_and_uses_x_distance(tmp_path):
    src = tmp_path / "straight_fixed_x.stp"
    shape = tube(14., 12., 70.)
    from core.pp.tube.canonical import transform_ocp_shape
    rotation = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])
    write_step(transform_ocp_shape(shape, rotation), src)

    result = analyze_fixed_x_tube(str(src), use_gpu=False)
    assert "error" not in result, result
    assert result["analysis_quality"]["backend"] == "local_ocp_fixed_x"
    rows = result["sections_full"]
    assert len(rows) >= 6
    assert rows[0]["cumulative_length"] == pytest.approx(0.0, abs=1e-6)
    assert all(row["measurement_status"] != "extrapolated" for row in rows)
    first_x = rows[0]["position"][0]
    for row in rows:
        np.testing.assert_allclose(row["normal"], [-1., 0., 0.], atol=1e-7)
        assert row["cumulative_length"] == pytest.approx(first_x - row["position"][0], abs=1e-5)
        assert row["normal_deviation_deg"] == 0.0
        assert row["centroid_residual_mm"] == 0.0


def test_step_fixed_x_rejects_elbow_with_actionable_error(tmp_path):
    src = tmp_path / "elbow_fixed_x.stp"
    write_step(elbow(120., 11., 9.5, 45.), src)
    canonicalized = tube_mod.canonicalize_tube_file(
        str(src), "stp", output_path=str(tmp_path / "elbow_canonical.stp")
    )
    with pytest.raises(ValueError, match="算法 A 或 C"):
        analyze_fixed_x_tube(canonicalized["canonical_path"], use_gpu=False)


def test_stl_algorithm_b_is_single_x_cut_and_uses_x_distance(tmp_path, monkeypatch):
    from core.pp.tube.canonical import transform_ocp_shape
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp
    from core.pp.tube import stl_engine

    stp = tmp_path / "straight.stp"
    stl = tmp_path / "straight.stl"
    rotation = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])
    write_step(transform_ocp_shape(tube(14., 12., 70.), rotation), stp)
    assert _tessellate_to_stl_via_ocp(str(stp), str(stl), tolerance=0.1)

    def unexpected_secondary(*args, **kwargs):
        raise AssertionError("算法 B 不得执行二次法向切割")

    def unexpected_centerline(*args, **kwargs):
        raise AssertionError("算法 B 不得构建中心线样条")

    monkeypatch.setattr(stl_engine, "_parallel_secondary_cut", unexpected_secondary)
    monkeypatch.setattr(stl_engine, "_build_centerline_from_centroids", unexpected_centerline)
    result = stl_engine.analyze_stl_tube(str(stl), algorithm="B")
    assert "error" not in result, result
    rows = result["sections_full"]
    assert rows[0]["cumulative_length"] == pytest.approx(0.0, abs=1e-6)
    assert all(row["measurement_status"] != "extrapolated" for row in rows)
    first_x = rows[0]["position"][0]
    for row in rows:
        np.testing.assert_allclose(row["normal"], [-1., 0., 0.], atol=1e-7)
        assert row["cumulative_length"] == pytest.approx(first_x - row["position"][0], abs=1e-4)


def test_stl_algorithm_b_rejects_elbow_by_measured_coverage(tmp_path):
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp
    from core.pp.tube.stl_engine import analyze_stl_tube

    src = tmp_path / "elbow.stp"
    canonical = tmp_path / "elbow_canonical.stp"
    mesh = tmp_path / "elbow_canonical.stl"
    write_step(elbow(120., 11., 9.5, 45.), src)
    tube_mod.canonicalize_tube_file(str(src), "stp", output_path=str(canonical))
    assert _tessellate_to_stl_via_ocp(str(canonical), str(mesh), tolerance=0.15)
    result = analyze_stl_tube(str(mesh), algorithm="B")
    assert "error" in result
    assert "算法 A 或 C" in result["error"]


def test_custom_plane_old_service_falls_back_to_real_ocp(tmp_path, monkeypatch):
    import numpy as np
    from gpu_tube_plugin import GpuTubeUnsupported
    from core.pp.tube.canonical import transform_ocp_shape
    from core.pp.tube.fixed_x_engine import measure_custom_planes
    from core.pp.tube.brep_sections import read_shape
    from core.pp import tube as tube_module

    src = tmp_path / "fallback.stp"
    rotation = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])
    write_step(transform_ocp_shape(tube(14., 12., 20.), rotation), src)

    class OldPlugin:
        def available(self):
            return True

        def fallback_enabled(self):
            return True

        def section_planes_stp(self, *args, **kwargs):
            raise GpuTubeUnsupported("old service", status=501)

    monkeypatch.setattr(tube_module, "_import_gpu_plugin", lambda: OldPlugin())
    results, reason, recovered, used_gpu = measure_custom_planes(
        str(src), read_shape(str(src)),
        [(np.array([10., 0., 0.]), np.array([-1., 0., 0.]))], use_gpu=True,
    )
    assert results[0]["valid"] is True
    assert recovered == []
    assert used_gpu is False
    assert "回退" in reason
