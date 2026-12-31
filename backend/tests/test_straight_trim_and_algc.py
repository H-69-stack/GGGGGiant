"""端直管段智能识别分离测量 + 算法 A（型线法向）/ C（中心线法向）综合测试。"""
import io
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from brep_fixtures import elbow, transformed, write_step  # noqa: E402
from core.pp import tube as tube_mod  # noqa: E402
from core.pp.tube.brep_sections import read_shape  # noqa: E402
from core.pp.tube.canonical import canonicalize_step_file  # noqa: E402
from core.pp.tube.profile_engine import extract_xoy_profile_lines  # noqa: E402
from core.pp.tube.straight_trim import detect_end_straight_segments  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
GNT_DIR = REPO_ROOT / "gnt管件"


def test_default_algorithm_a_profile_synthetic_elbow_analytic(tmp_path):
    """默认算法 A 为型线法向：验证合成弯管的解析精度与纯实测语义。"""
    shape = transformed(elbow(120.0, 11.0, 9.5, 45.0), angle=37, translation=(45, -80, 30))
    stp = tmp_path / "elbow_a.stp"
    write_step(shape, stp)

    res = tube_mod.analyze_tube(
        str(stp),
        "stp",
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == "A"
    assert res["analysis_quality"]["engine"] == "profile_normal_brep_v1"

    pl = res["profile_lines"]
    expected_outer_arc = (120.0 + 11.0) * math.radians(45.0)
    expected_inner_arc = (120.0 - 11.0) * math.radians(45.0)
    assert pl["longer_length_mm"] == pytest.approx(expected_outer_arc, abs=0.4)
    assert pl["shorter_length_mm"] == pytest.approx(expected_inner_arc, abs=0.4)
    # 规范坐标系弯管拱向 +Y 时，弧外侧通常或内侧随弯向变化；较短型线长度必精确等于内弧长
    assert res["center_line_length"] == pytest.approx(expected_inner_arc - 0.2, abs=0.5)
    assert res["wall_thickness_stats"]["median_mm"] == pytest.approx(1.5, abs=0.02)
    assert res["sections_full"][0]["cumulative_length"] == 0.0
    assert all(s["measurement_status"] != "extrapolated" for s in res["sections_full"])
    assert res["analysis_quality"]["extrapolated_station_count"] == 0
    assert res["end_straight_segments"]["large_end"]["detected"] is False


def test_alg_a_profile_reference_default_upper_and_lower(tmp_path):
    """算法 A 默认较短型线，且支持自由切换上型线 (+Y) 与下型线 (-Y) 作为基准。"""
    shape = transformed(elbow(120.0, 11.0, 9.5, 45.0), angle=25, translation=(-15, 20, 10))
    stp = tmp_path / "elbow_ref.stp"
    write_step(shape, stp)

    expected_outer_arc = (120.0 + 11.0) * math.radians(45.0)
    expected_inner_arc = (120.0 - 11.0) * math.radians(45.0)

    res_default = tube_mod.analyze_tube(str(stp), "stp", algorithm="A", use_gpu=False)
    res_upper = tube_mod.analyze_tube(
        str(stp), "stp", algorithm="A", use_gpu=False, profile_reference="upper"
    )
    res_lower = tube_mod.analyze_tube(
        str(stp), "stp", algorithm="A", use_gpu=False, profile_reference="lower"
    )
    for res in (res_default, res_upper, res_lower):
        assert "error" not in res, res
        assert res["algorithm"] == "A"
        assert res["analysis_quality"]["extrapolated_station_count"] == 0
        assert all(s["measurement_status"] != "extrapolated" for s in res["sections_full"])

    pl_def = res_default["profile_lines"]
    assert pl_def["reference_mode"] == "shorter"
    assert pl_def["reference_side"] == pl_def["shorter_side"]
    assert pl_def["reference_length_mm"] == pytest.approx(expected_inner_arc, abs=0.4)

    pl_up = res_upper["profile_lines"]
    assert pl_up["reference_mode"] == "upper"
    assert pl_up["reference_side"] == "upper"
    assert pl_up["reference_length_mm"] == pytest.approx(pl_up["upper"]["length_mm"], abs=1e-4)

    pl_lo = res_lower["profile_lines"]
    assert pl_lo["reference_mode"] == "lower"
    assert pl_lo["reference_side"] == "lower"
    assert pl_lo["reference_length_mm"] == pytest.approx(pl_lo["lower"]["length_mm"], abs=1e-4)

    # 一侧为外弧、另一侧为内弧，切面总长必须随基准切换而变化
    longer_res, shorter_res = (
        (res_upper, res_lower)
        if pl_up["reference_length_mm"] > pl_lo["reference_length_mm"]
        else (res_lower, res_upper)
    )
    assert longer_res["profile_lines"]["reference_length_mm"] == pytest.approx(expected_outer_arc, abs=0.4)
    assert shorter_res["profile_lines"]["reference_length_mm"] == pytest.approx(expected_inner_arc, abs=0.4)
    assert longer_res["center_line_length"] > shorter_res["center_line_length"] + 10.0


def test_alg_a_invalid_profile_reference_rejected(tmp_path):
    from core.pp.tube.profile_engine import normalize_profile_reference

    with pytest.raises(ValueError, match="无效的算法 A 基准型线"):
        normalize_profile_reference("middle")

    stp = tmp_path / "elbow_bad_ref.stp"
    write_step(elbow(120.0, 11.0, 9.5, 45.0), stp)
    res = tube_mod.analyze_tube(
        str(stp), "stp", algorithm="A", use_gpu=False, profile_reference="middle"
    )
    assert "error" in res
    assert "基准型线" in res["error"]


def test_stl_rejects_algorithm_a_explicitly(tmp_path):
    """算法 A 仅支持 STEP，STL 显式或默认调用算法 A 时必须返回明确错误。"""
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp

    stp = tmp_path / "e.stp"
    stl = tmp_path / "e.stl"
    write_step(elbow(120.0, 11.0, 9.5, 45.0), stp)
    assert _tessellate_to_stl_via_ocp(str(stp), str(stl), tolerance=0.2)

    res = tube_mod.analyze_tube(str(stl), "stl", algorithm="A")
    assert "error" in res
    assert "STEP" in res["error"]
    assert "算法 A" in res["error"]

    res_default = tube_mod.analyze_tube(str(stl), "stl")
    assert "error" in res_default
    assert "算法 A" in res_default["error"]


def test_stl_algorithm_c_centerline_works(tmp_path):
    """新算法 C 为中心线法向，STL 使用算法 C 可正常完成测量。"""
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp

    stp = tmp_path / "straight.stp"
    stl = tmp_path / "straight.stl"
    write_step(elbow(120.0, 11.0, 9.5, 30.0), stp)
    assert _tessellate_to_stl_via_ocp(str(stp), str(stl), tolerance=0.2)

    res = tube_mod.analyze_tube(str(stl), "stl", algorithm="C")
    assert "error" not in res, res
    assert res["algorithm"] == "C"
    assert "profile_lines" not in res
    assert len(res["sections_full"]) >= 6


@pytest.mark.skipif(not (GNT_DIR / "H0A3Z2-DT.stp").is_file(), reason="缺少真实样件 H0A3Z2-DT.stp")
@pytest.mark.parametrize("algorithm", ["A", "C"])
def test_real_h0a3z2_straight_trim_and_algorithms(tmp_path, monkeypatch, algorithm):
    """真实样件 H0A3Z2-DT：新 A（型线法向）纯实测，新 C（中心线法向）保留端部外推；两者均支持直管段切分。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    src = GNT_DIR / "H0A3Z2-DT.stp"
    res = tube_mod.analyze_tube(
        str(src),
        "stp",
        algorithm=algorithm,
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == algorithm

    seg = res["end_straight_segments"]
    large = seg["large_end"]
    small = seg["small_end"]
    assert large["detected"] is True
    assert large["trimmed"] is True
    assert large["length_mm"] == pytest.approx(20.5, abs=1.2)
    assert small["detected"] is True
    assert small["trimmed"] is False
    assert small["tip"]

    sections = res["sections_full"]
    L_s = large["length_mm"]
    straight_rows = [s for s in sections if s.get("end_straight_segment")]
    assert len(straight_rows) >= 2
    assert straight_rows[0]["cumulative_length"] == pytest.approx(0.0, abs=1e-6)
    assert straight_rows[-1]["cumulative_length"] == pytest.approx(L_s, abs=1e-6)
    # 主体起点接续在 L_s 之后，且大径端无 extrapolated 站
    assert sections[0]["measurement_status"] == "measured"
    if algorithm == "C":
        assert res["analysis_quality"]["end_treatment"]["ends"][0].get("skipped_by_straight_segment") is True
    else:
        assert res["analysis_quality"]["engine"] == "profile_normal_brep_v1"
        assert res["analysis_quality"]["extrapolated_station_count"] == 0
        assert all(s["measurement_status"] != "extrapolated" for s in sections)
    assert np.all(np.diff([s["cumulative_length"] for s in sections]) > 0)


@pytest.mark.skipif(not (GNT_DIR / "24TK_2052-2.stp").is_file(), reason="缺少真实样件 24TK_2052-2.stp")
@pytest.mark.parametrize("algorithm", ["A", "C"])
def test_real_2052_oblique_straight_trim_and_algorithms(tmp_path, monkeypatch, algorithm):
    """真实样件 24TK_2052-2：新 A/C 均保留斜向直管段实测与提示。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    src = GNT_DIR / "24TK_2052-2.stp"
    res = tube_mod.analyze_tube(
        str(src),
        "stp",
        algorithm=algorithm,
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == algorithm

    seg = res["end_straight_segments"]
    large = seg["large_end"]
    small = seg["small_end"]
    assert large["detected"] is True
    assert large["trimmed"] is True
    assert 13.0 <= large["length_mm"] <= 16.5
    # 斜向直管段轴线与 X 轴有显著夹角（|ny| > 0.25）
    assert abs(large["axis"][1]) > 0.25
    assert small["detected"] is True
    assert small["trimmed"] is False
    assert 10.0 <= small["length_mm"] <= 16.0
    assert small["tip"]

    sections = res["sections_full"]
    assert sections[0].get("end_straight_segment") is True
    assert sections[0]["measurement_status"] == "measured"
    if algorithm == "C":
        assert res["analysis_quality"]["end_treatment"]["ends"][0].get("skipped_by_straight_segment") is True
    else:
        assert res["analysis_quality"]["engine"] == "profile_normal_brep_v1"
        assert res["analysis_quality"]["extrapolated_station_count"] == 0
        assert all(s["measurement_status"] != "extrapolated" for s in sections)
    assert np.all(np.diff([s["cumulative_length"] for s in sections]) > 0)
    assert res["center_line_length"] > 400.0


@pytest.mark.skipif(not (GNT_DIR / "24TK_1324-1.stp").is_file(), reason="缺少真实样件 24TK_1324-1.stp")
def test_real_1324_no_straight_skip_and_algorithm_a(tmp_path, monkeypatch):
    """真实样件 24TK_1324-1：无大径端直管段自动跳过，算法 A 提取上/下型线正常完成测量。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    src = GNT_DIR / "24TK_1324-1.stp"
    res = tube_mod.analyze_tube(
        str(src),
        "stp",
        algorithm="A",
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == "A"
    assert res["end_straight_segments"]["large_end"]["detected"] is False
    assert res["end_straight_segments"]["large_end"]["trimmed"] is False
    pl = res["profile_lines"]
    assert pl["upper"]["length_mm"] > 700.0
    assert pl["lower"]["length_mm"] > 700.0
    assert pl["reference_side"] in ("upper", "lower")
    assert res["center_line_length"] == pytest.approx(pl["shorter_length_mm"] - 0.2, abs=0.5)


@pytest.mark.skipif(not (GNT_DIR / "24TK_2052-2.stp").is_file(), reason="缺少真实样件 24TK_2052-2.stp")
def test_trim_large_straight_disabled_keeps_full_tube(tmp_path, monkeypatch):
    """关闭 trim_large_straight=False 时跳过直管段切分并保持完整测量。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    canon = canonicalize_step_file(str(GNT_DIR / "24TK_2052-2.stp"), output_path=str(tmp_path / "c.stp"))
    detect_only = detect_end_straight_segments(read_shape(canon["canonical_path"]))
    assert detect_only["large_end"]["detected"] is True

    pl = extract_xoy_profile_lines(read_shape(canon["canonical_path"]))
    assert pl["reference_length_mm"] > 450.0

    # 调用完整算法 A 但关闭直管段切分
    res = tube_mod.analyze_tube(
        str(canon["canonical_path"]),
        "stp",
        algorithm="A",
        use_gpu=False,
        preprocess_canonical=False,
        trim_large_straight=False,
    )
    assert "error" not in res, res
    assert res["end_straight_segments"]["enabled"] is False
    assert res["end_straight_segments"]["large_end"]["trimmed"] is False
    assert all(not s.get("end_straight_segment") for s in res["sections_full"])


def test_pp_api_profile_algorithm_default_trim_and_stl_validation(tmp_path, monkeypatch):
    """验证 /api/pp/upload 默认 A、算法 A 型线参数透传、直管段开关与 STL 明确 400。"""
    import api.pp as pp_api

    stp = tmp_path / "elbow_api.stp"
    write_step(elbow(120.0, 11.0, 9.5, 45.0), stp)

    # 1) /api/pp/upload 支持 algorithm='A' + trim_large_straight='0'
    orig_uploads = pp_api.PP_UPLOADS_DIR
    pp_api.PP_UPLOADS_DIR = str(tmp_path / "pp_uploads")
    sid = None
    try:
        app = Flask(__name__)
        app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
        client = app.test_client()
        resp = client.post(
            "/api/pp/upload",
            data={
                "file": (io.BytesIO(stp.read_bytes()), "elbow_api.stp"),
                "algorithm": "A",
                "trim_large_straight": "0",
            },
        )
        assert resp.status_code == 200
        sid = resp.json["session_id"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            st = client.get("/api/pp/upload-status", query_string={"id": sid}).json
            if st.get("done") or (st.get("progress") or {}).get("done"):
                break
            time.sleep(0.05)
        info = client.get("/api/pp/session-info", query_string={"id": sid}).json
        assert info["success"] is True
        assert info["algorithm"] == "A"
        assert info["trim_large_straight"] is False
        assert info["analysis_quality"]["engine"] == "profile_normal_brep_v1"
        assert info["profile_lines"]["reference_side"] in ("upper", "lower")
    finally:
        pp_api.PP_UPLOADS_DIR = orig_uploads
        if sid:
            pp_api._pp_sessions.pop(sid, None)

    # 2) STL 显式或默认使用算法 A 均返回 400
    from core.pp.tube.stp_engine import _tessellate_to_stl_via_ocp
    stl = tmp_path / "elbow_api.stl"
    assert _tessellate_to_stl_via_ocp(str(stp), str(stl), tolerance=0.2)
    for data in (
        {"file": (io.BytesIO(stl.read_bytes()), "elbow_api.stl"), "algorithm": "A"},
        {"file": (io.BytesIO(stl.read_bytes()), "elbow_default.stl")},
    ):
        bad = client.post("/api/pp/upload", data=data)
        assert bad.status_code == 400
        assert "算法 A（型线法向截面）仅支持 STEP 文件，不支持 STL" in bad.json["message"]

    # 3) /api/pp/upload 支持 profile_reference='upper' 并拒绝非法值
    pp_api.PP_UPLOADS_DIR = str(tmp_path / "pp_uploads2")
    sid2 = None
    try:
        resp_up = client.post(
            "/api/pp/upload",
            data={
                "file": (io.BytesIO(stp.read_bytes()), "elbow_up.stp"),
                "algorithm": "A",
                "profile_reference": "upper",
            },
        )
        assert resp_up.status_code == 200
        sid2 = resp_up.json["session_id"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            st = client.get("/api/pp/upload-status", query_string={"id": sid2}).json
            if st.get("done") or (st.get("progress") or {}).get("done"):
                break
            time.sleep(0.05)
        info2 = client.get("/api/pp/session-info", query_string={"id": sid2}).json
        assert info2["profile_reference"] == "upper"
        assert info2["profile_lines"]["reference_mode"] == "upper"
        assert info2["profile_lines"]["reference_side"] == "upper"

        bad_pp = client.post(
            "/api/pp/upload",
            data={
                "file": (io.BytesIO(stp.read_bytes()), "elbow_bad.stp"),
                "algorithm": "A",
                "profile_reference": "sideways",
            },
        )
        assert bad_pp.status_code == 400
    finally:
        pp_api.PP_UPLOADS_DIR = orig_uploads
        if sid2:
            pp_api._pp_sessions.pop(sid2, None)

def test_entity_cache_matches_options_checks_profile_reference():
    from core.entity.giant_adapter import _cache_matches_options

    analysis_shorter = {
        "algorithm": "A",
        "end_straight_segments": {"enabled": True},
        "profile_lines": {"reference_mode": "shorter", "reference_side": "lower"},
    }
    assert _cache_matches_options(analysis_shorter, "A", True, "shorter") is True
    assert _cache_matches_options(analysis_shorter, "A", True, "upper") is False
    assert _cache_matches_options(analysis_shorter, "A", True, "lower") is False
    # 历史缓存未写 reference_mode 时默认视作 shorter
    legacy_a = {"algorithm": "A", "profile_lines": {"reference_side": "lower"}}
    assert _cache_matches_options(legacy_a, "A", True, "shorter") is True
    assert _cache_matches_options(legacy_a, "A", True, "upper") is False
    # 旧缓存语义不可误复用：旧 A 为中心线（无 profile_lines），旧 C 为型线（有 profile_lines）
    old_centerline_a = {"algorithm": "A", "end_straight_segments": {"enabled": True}}
    assert _cache_matches_options(old_centerline_a, "A", True, "shorter") is False
    new_centerline_c = {"algorithm": "C", "end_straight_segments": {"enabled": True}}
    assert _cache_matches_options(new_centerline_c, "C", True, "shorter") is True
    old_profile_c = {"algorithm": "C", "profile_lines": {"reference_mode": "shorter"}}
    assert _cache_matches_options(old_profile_c, "C", True, "shorter") is False


@pytest.mark.skipif(not (GNT_DIR / "24TK_2052-2.stp").is_file(), reason="缺少真实样件 24TK_2052-2.stp")
def test_real_2052_oblique_step_algorithm_b_keeps_reference_with_alarms(tmp_path, monkeypatch):
    """B 遇到斜向端面时继续输出参考实测，并通过结构化报警标记需复核。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    result = tube_mod.analyze_tube(
        str(GNT_DIR / "24TK_2052-2.stp"), "stp", algorithm="B",
        use_gpu=False, trim_large_straight=True,
    )
    assert "error" not in result, result
    assert result["algorithm"] == "B"
    alarms = result["analysis_quality"].get("alarms") or []
    assert alarms, "B 固定 X 的异常端面必须产生需复核报警"
    assert any(str(a.get("code") or "").startswith("B_END_FACE") for a in alarms)
    assert result["analysis_quality"].get("requires_review") is True
    assert result["end_straight_segments"]["enabled"] is False
    assert result["end_straight_segments"]["large_end"]["detected"] is False


@pytest.mark.skipif(not (GNT_DIR / "24TK_1442-1.stp").is_file(), reason="缺少真实样件 24TK_1442-1.stp")
def test_real_1442_1_algorithm_a_seam_offset_recovery(monkeypatch):
    """真实样件 24TK_1442-1：对称面存在拼缝时自动微偏移避缝完成算法 A 测量。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    res = tube_mod.analyze_tube(
        str(GNT_DIR / "24TK_1442-1.stp"),
        "stp",
        algorithm="A",
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == "A"
    pl = res["profile_lines"]
    assert 724.0 <= pl["upper"]["length_mm"] <= 728.0
    assert 724.0 <= pl["lower"]["length_mm"] <= 728.0
    assert abs(pl.get("section_z_offset_mm", 0.0)) <= 0.1
    assert res["analysis_quality"]["rejected_sections"] == []


@pytest.mark.skipif(
    not (GNT_DIR / "5329911- MY26 CP ALR DT.stp").is_file(),
    reason="缺少真实样件 5329911- MY26 CP ALR DT.stp",
)
def test_real_5329911_algorithm_a_canonical_and_full_sections(monkeypatch):
    """真实样件 5329911：无损刚体变换 + 落盘规范化后算法 A 全管无缺测通过。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    res = tube_mod.analyze_tube(
        str(GNT_DIR / "5329911- MY26 CP ALR DT.stp"),
        "stp",
        algorithm="A",
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    assert res["algorithm"] == "A"
    pl = res["profile_lines"]
    assert 723.0 <= pl["upper"]["length_mm"] <= 728.0
    assert 723.0 <= pl["lower"]["length_mm"] <= 728.0
    assert res["analysis_quality"]["rejected_sections"] == []
    assert len(res["sections_full"]) >= 60


def test_algorithm_a_solid_cylinder_gives_clear_error_no_silent_fallback(tmp_path):
    """实心（非中空）圆柱无法切出双闭环纵剖时，明确报错并提示改用算法 C，绝不静默回退。"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from core.pp.tube.canonical import transform_ocp_shape

    cyl = BRepPrimAPI_MakeCylinder(15.0, 100.0).Shape()
    # 旋转至沿 +X 轴，确保 xOy 切出单一闭合矩形纵剖环
    rot_y90 = np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])
    cyl_x = transform_ocp_shape(cyl, rot_y90)
    with pytest.raises(ValueError, match="建议改用算法 C"):
        extract_xoy_profile_lines(cyl_x)

    solid_stp = tmp_path / "solid_cyl.stp"
    write_step(cyl, solid_stp)
    res = tube_mod.analyze_tube(str(solid_stp), "stp", algorithm="A", use_gpu=False)
    assert isinstance(res, dict) and "error" in res
    assert res.get("algorithm") != "C"

