# -*- coding: utf-8 -*-
"""双库禁止重名、批量排队重名拦截、安全真删库与内存会话清理回归测试。"""
import os
import sys

import pytest
from flask import Flask

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _make_app(tmp_path, monkeypatch):
    import api.pp as pp_api
    import core.pp.design_db as design_db

    tube_db = str(tmp_path / "tube_analysis.db")
    des_db = str(tmp_path / "pp_design.db")
    monkeypatch.setattr(pp_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(
        pp_api,
        "design_display_name_exists",
        lambda name, exclude_id=None: design_db.design_display_name_exists(
            name, exclude_id=exclude_id, db_path=des_db
        ),
    )
    monkeypatch.setattr(
        pp_api,
        "save_pp_design",
        lambda **kw: design_db.save_design(db_path=des_db, **kw),
    )
    monkeypatch.setattr(
        pp_api,
        "rename_pp_design",
        lambda did, name: design_db.rename_design(did, name, db_path=des_db),
    )
    monkeypatch.setattr(
        pp_api,
        "delete_pp_designs",
        lambda ids: design_db.delete_designs(ids, db_path=des_db),
    )
    app = Flask(__name__)
    app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
    return app, pp_api, tube_db, des_db


def _pass_results(length=100.0):
    from core.pp.profile_qa.pipeline import (
        choose_profile,
        finalize_straight,
        initialize_qa_from_records,
    )

    rows = [
        {"中心线长度(mm)": float(i * 10), "外径周长(mm)": 150.0 - i * 2.0, "壁厚(mm)": 1.5}
        for i in range(11)
    ]
    qa = finalize_straight(initialize_qa_from_records(rows, centerline_length=length))
    qa = choose_profile(qa, "auto", centerline_length=length)
    return {
        "algorithm": "A",
        "centerline_length": length,
        "sections_full": [{"cumulative_length": r["中心线长度(mm)"], "perimeter": r["外径周长(mm)"], "wall_thickness": 1.5} for r in rows],
        "wall_thickness_data": rows,
        "centerline_perimeter_data": rows,
        "qa": qa,
    }


def test_tube_save_rename_delete_duplicate_rules(tmp_path, monkeypatch):
    from core.pp.thickness_db import get_full_analysis, save_full_analysis

    app, pp_api, tube_db, _des_db = _make_app(tmp_path, monkeypatch)
    client = app.test_client()

    sid1 = "sess_dup_1"
    monkeypatch.setitem(pp_api._pp_sessions, sid1, {"results": _pass_results(), "original_filename": "H0A2Z3-DT.stp"})
    r1 = client.post("/api/pp/tubes/save", json={"session_id": sid1, "display_name": "H0A2Z3-DT [A算法]", "profile_choice": "auto"})
    assert r1.status_code == 200, r1.json
    tid1 = r1.json["tube_id"]

    # 忽略首尾空格重名 -> 409，且不重复叠加研磨余量到内存会话
    sid2 = "sess_dup_2"
    monkeypatch.setitem(pp_api._pp_sessions, sid2, {"results": _pass_results(), "original_filename": "H0A2Z3-DT.stp"})
    r_dup = client.post(
        "/api/pp/tubes/save",
        json={"session_id": sid2, "display_name": "  H0A2Z3-DT [A算法]  ", "profile_choice": "auto", "grind_allowance_mm": 0.5},
    )
    assert r_dup.status_code == 409
    assert r_dup.json["code"] == "DUPLICATE_NAME"
    assert "已存在" in r_dup.json["message"]
    assert not pp_api._pp_sessions[sid2]["results"].get("grind_allowance_mm")

    # 不同算法后缀允许共存
    r2 = client.post("/api/pp/tubes/save", json={"session_id": sid2, "display_name": "H0A2Z3-DT [C算法]", "profile_choice": "auto"})
    assert r2.status_code == 200, r2.json
    tid2 = r2.json["tube_id"]

    # 重命名冲突 -> 409；重命名为自身原名放行；新名成功
    ren_dup = client.post("/api/pp/tubes/rename", json={"tube_id": tid2, "name": "H0A2Z3-DT [A算法]"})
    assert ren_dup.status_code == 409
    assert ren_dup.json["code"] == "DUPLICATE_NAME"

    ren_self = client.post("/api/pp/tubes/rename", json={"tube_id": tid2, "name": "H0A2Z3-DT [C算法]"})
    assert ren_self.status_code == 200

    ren_ok = client.post("/api/pp/tubes/rename", json={"tube_id": tid2, "name": "H0A2Z3-DT [C算法-新]"})
    assert ren_ok.status_code == 200

    # 删库记录同步清理内存会话 db_{tid}，原名可重新保存
    monkeypatch.setitem(pp_api._pp_sessions, f"db_{tid1}", {"results": {}})
    del_res = client.post("/api/pp/tubes/delete", json={"ids": [tid1]})
    assert del_res.status_code == 200
    assert del_res.json["deleted"] == 1
    assert f"db_{tid1}" not in pp_api._pp_sessions
    assert get_full_analysis(tid1, tube_db) is None

    r_reuse = client.post("/api/pp/tubes/save", json={"session_id": sid1, "display_name": "H0A2Z3-DT [A算法]", "profile_choice": "auto"})
    assert r_reuse.status_code == 200, r_reuse.json

    # 两个记录共用同一源文件副本时，删其一不误删磁盘文件
    shared = tmp_path / "shared.stp"
    shared.write_text("ISO-10303-21;\n", encoding="utf-8")
    t_a, err_a = save_full_analysis("a.stp", "SHARED-A", str(shared), "stp", "", {"sections_full": []}, db_path=tube_db)
    t_b, err_b = save_full_analysis("b.stp", "SHARED-B", str(shared), "stp", "", {"sections_full": []}, db_path=tube_db)
    assert err_a is None and err_b is None
    client.post("/api/pp/tubes/delete", json={"ids": [t_a]})
    assert shared.exists()
    client.post("/api/pp/tubes/delete", json={"ids": [t_b]})
    assert not shared.exists()


def test_batch_save_rejects_duplicate_display_name(tmp_path, monkeypatch):
    app, pp_api, tube_db, _des_db = _make_app(tmp_path, monkeypatch)
    stp = tmp_path / "partX.stp"
    stp.write_text("ISO-10303-21;\n", encoding="utf-8")
    monkeypatch.setattr(pp_api, "_persist_source_file_copy", lambda *a, **k: (str(stp), ""))

    tid, name, _rec = pp_api._save_batch_result_to_db(
        effective_path=str(stp),
        original_name="partX.stp",
        file_type="stp",
        algorithm="A",
        session_results=_pass_results(),
    )
    assert tid > 0 and name == "partX [A算法]"

    with pytest.raises(RuntimeError, match="已存在"):
        pp_api._save_batch_result_to_db(
            effective_path=str(stp),
            original_name="partX.stp",
            file_type="stp",
            algorithm="A",
            session_results=_pass_results(),
        )


def test_design_save_rename_delete_duplicate_rules(tmp_path, monkeypatch):
    app, pp_api, _tube_db, _des_db = _make_app(tmp_path, monkeypatch)
    client = app.test_client()
    sid = "sess_des"
    monkeypatch.setitem(pp_api._pp_sessions, sid, {"results": _pass_results(), "original_filename": "demo.stp"})

    payload = {
        "session_id": sid,
        "display_name": "DESIGN-ALPHA",
        "vehicle_spec": "V1",
        "tube_number": "T1",
        "pp_method": "仅扩口",
        "solution": {"LL": 100.0},
    }
    r1 = client.post("/api/pp/design/save", json=payload)
    assert r1.status_code == 200, r1.json
    d1 = r1.json["design_id"]

    # 重名保存 -> 409
    r_dup = client.post("/api/pp/design/save", json={**payload, "display_name": " DESIGN-ALPHA "})
    assert r_dup.status_code == 409
    assert r_dup.json["code"] == "DUPLICATE_NAME"

    r2 = client.post("/api/pp/design/save", json={**payload, "display_name": "DESIGN-BETA"})
    assert r2.status_code == 200
    d2 = r2.json["design_id"]

    # 重名重命名 -> 409
    ren_dup = client.post("/api/pp/design/rename", json={"design_id": d2, "name": "DESIGN-ALPHA"})
    assert ren_dup.status_code == 409
    assert ren_dup.json["code"] == "DUPLICATE_NAME"

    # 删除后允许复用原名
    del_res = client.post("/api/pp/design/delete", json={"ids": [d1]})
    assert del_res.status_code == 200
    assert del_res.json["deleted"] == 1
    r_reuse = client.post("/api/pp/design/save", json=payload)
    assert r_reuse.status_code == 200


def _setup_batch_env(tmp_path, monkeypatch):
    import api.pp as pp_api

    uploads_dir = str(tmp_path / "pp_uploads")
    os.makedirs(uploads_dir, exist_ok=True)
    app, pp_api, tube_db, des_db = _make_app(tmp_path, monkeypatch)
    monkeypatch.setattr(pp_api, "PP_UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(pp_api, "OCP_AVAILABLE", True)
    with pp_api._batch_lock:
        pp_api._batch_tasks.clear()
        pp_api._batch_order.clear()
    return app, pp_api, tube_db, des_db


def test_batch_submit_rejects_all_duplicates_before_measure(tmp_path, monkeypatch):
    import io
    import json
    from core.pp.thickness_db import save_full_analysis

    app, pp_api, tube_db, _des_db = _setup_batch_env(tmp_path, monkeypatch)
    client = app.test_client()

    tid, err = save_full_analysis(
        "partX.stp", "partX [A算法]", "", "stp", "", _pass_results(), db_path=tube_db
    )
    assert tid > 0 and err is None

    analyze_calls = []

    def spy_analyze(**kwargs):
        analyze_calls.append(kwargs["algorithm"])
        return _pass_results(), kwargs["save_path"], 0.01, None

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", spy_analyze)
    monkeypatch.setattr(pp_api, "_persist_source_file_copy", lambda p, *a, **k: (p, ""))

    res = client.post(
        "/api/pp/batch-measure/submit",
        data={
            "specs": json.dumps([{"file_index": 0, "filename": "partX.stp", "algorithms": ["A"]}]),
            "files": [(io.BytesIO(b"ISO-10303-21;\nEND-ISO-10303-21;\n"), "partX.stp")],
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 409, res.get_data(as_text=True)
    body = res.get_json()
    assert body["code"] == "DUPLICATE_NAME"
    assert "partX [A算法]" in body["duplicates"]
    assert analyze_calls == []
    with pp_api._batch_lock:
        assert len(pp_api._batch_tasks) == 0


def test_batch_submit_mixed_skips_duplicate_and_runs_valid(tmp_path, monkeypatch):
    import io
    import json
    import time
    from core.pp.thickness_db import save_full_analysis

    app, pp_api, tube_db, _des_db = _setup_batch_env(tmp_path, monkeypatch)
    client = app.test_client()

    tid, err = save_full_analysis(
        "partX.stp", "partX [A算法]", "", "stp", "", _pass_results(), db_path=tube_db
    )
    assert tid > 0 and err is None

    analyze_calls = []

    def spy_analyze(**kwargs):
        analyze_calls.append((kwargs["original_filename"], kwargs["algorithm"]))
        res_data = _pass_results()
        res_data["algorithm"] = kwargs["algorithm"]
        return res_data, kwargs["save_path"], 0.01, None

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", spy_analyze)
    monkeypatch.setattr(pp_api, "_persist_source_file_copy", lambda p, *a, **k: (p, ""))

    res = client.post(
        "/api/pp/batch-measure/submit",
        data={
            "specs": json.dumps([{"file_index": 0, "filename": "partX.stp", "algorithms": ["A", "C"]}]),
            "files": [(io.BytesIO(b"ISO-10303-21;\nEND-ISO-10303-21;\n"), "partX.stp")],
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 200, res.get_data(as_text=True)
    body = res.get_json()
    assert body["queued_count"] == 1
    assert body["rejected_count"] == 1

    deadline = time.time() + 10.0
    tasks = []
    while time.time() < deadline:
        tasks = client.get("/api/pp/batch-measure/tasks").get_json()["tasks"]
        if len(tasks) == 2 and all(t["status"] in ("done", "failed", "cancelled") for t in tasks):
            break
        time.sleep(0.05)

    by_alg = {t["algorithm"]: t for t in tasks}
    assert by_alg["A"]["status"] == "failed"
    assert by_alg["A"]["pct"] == 0
    assert "未开始测量" in by_alg["A"]["error"]
    assert by_alg["C"]["status"] == "done"
    assert by_alg["C"]["display_name"] == "partX [C算法]"
    assert analyze_calls == [("partX.stp", "C")]


def test_batch_submit_rejects_duplicate_already_in_queue(tmp_path, monkeypatch):
    import io
    import json
    import threading
    import time

    app, pp_api, _tube_db, _des_db = _setup_batch_env(tmp_path, monkeypatch)
    client = app.test_client()

    gate = threading.Event()
    started = threading.Event()
    analyze_calls = []

    def blocking_analyze(**kwargs):
        analyze_calls.append((kwargs["original_filename"], kwargs["algorithm"]))
        started.set()
        gate.wait(timeout=5.0)
        return _pass_results(), kwargs["save_path"], 0.01, None

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", blocking_analyze)
    monkeypatch.setattr(pp_api, "_persist_source_file_copy", lambda p, *a, **k: (p, ""))

    r1 = client.post(
        "/api/pp/batch-measure/submit",
        data={
            "specs": json.dumps([{"file_index": 0, "filename": "partY.stp", "algorithms": ["A"]}]),
            "files": [(io.BytesIO(b"ISO-10303-21;\nEND-ISO-10303-21;\n"), "partY.stp")],
        },
        content_type="multipart/form-data",
    )
    assert r1.status_code == 200
    assert started.wait(timeout=5.0)

    try:
        r2 = client.post(
            "/api/pp/batch-measure/submit",
            data={
                "specs": json.dumps([{"file_index": 0, "filename": "partY.stp", "algorithms": ["A"]}]),
                "files": [(io.BytesIO(b"ISO-10303-21;\nEND-ISO-10303-21;\n"), "partY.stp")],
            },
            content_type="multipart/form-data",
        )
        assert r2.status_code == 409
        assert r2.get_json()["code"] == "DUPLICATE_NAME"
        assert "测量队列中" in r2.get_json()["message"]
    finally:
        gate.set()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        tasks = client.get("/api/pp/batch-measure/tasks").get_json()["tasks"]
        if tasks and all(t["status"] in ("done", "failed", "cancelled") for t in tasks):
            break
        time.sleep(0.05)

    assert len(analyze_calls) == 1


def test_run_batch_task_rechecks_duplicate_before_analyze(tmp_path, monkeypatch):
    from core.pp.thickness_db import save_full_analysis

    _app, pp_api, tube_db, _des_db = _setup_batch_env(tmp_path, monkeypatch)
    stp = tmp_path / "partZ.stp"
    stp.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    task_id = "bm_recheck_01"
    with pp_api._batch_lock:
        pp_api._batch_tasks[task_id] = {
            "task_id": task_id,
            "batch_id": "batch_test",
            "filename": "partZ.stp",
            "file_type": "stp",
            "algorithm": "A",
            "profile_reference": "shorter",
            "trim_large_straight": True,
            "sparse_step_mm": 25.0,
            "use_gpu_override": None,
            "compute_backend": None,
            "cpu_guard_held": False,
            "save_path": str(stp),
            "canonical_path": str(tmp_path / "canonical_partZ.stp"),
            "status": "queued",
            "pct": 0,
            "message": "排队中",
            "error": None,
        }

    # 模拟排队等待期间数据库被写入同名记录
    tid, err = save_full_analysis(
        "partZ.stp", "partZ [A算法]", "", "stp", "", _pass_results(), db_path=tube_db
    )
    assert tid > 0 and err is None

    analyze_calls = []

    def spy_analyze(**kwargs):
        analyze_calls.append(kwargs["original_filename"])
        return _pass_results(), kwargs["save_path"], 0.01, None

    monkeypatch.setattr(pp_api, "_analyze_tube_file_to_session_results", spy_analyze)

    pp_api._run_batch_task(task_id)

    assert analyze_calls == []
    with pp_api._batch_lock:
        task = pp_api._batch_tasks[task_id]
        assert task["status"] == "failed"
        assert task["pct"] == 0
        assert "未开始测量" in (task["error"] or "")


def test_batch_record_isolated_until_qa_confirmed_save(tmp_path, monkeypatch):
    from api.pp_qa import pp_qa_bp
    import api.rfm as rfm_api

    app, pp_api, tube_db, _des_db = _setup_batch_env(tmp_path, monkeypatch)
    monkeypatch.setattr(rfm_api, "PP_TUBE_DB", tube_db)
    app.register_blueprint(pp_qa_bp, url_prefix="/api/pp")
    app.register_blueprint(rfm_api.rfm_bp, url_prefix="/api/rfm")
    client = app.test_client()

    stp = tmp_path / "partIso.stp"
    stp.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    monkeypatch.setattr(pp_api, "_persist_source_file_copy", lambda p, *a, **k: (str(stp), ""))

    # 构造未做 QA_PASS / 未确认保存的原始测量结果
    raw_results = {
        "algorithm": "A",
        "centerline_length": 100.0,
        "sections_full": [
            {"cumulative_length": float(i * 10), "perimeter": 150.0 - i * 2.0, "wall_thickness": 1.5}
            for i in range(11)
        ],
        "wall_thickness_data": [
            {"中心线长度(mm)": float(i * 10), "外径周长(mm)": 150.0 - i * 2.0, "壁厚(mm)": 1.5}
            for i in range(11)
        ],
    }
    tid, name, _rec = pp_api._save_batch_result_to_db(
        effective_path=str(stp),
        original_name="partIso.stp",
        file_type="stp",
        algorithm="A",
        session_results=raw_results,
    )
    assert tid > 0 and name == "partIso [A算法]"

    # 批量原测记录只出现在 origin='batch' 和全量列表，不进入工艺优化库与硬模成型加载列表
    pp_before = {t["显示名称"] for t in client.get("/api/pp/tubes?origin=pp").get_json()["tubes"]}
    rfm_before = {t["display_name"] for t in client.get("/api/rfm/db-tubes").get_json()["tubes"]}
    batch_before = {t["显示名称"] for t in client.get("/api/pp/tubes?origin=batch").get_json()["tubes"]}
    assert name not in pp_before
    assert name not in rfm_before
    assert name in batch_before

    # 加载后完成 QA 确认并保存为新记录 -> 新记录以 origin='pp' 进入工艺优化库与硬模成型列表
    load_res = client.post("/api/pp/tubes/load", json={"tube_id": tid})
    assert load_res.status_code == 200
    sid = load_res.get_json()["session_id"]

    assert client.post("/api/pp/qa/select-profile", json={"session_id": sid, "choice": "auto"}).status_code == 200
    assert client.post("/api/pp/qa/finalize-straight", json={"session_id": sid}).status_code == 200

    confirmed_name = "partIso [A算法-已确认]"
    save_res = client.post(
        "/api/pp/tubes/save",
        json={"session_id": sid, "display_name": confirmed_name, "profile_choice": "auto"},
    )
    assert save_res.status_code == 200, save_res.get_json()

    pp_after = {t["显示名称"] for t in client.get("/api/pp/tubes?origin=pp").get_json()["tubes"]}
    rfm_after = {t["display_name"] for t in client.get("/api/rfm/db-tubes").get_json()["tubes"]}
    assert confirmed_name in pp_after
    assert confirmed_name in rfm_after
    assert name not in pp_after
    assert name not in rfm_after


def test_legacy_unconfirmed_origin_migrated_to_batch(tmp_path):
    from core.pp.thickness_db import (
        _reset_init_state,
        init_database,
        list_database_tubes,
        save_full_analysis,
    )

    tube_db = str(tmp_path / "legacy_tubes.db")
    # 模拟旧库里已有一条未确认批量原测记录（错误标了 origin='pp'）和一条已确认记录
    raw_tid, err1 = save_full_analysis(
        file_name="legacy_raw.stp",
        display_name="legacy_raw [A算法]",
        source_file_path="",
        source_file_type="stp",
        file_hash="",
        payload={"algorithm": "A", "centerline_length": 100.0, "sections_full": []},
        db_path=tube_db,
        origin="pp",
    )
    ok_results = _pass_results()
    ok_results["saved_process_data"] = {"version": 1, "centerline_length": 100.0}
    ok_tid, err2 = save_full_analysis(
        file_name="legacy_ok.stp",
        display_name="legacy_ok [A算法]",
        source_file_path="",
        source_file_type="stp",
        file_hash="",
        payload=ok_results,
        db_path=tube_db,
        origin="pp",
    )
    assert err1 is None and err2 is None and raw_tid > 0 and ok_tid > 0

    # 重置初始化缓存后重新打开库，触发 check_and_upgrade_database -> 自动迁移
    _reset_init_state()
    init_database(tube_db).close()

    pp_names = set(list_database_tubes(tube_db, origin="pp")["显示名称"].tolist())
    batch_names = set(list_database_tubes(tube_db, origin="batch")["显示名称"].tolist())
    assert "legacy_raw [A算法]" not in pp_names
    assert "legacy_raw [A算法]" in batch_names
    assert "legacy_ok [A算法]" in pp_names
    assert "legacy_ok [A算法]" not in batch_names


