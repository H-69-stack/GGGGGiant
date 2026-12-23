"""导入规范坐标、算法 B 纯 X 实测和 GPU 自定义平面调度测试。"""
import hashlib
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from brep_fixtures import elbow, transformed, write_step  # noqa: E402
from core.pp import tube as tube_mod  # noqa: E402
from core.pp.tube.end_treatment import planar_end_faces  # noqa: E402


def _tapered_tube_shape(r_outer_0: float, r_outer_1: float, wall: float, length: float):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone

    outer = BRepPrimAPI_MakeCone(r_outer_0, r_outer_1, length).Shape()
    inner = BRepPrimAPI_MakeCone(r_outer_0 - wall, r_outer_1 - wall, length).Shape()
    return BRepAlgoAPI_Cut(outer, inner).Shape()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_step_tapered_canonical_and_algorithm_b_pos_x(tmp_path):
    shape = transformed(_tapered_tube_shape(18.0, 12.0, 2.0, 90.0), angle=53, translation=(140, -85, 62))
    src_step = tmp_path / "tapered_raw.stp"
    write_step(shape, src_step)
    orig_hash = _sha256(src_step)
    canon_c = tmp_path / "tapered_canon_c.stp"
    canon_b = tmp_path / "tapered_canon_b.stp"

    res_c = tube_mod.analyze_tube(
        str(src_step), "stp", algorithm="C", use_gpu=False,
        canonical_output_path=str(canon_c),
    )
    res_b = tube_mod.analyze_tube(
        str(src_step), "stp", algorithm="B", use_gpu=False,
        canonical_output_path=str(canon_b),
    )
    assert "error" not in res_c, res_c
    assert "error" not in res_b, res_b
    assert _sha256(src_step) == orig_hash
    assert canon_c.is_file() and canon_b.is_file()

    for res in (res_c, res_b):
        assert res["canonical_preprocessing"]["applied"] is True
        assert res["analysis_quality"]["canonical_preprocessing"]["applied"] is True
        sections = res["sections_full"]
        assert sections[0]["cumulative_length"] == pytest.approx(0.0, abs=1e-6)
        assert sections[0]["perimeter"] > sections[-1]["perimeter"] + 25.0
        p_small = np.asarray(sections[-1]["position"], dtype=float)
        np.testing.assert_allclose(p_small, [0.0, 0.0, 0.0], atol=0.35)
        assert res_b["canonical_preprocessing"]["convention"] == "small_end_yoz_origin_inward_normal_pos_x_bend_xoy_pos_y"

    assert res_c["algorithm"] == "C"
    assert res_b["center_line_length"] == pytest.approx(res_c["center_line_length"], abs=0.5)
    assert res_b["wall_thickness_stats"]["median_mm"] == pytest.approx(
        res_c["wall_thickness_stats"]["median_mm"], abs=0.05
    )


def test_step_bent_elbow_canonical_yoz_and_algb_rejected(tmp_path):
    shape = transformed(elbow(120.0, 11.0, 9.5, 45.0), angle=67, translation=(-75, 110, -40))
    src_step = tmp_path / "elbow_raw.stp"
    canon_step = tmp_path / "elbow_canonical.stp"
    write_step(shape, src_step)
    orig_hash = _sha256(src_step)

    res_b = tube_mod.analyze_tube(
        str(src_step), "stp", algorithm="B", use_gpu=False,
        canonical_output_path=str(canon_step),
    )
    assert "error" in res_b
    assert "算法 A 或 C" in res_b["error"]
    assert _sha256(src_step) == orig_hash

    from core.pp.tube.brep_sections import read_shape
    shape_canonical = read_shape(str(canon_step))
    planes = planar_end_faces(shape_canonical, np.array([1., 0., 0.]))
    assert planes is not None
    small = min(planes, key=lambda plane: plane["point"][0])
    assert abs(small["point"][0]) < 1e-3
    np.testing.assert_allclose(small["point"][1:], [0., 0.], atol=1e-3)
    assert abs(abs(small["normal"][0]) - 1.0) < 1e-7
    from core.pp.tube.canonical import _coarse_step_centerline
    points, _perimeters, _planes = _coarse_step_centerline(shape_canonical)
    assert np.max(np.abs(points[:, 2])) < 1e-3
    assert np.max(points[:, 1]) > 5.0
    assert np.mean(points[:, 1]) > 1.0


def test_stl_canonical_and_algorithm_b_pos_x(tmp_path):
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp

    shape = transformed(_tapered_tube_shape(17.0, 12.0, 2.0, 80.0), angle=48, translation=(60, -45, 90))
    tmp_stp = tmp_path / "tapered.stp"
    src_stl = tmp_path / "tapered_raw.stl"
    canon_stl = tmp_path / "tapered_canon.stl"
    write_step(shape, tmp_stp)
    assert _tessellate_to_stl_via_ocp(str(tmp_stp), str(src_stl), tolerance=0.15)
    orig_hash = _sha256(src_stl)

    res_b = tube_mod.analyze_tube(
        str(src_stl), "stl", algorithm="B", canonical_output_path=str(canon_stl),
    )
    assert "error" not in res_b, res_b
    assert _sha256(src_stl) == orig_hash
    assert canon_stl.is_file()
    assert res_b["canonical_preprocessing"]["applied"] is True
    assert res_b["analysis_quality"]["extrapolated_station_count"] == 0
    assert res_b["end_straight_segments"]["enabled"] is False

    sections = res_b["sections_full"]
    assert sections[0]["perimeter"] > sections[-1]["perimeter"] + 20.0
    p_small = np.asarray(sections[-1]["position"], dtype=float)
    np.testing.assert_allclose(p_small, [0.0, 0.0, 0.0], atol=1.5)
    for row in sections:
        np.testing.assert_allclose(row["normal"], [-1., 0., 0.], atol=1e-7)
        x = row["position"][0]
        assert row["cumulative_length"] == pytest.approx(sections[0]["position"][0] - x, abs=1e-5)


def test_gpu_algorithm_b_uses_original_x_geometry_and_custom_planes(tmp_path, monkeypatch):
    shape = _tapered_tube_shape(17.0, 12.0, 2.0, 70.0)
    src_step = tmp_path / "tube_raw.stp"
    write_step(transformed(shape, angle=40, translation=(50, -30, 80)), src_step)
    observed = {}

    class FakePlugin:
        def available(self):
            return True

        def fallback_enabled(self):
            return False

        def section_planes_stp(self, file_path, planes, **kwargs):
            from core.pp.tube.brep_sections import read_shape, section_shape
            from core.pp.tube.brep_engine import section_record
            from core.pp.tube.fixed_x_engine import _as_local_section
            observed["planes"] = planes
            observed["path"] = file_path
            rows = []
            for plane in planes:
                sec = section_shape(
                    read_shape(file_path), np.asarray(plane["origin"]),
                    np.asarray(plane["normal"]), details=True, deflection=0.003,
                )
                if not sec.get("valid"):
                    rows.append({"index": plane["index"], "valid": False,
                                 "reason": sec.get("reason")})
                    continue
                normalized = _as_local_section(sec)
                row = section_record(normalized, np.asarray(normalized["center"]))
                row.update({
                    "index": plane["index"], "valid": True,
                    "cumulative_length": plane["s"],
                })
                rows.append(row)
            return {"custom_plane_results": rows}

    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: FakePlugin())
    result = tube_mod.analyze_tube(str(src_step), "stp", algorithm="B", use_gpu=True)
    assert "error" not in result, result
    assert observed["path"].endswith(".stp")
    assert all(plane["normal"] == [-1.0, 0.0, 0.0] for plane in observed["planes"])
    assert len(observed["planes"]) == len(result["sections_full"])
    assert result["analysis_quality"]["backend"] == "custom_plane_batch"
