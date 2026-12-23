"""外壁实体Demo 接入硬模成型（成型）与一体化流水线自动化测试。"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
PARTS_DIR = REPO_ROOT / "gnt管件"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GTAPP_LICENSE_GATE", "0")
os.environ.setdefault("GTAPP_DEV_TOOLS", "1")


@pytest.fixture(scope="module")
def app_client():
    from app import create_app

    app = create_app()
    app.config.update(TESTING=True)
    client = app.test_client()
    res = client.post("/api/auth/login", json={"id": "admin", "password": "Admin@2027"})
    assert res.status_code == 200
    token = res.get_json()["token"]
    return client, {"X-Auth-Token": token}


@pytest.mark.parametrize("part_name", ["H0A3Z2-DT", "24TK_2052-2", "24TK_1324-1"])
def test_outer_cavity_ab_three_aligned_on_representative_parts(part_name: str):
    from core.rfm.outer_envelope import build_outer_cavity

    stp = PARTS_DIR / f"{part_name}.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    res = build_outer_cavity(
        stp,
        parting="ab",
        parting_topology="three",
        coordinates="aligned",
        include_preview=True,
    )
    assert res.output_faces == 3
    assert res.parting_edges == 0
    assert res.parting_wires == 0
    assert res.coordinates == "aligned"
    assert abs(res.bbox[0]) < 1.0, f"{part_name} 小端未对齐至原点附近: bbox={res.bbox}"
    assert res.bbox[3] > 200.0, f"{part_name} 大端未朝向 +X: bbox={res.bbox}"
    assert res.output_volume_mm3 > res.source_volume_mm3

    pm = res.parting_measurements
    assert pm["surface_deviation_mm"] < 0.5
    assert pm["cap_deviation_mm"] < 0.01
    assert pm["isocline_max_angle_deg"] < 1e-5
    assert len(pm["end_outline_deviations_mm"]) == 2

    if part_name == "24TK_1324-1":
        assert len(res.trim_cuts) >= 1, "24TK_1324-1 应自动触发非平面管口切平"

    pv = res.preview_data
    assert pv is not None
    assert [p["kind"] for p in pv["parts"]] == ["shell", "caps"]
    assert pv["lines"] == []
    assert all(len(p["v"]) > 30 and len(p["t"]) > 30 for p in pv["parts"])


@pytest.mark.parametrize("part_name", ["H0A3Z2-DT", "24TK_2052-2"])
def test_outer_cavity_ab_four_aligned_legacy_compat(part_name: str):
    from core.rfm.outer_envelope import build_outer_cavity

    stp = PARTS_DIR / f"{part_name}.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    res = build_outer_cavity(
        stp,
        parting="ab",
        parting_topology="four",
        coordinates="aligned",
        include_preview=True,
    )
    assert res.output_faces == 4
    assert res.parting_edges == 2
    assert res.parting_wires == 2
    assert [p["kind"] for p in res.preview_data["parts"]] == ["wall_a", "wall_b", "caps"]
    assert len(res.preview_data["lines"]) == 2


def test_outer_cavity_modes_cd_exact_and_none_aligned():
    from core.rfm.outer_envelope import build_outer_cavity

    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip("缺少 24TK_2052-2.stp")

    res_cd = build_outer_cavity(stp, parting="cd", angle=45.0, parting_topology="four", coordinates="aligned")
    assert res_cd.output_faces == 4
    assert res_cd.parting_edges == 2
    assert res_cd.parting_angle_deg == 45.0
    assert res_cd.parting_measurements["surface_deviation_mm"] < 0.5

    res_exact = build_outer_cavity(stp, parting="ab", parting_topology="exact", coordinates="aligned")
    assert res_exact.output_faces > 4
    assert res_exact.parting_wires == 2
    assert res_exact.parting_edges >= 2
    assert abs(res_exact.bbox[0]) < 1.0 and res_exact.bbox[3] > 200.0

    # 重点：none 模式也必须统一执行对齐坐标
    res_none = build_outer_cavity(stp, parting="none", coordinates="aligned", include_preview=True)
    assert res_none.output_faces > 4
    assert res_none.parting_edges == 0
    assert res_none.bbox[0] == pytest.approx(res_exact.bbox[0], abs=0.05)
    assert res_none.bbox[3] == pytest.approx(res_exact.bbox[3], abs=0.05)
    assert res_none.preview_data["parts"][0]["kind"] == "shell"


def test_rfm_shaping_upload_generate_mold_and_error_handling(app_client):
    from core.common.solid_geometry import valid_solid
    from core.rfm.outer_envelope.engine import read_step_buffer

    client, headers = app_client
    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip("缺少 24TK_2052-2.stp")

    # 1. 通过成型页上传 STEP 或会话关联 STEP 并生成
    from api import rfm as rfm_api

    sid = "rfm_test_outer_ok"
    rfm_api._save_sess(
        sid,
        {
            "operation": "shaping",
            "config": {
                "parting_mode": "ab",
                "parting_topology": "three",
                "parting_angle": 45.0,
                "mold_enabled": False,
            },
            "source_file_path": str(stp),
            "source_file_name": "24TK_2052-2.stp",
            "part_label": "24TK_2052-2",
        },
    )

    proc_res = client.post(
        "/api/rfm/process",
        headers=headers,
        json={
            "session_id": sid,
            "config": {
                "parting_mode": "ab",
                "parting_topology": "three",
                "parting_angle": 45.0,
                "mold_enabled": False,
            },
        },
    )
    assert proc_res.status_code == 200

    gen_res = client.post(
        "/api/rfm/generate",
        headers=headers,
        json={"session_id": sid},
    )
    assert gen_res.status_code == 200, gen_res.get_data(as_text=True)
    gen_body = gen_res.get_json()
    assert gen_body["entity"]["route"] == "outer_envelope"
    assert gen_body["entity"]["faces"] == 3
    assert gen_body["entity"]["parting_edges"] == 0
    assert gen_body["entity"]["coordinates"] == "aligned"
    assert gen_body["download_name"] == "24TK_2052-2_成型_外径形腔.step"
    assert gen_body["envelope_preview"] is not None
    assert gen_body["envelope_preview"]["lines"] == []

    pv_res = client.get(f"/api/rfm/shaping-preview/{sid}", headers=headers)
    assert pv_res.status_code == 200
    assert [p["kind"] for p in pv_res.get_json()["preview"]["parts"]] == ["shell", "caps"]

    dl_res = client.get(f"/api/rfm/download/{sid}", headers=headers)
    assert dl_res.status_code == 200
    valid_solid(read_step_buffer(dl_res.data))

    # 2. 开启反切模具对新生成的 3 面外壁实体做反切
    client.post(
        "/api/rfm/process",
        headers=headers,
        json={
            "session_id": sid,
            "config": {
                "parting_mode": "ab",
                "parting_topology": "three",
                "mold_enabled": True,
                "mold_auto_size": True,
                "mold_margin": 12,
            },
        },
    )
    mold_res = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert mold_res.status_code == 200, mold_res.get_data(as_text=True)
    assert mold_res.get_json()["model_kind"] == "mold"
    mold_dl = client.get(f"/api/rfm/download/{sid}", headers=headers)
    assert mold_dl.status_code == 200
    valid_solid(read_step_buffer(mold_dl.data))

    # 3. 源件为 STL 时直接拒绝，不静默回退旧算法
    from api import rfm as rfm_api

    stl_sid = "rfm_test_stl_reject"
    rfm_api._save_sess(
        stl_sid,
        {
            "operation": "shaping",
            "config": {"parting_mode": "ab", "parting_topology": "four"},
            "source_file_path": str(PARTS_DIR / "fake_tube.stl"),
            "source_file_name": "fake_tube.stl",
            "part_label": "fake_tube",
        },
    )
    bad_res = client.post("/api/rfm/generate", headers=headers, json={"session_id": stl_sid})
    assert bad_res.status_code == 400
    assert "STL" in bad_res.get_json()["message"]


def test_entity_route_pref_and_outer_envelope_orchestrator(tmp_path, monkeypatch):
    from core.entity import contracts, orchestrator, route_prefs, settings

    out_root = tmp_path / "entity_out"
    out_root.mkdir()
    monkeypatch.setattr(settings, "OUT_ROOT", out_root)

    # 1. route-pref 角度校验与偏好设置（非法角度 0° 回落默认 45.0°）
    prefs_bad = route_prefs.set_model_pref(
        {"version": 1, "parts": {}}, "24TK_2052-2", "成型_外径形腔", parting_mode="cd", parting_angle=0
    )
    assert route_prefs.get_model_pref(prefs_bad, "24TK_2052-2", "成型_外径形腔")["parting_angle"] == pytest.approx(
        route_prefs.DEFAULT_SHAPING_ANGLE
    )

    prefs_cd0 = route_prefs.set_model_pref(
        {"version": 1, "parts": {}},
        "24TK_2052-2",
        "成型_外径形腔",
        parting_mode="cd",
        parting_topology="four",
        parting_angle=30,
    )
    pref_val = route_prefs.get_model_pref(prefs_cd0, "24TK_2052-2", "成型_外径形腔")
    assert pref_val["parting_mode"] == "cd"
    assert pref_val["parting_topology"] == "four"
    assert pref_val["parting_angle"] == pytest.approx(30.0)

    # 2. orchestrator 仅跑 成型_外径形腔（跳过耗时截面测量）并校验偏好变更缓存失效
    if not (PARTS_DIR / "24TK_2052-2.stp").is_file():
        pytest.skip("缺少 24TK_2052-2.stp")

    prefs_ab = {"version": 1, "parts": {}}
    ctx_ab = contracts.PipelineContext(
        src_dir=str(PARTS_DIR),
        out_root=str(out_root),
        parts=["24TK_2052-2"],
        routes=("c1",),
        models=("成型_外径形腔",),
        options={"route_prefs": prefs_ab},
    )
    rep1 = orchestrator.run_part(ctx_ab, "24TK_2052-2")
    assert rep1.results[0].status == "ok"
    assert rep1.results[0].rule == "outer_envelope"
    assert rep1.results[0].faces == 4
    assert os.path.isfile(rep1.results[0].step)

    # 写 report.json 以便断点续跑核对
    report_path = Path(out_root) / "24TK_2052-2" / "report.json"
    report_path.write_text(json.dumps(rep1.to_dict(), ensure_ascii=False), encoding="utf-8")

    # 同配置 resume=True 应命中缓存
    rep2 = orchestrator.run_part(ctx_ab, "24TK_2052-2")
    assert rep2.results[0].status == "cached"

    # 改为 cd 30° 后，即使不传 force=True，也必须重算！
    prefs_cd = route_prefs.set_model_pref(
        prefs_ab, "24TK_2052-2", "成型_外径形腔", parting_mode="cd", parting_angle=30.0
    )
    ctx_cd = contracts.PipelineContext(
        src_dir=str(PARTS_DIR),
        out_root=str(out_root),
        parts=["24TK_2052-2"],
        routes=("c1",),
        models=("成型_外径形腔",),
        options={"route_prefs": prefs_cd},
    )
    rep3 = orchestrator.run_part(ctx_cd, "24TK_2052-2")
    assert rep3.results[0].status == "ok"
    assert rep3.results[0].artifacts["parting_mode"] == "cd"
    assert rep3.results[0].artifacts["parting_angle_deg"] == pytest.approx(30.0)
