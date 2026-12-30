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
