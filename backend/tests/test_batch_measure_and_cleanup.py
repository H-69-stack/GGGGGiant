"""精简改造与批量排队测量端到端测试。"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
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


@pytest.fixture
def isolated_pp_env(tmp_path, monkeypatch):
    import api.pp as pp_api
    import api.rfm as rfm_api
    from core.pp.design_db import init_database as init_design_db
    from core.pp.thickness_db import init_database

    tube_db = str(tmp_path / "pp_tube.db")
    design_db = str(tmp_path / "pp_design.db")
    uploads_dir = str(tmp_path / "pp_uploads")
    saved_dir = str(tmp_path / "pp_saved")
    os.makedirs(uploads_dir, exist_ok=True)
    os.makedirs(saved_dir, exist_ok=True)
    init_database(tube_db).close()
    init_design_db(design_db).close()

    monkeypatch.setattr(pp_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(pp_api, "PP_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(pp_api, "PP_TUBE_SAVED_DIR", saved_dir)
    monkeypatch.setattr(rfm_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(rfm_api, "PP_DESIGN_DB", design_db)

    with pp_api._batch_lock:
        pp_api._batch_tasks.clear()
        pp_api._batch_order.clear()
    yield tmp_path, tube_db, design_db
    with pp_api._batch_lock:
        pp_api._batch_tasks.clear()
        pp_api._batch_order.clear()


def test_removed_endpoints_return_404(app_client):
    client, headers = app_client
    assert client.get("/api/entity/status", headers=headers).status_code == 404
    assert client.post("/api/rotation/upload", headers=headers).status_code == 404


def test_shaping_without_step_source_returns_clear_chinese_error(app_client, isolated_pp_env):
    from core.pp.design_db import save_design
    from core.pp.thickness_db import save_full_analysis

    tmp_path, tube_db, design_db = isolated_pp_env
    client, headers = app_client

    fake_stl = tmp_path / "only_stl.stl"
    fake_stl.write_text("solid empty\nendsolid empty\n", encoding="utf-8")

    tube_id, err = save_full_analysis(
        file_name="only_stl.stl",
        display_name="only_stl",
        source_file_path=str(fake_stl),
        source_file_type="stl",
        file_hash="",
        payload={"centerline_length": 100.0, "sections_full": [], "wall_thickness_data": []},
        db_path=tube_db,
        origin="pp",
    )
    assert err is None and tube_id > 0

    design_id, derr = save_design(
        display_name="stl_design",
        pp_method="opt_tp",
        vehicle_spec="SPEC",
        tube_number="STL001",
        solution={"L1": 50.0, "T3": 2.0},
        fitness=0.95,
        area_change_rate="10%",
        extension_ratio="1.1",
        source_tube_id=tube_id,
        source_file_path=str(fake_stl),
        source_file_name="only_stl.stl",
        centerline_perimeter_data=[],
        db_path=design_db,
    )
    assert derr is None and design_id > 0

    init_res = client.post(
        "/api/rfm/init-from-design",
        headers=headers,
        json={"design_id": design_id, "operation": "shaping"},
    )
    assert init_res.status_code == 200, init_res.get_data(as_text=True)
    init_body = init_res.get_json()
    assert init_body["source_step_available"] is False
    assert "请在本页上传原始 .stp / .step 文件" in (init_body.get("source_step_error") or "")

    gen_res = client.post(
        "/api/rfm/generate",
        headers=headers,
        json={"session_id": init_body["session_id"]},
    )
    assert gen_res.status_code == 400
    assert "请在本页上传原始 .stp / .step 文件" in gen_res.get_json()["message"]


def test_resave_preserves_stp_extension_and_shaping_upload_restored(app_client, isolated_pp_env):
    import api.rfm as rfm_api
    from core.pp.thickness_db import get_full_analysis, save_full_analysis

    tmp_path, tube_db, _design_db = isolated_pp_env
    client, headers = app_client

    stp_path = tmp_path / "src_part.stp"
    stp_path.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")

    # 1. 复现批量入库后（显示名无后缀）加载再保存的场景：必须保留 .stp 后缀
    wt_rows = [
        {"中心线长度(mm)": float(i * 10), "外径周长(mm)": float(120.0 - i * 1.5), "壁厚(mm)": 2.0}
        for i in range(11)
    ]
    sections_full = [
        {"index": i, "cumulative_length": float(i * 10), "perimeter": float(120.0 - i * 1.5), "wall_thickness": 2.0}
        for i in range(11)
    ]
    tube_id, err = save_full_analysis(
        file_name="24TK_1324-1.stp",
        display_name="24TK_1324-1 [C算法]",
        source_file_path=str(stp_path),
        source_file_type="stp",
        file_hash="",
        payload={
            "centerline_length": 100.0,
            "sections_full": sections_full,
            "wall_thickness_data": wt_rows,
            "centerline_perimeter_data": wt_rows,
            "algorithm": "C",
        },
        db_path=tube_db,
        origin="pp",
    )
    assert err is None and tube_id > 0

    load_res = client.post("/api/pp/tubes/load", headers=headers, json={"tube_id": tube_id})
    assert load_res.status_code == 200
    sid = load_res.get_json()["session_id"]

    sel_res = client.post("/api/pp/qa/select-profile", headers=headers, json={"session_id": sid, "choice": "auto"})
    assert sel_res.status_code == 200, sel_res.get_data(as_text=True)
    fin_res = client.post("/api/pp/qa/finalize-straight", headers=headers, json={"session_id": sid})
    assert fin_res.status_code == 200, fin_res.get_data(as_text=True)

    save_res = client.post(
        "/api/pp/tubes/save",
        headers=headers,
        json={"session_id": sid, "display_name": "24TK_1324-1 [C算法] 确认版", "profile_choice": "auto"},
    )
    assert save_res.status_code == 200, save_res.get_data(as_text=True)
    new_tid = save_res.get_json()["tube_id"]
    rec = get_full_analysis(new_tid, tube_db)
    assert rec is not None
    assert rec["source_file_path"].lower().endswith(".stp")
    assert os.path.isfile(rec["source_file_path"])

    # 2. 兼容历史已保存的无后缀 STEP 文件
    extless = tmp_path / "ea450b68_24TK_1324-1_C"
    extless.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
    resolved = rfm_api._resolve_shaping_step({"source_file_path": str(extless), "source_file_name": "24TK_1324-1 [C算法]"})
    assert os.path.samefile(resolved, extless)

    # 3. 成型页上传原始 STEP 接口已恢复（免加载直接上传有效 STEP）
    real_stp = PARTS_DIR / "H0A3Z2-DT.stp"
    if real_stp.is_file():
        up_res = client.post(
            "/api/rfm/shaping/upload-step",
            headers=headers,
            data={"file": (io.BytesIO(real_stp.read_bytes()), "H0A3Z2-DT.stp")},
            content_type="multipart/form-data",
        )
        assert up_res.status_code == 200, up_res.get_data(as_text=True)
        up_body = up_res.get_json()
        assert up_body["success"] is True
        assert up_body["upload_id"]
        assert up_body["session_id"]


def test_batch_measure_multi_alg_stl_validation_db_and_cancel_clear(
    app_client, isolated_pp_env, monkeypatch
):
    import api.pp as pp_api

    client, headers = app_client
    _tmp_path, _tube_db, _design_db = isolated_pp_env

    def fake_analyze(**kwargs):
        alg = kwargs["algorithm"]
        sections_full = [
            {"index": i, "cumulative_length": float(i * 10), "perimeter": 100.0, "wall_thickness": 2.0, "position": [float(i * 10), 0.0, 0.0]}
            for i in range(11)
        ]
        wt_rows = [
            {"中心线长度(mm)": float(i * 10), "外径周长(mm)": 100.0, "壁厚(mm)": 2.0}
            for i in range(11)
        ]
        results = {
            "algorithm": alg,
            "sparse_step_mm": kwargs["sparse_step_mm"],
            "center_line": {"points": [[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]], "total_length": 100.0},
            "sections": sections_full,
            "sections_full": sections_full,
            "wall_thickness_data": wt_rows,
            "centerline_perimeter_data": wt_rows,
            "centerline_length": 100.0,
            "actual_z_length": 100.0,
            "centerline_endpoint_length": 100.0,
            "volume": 2000.0,
            "segments": {},
        }
        return results, kwargs["save_path"], 0.05, None

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", fake_analyze)

    specs = [
        {"file_index": 0, "filename": "partA.stp", "algorithms": ["A", "C"], "trim_large_straight": True, "profile_reference": "upper"},
        {"file_index": 1, "filename": "partB.stl", "algorithms": ["A", "C"], "trim_large_straight": False, "profile_reference": "shorter"},
    ]
    res = client.post(
        "/api/pp/batch-measure/submit",
        headers=headers,
        data={
            "specs": json.dumps(specs, ensure_ascii=False),
            "files": [
                (io.BytesIO(b"ISO-10303-21;\nEND-ISO-10303-21;\n"), "partA.stp"),
                (io.BytesIO(b"solid b\nendsolid b\n"), "partB.stl"),
            ],
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 200, res.get_data(as_text=True)
    sub_body = res.get_json()
    assert sub_body["success"] is True
    assert len(sub_body["tasks"]) == 4

    deadline = time.time() + 10.0
    tasks = []
    while time.time() < deadline:
        t_res = client.get("/api/pp/batch-measure/tasks", headers=headers)
        assert t_res.status_code == 200
        tasks = t_res.get_json()["tasks"]
        if all(t["status"] in ("done", "failed", "cancelled") for t in tasks):
            break
        time.sleep(0.05)

    assert len(tasks) == 4
    by_key = {(t["filename"], t["algorithm"]): t for t in tasks}
    # 新语义：算法 A 为型线法向（仅 STEP），STL 的 A 明确失败，C（中心线法向）正常完成。
    assert by_key[("partB.stl", "A")]["status"] == "failed"
    assert "不支持 STL" in by_key[("partB.stl", "A")]["error"]
    assert by_key[("partB.stl", "C")]["status"] == "done"

    for key, expected_name in [
        (("partA.stp", "A"), "partA [A算法]"),
        (("partA.stp", "C"), "partA [C算法]"),
        (("partB.stl", "C"), "partB [C算法]"),
    ]:
        row = by_key[key]
        assert row["status"] == "done", row
        assert row["display_name"] == expected_name
        assert row["tube_id"] > 0

    # 验证批量测量完成后仅写入 origin='batch'（待确认记录），绝不直接进入工艺优化库或硬模成型加载列表
    expected_batch_names = {"partA [A算法]", "partA [C算法]", "partB [C算法]"}
    pp_list_res = client.get("/api/pp/tubes?origin=pp", headers=headers)
    assert pp_list_res.status_code == 200
    pp_names = {t["显示名称"] for t in pp_list_res.get_json()["tubes"]}
    assert expected_batch_names.isdisjoint(pp_names)

    rfm_list_res = client.get("/api/rfm/db-tubes", headers=headers)
    assert rfm_list_res.status_code == 200
    rfm_names = {t["display_name"] for t in rfm_list_res.get_json()["tubes"]}
    assert expected_batch_names.isdisjoint(rfm_names)

    batch_list_res = client.get("/api/pp/tubes?origin=batch", headers=headers)
    assert batch_list_res.status_code == 200
    batch_rows = batch_list_res.get_json()["tubes"]
    assert expected_batch_names.issubset({t["显示名称"] for t in batch_rows})
    assert all(t["来源"] == "batch" for t in batch_rows if t["显示名称"] in expected_batch_names)

    all_list_res = client.get("/api/pp/tubes", headers=headers)
    assert all_list_res.status_code == 200
    assert expected_batch_names.issubset({t["显示名称"] for t in all_list_res.get_json()["tubes"]})

    load_res = client.post(
        "/api/pp/tubes/load",
        headers=headers,
        json={"tube_id": by_key[("partA.stp", "C")]["tube_id"]},
    )
    assert load_res.status_code == 200
    assert load_res.get_json()["algorithm"] == "C"

    # 测试取消排队 + 清空已结束任务
    gate = threading.Event()

    def slow_analyze(**kwargs):
        gate.wait(timeout=5.0)
        return fake_analyze(**kwargs)

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", slow_analyze)
    monkeypatch.setenv("GTAPP_BATCH_MEASURE_PARALLEL", "1")

    res2 = client.post(
        "/api/pp/batch-measure/submit",
        headers=headers,
        data={
            "specs": json.dumps([{"file_index": 0, "filename": "q.stp", "algorithms": ["A", "B"]}]),
            "files": [(io.BytesIO(b"ISO-10303-21;\n"), "q.stp")],
        },
        content_type="multipart/form-data",
    )
    assert res2.status_code == 200
    time.sleep(0.1)
    cancel_res = client.post("/api/pp/batch-measure/cancel", headers=headers, json={})
    assert cancel_res.status_code == 200
    assert cancel_res.get_json()["cancelled"] >= 1
    gate.set()

    deadline2 = time.time() + 10.0
    while time.time() < deadline2:
        t_res = client.get("/api/pp/batch-measure/tasks", headers=headers)
        if all(t["status"] in ("done", "failed", "cancelled") for t in t_res.get_json()["tasks"]):
            break
        time.sleep(0.05)

    clr_res = client.post("/api/pp/batch-measure/clear", headers=headers, json={})
    assert clr_res.status_code == 200
    assert clr_res.get_json()["removed"] >= 5
    after = client.get("/api/pp/batch-measure/tasks", headers=headers).get_json()["tasks"]
    assert after == []


def test_batch_measure_real_step_a_and_c_end_to_end(app_client, isolated_pp_env):
    stp = PARTS_DIR / "24TK_1324-1.stp"
    if not stp.is_file():
        pytest.skip("缺少 24TK_1324-1.stp")

    from core.pp.thickness_db import get_full_analysis

    _tmp_path, tube_db, _design_db = isolated_pp_env
    client, headers = app_client

    specs = [
        {
            "file_index": 0,
            "filename": "24TK_1324-1.stp",
            "algorithms": ["A", "C"],
            "trim_large_straight": True,
            "profile_reference": "shorter",
        }
    ]
    res = client.post(
        "/api/pp/batch-measure/submit",
        headers=headers,
        data={
            "specs": json.dumps(specs),
            "use_gpu": "false",
            "files": [(io.BytesIO(stp.read_bytes()), "24TK_1324-1.stp")],
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 200, res.get_data(as_text=True)

    deadline = time.time() + 360.0
    tasks = []
    while time.time() < deadline:
        t_res = client.get("/api/pp/batch-measure/tasks", headers=headers)
        tasks = t_res.get_json()["tasks"]
        if len(tasks) == 2 and all(t["status"] in ("done", "failed", "cancelled") for t in tasks):
            break
        time.sleep(0.5)

    assert len(tasks) == 2
    for t in tasks:
        assert t["status"] == "done", t
        assert t["centerline_length"] > 200.0
        assert t["sections_count"] > 50
        assert t["recommended_segments"] in (1, 2, 3, 4)
        rec = get_full_analysis(t["tube_id"], tube_db)
        assert rec is not None
        assert rec["source_file_type"] == "stp"
        assert os.path.isfile(rec["source_file_path"])
