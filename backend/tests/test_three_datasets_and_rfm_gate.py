# -*- coding: utf-8 -*-
"""三套数据分区留存、研磨余量仅加壁厚、关键截面同步留档与 RFM 严格门禁回归测试。"""
import copy
import math
import os
import sys

import numpy as np
import pytest
from flask import Flask

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _make_sections_and_rows(length=100.0, count=21, p_start=150.0, p_end=120.0, wall=1.5):
    ss = np.linspace(0.0, length, count)
    ps = np.linspace(p_start, p_end, count)
    theta = np.linspace(0.0, 2.0 * np.pi, 32, endpoint=False)
    sections = []
    rows = []
    for i, (sv, pv) in enumerate(zip(ss, ps)):
        r = float(pv) / (2.0 * math.pi)
        outer = [[r * math.cos(t), r * math.sin(t)] for t in theta]
        sections.append({
            "index": i,
            "position": [float(sv), 0.0, 0.0],
            "normal": [1.0, 0.0, 0.0],
            "basis_u": [0.0, 1.0, 0.0],
            "basis_v": [0.0, 0.0, 1.0],
            "outer_2d": outer,
            "cumulative_length": float(sv),
            "perimeter": float(pv),
            "wall_thickness": float(wall),
            "x_length": round(2.0 * r, 3),
            "y_length": round(2.0 * r, 3),
        })
        rows.append({
            "中心线长度(mm)": float(sv),
            "外径周长(mm)": float(pv),
            "壁厚(mm)": float(wall),
            "x_length": round(2.0 * r, 3),
            "y_length": round(2.0 * r, 3),
        })
    return sections, rows


def _make_app():
    import api.pp as pp_api
    import api.pp_qa as pp_qa_api
    import api.rfm as rfm_api

    app = Flask(__name__)
    app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
    app.register_blueprint(pp_qa_api.pp_qa_bp, url_prefix="/api/pp")
    app.register_blueprint(rfm_api.rfm_bp)
    return app, pp_api, rfm_api


def test_auto_profile_three_datasets_grind_wall_only_and_design_key_sections(tmp_path, monkeypatch):
    import core.pp.design_db as design_db
    from core.pp.profile_qa.pipeline import (
        choose_profile,
        confirm_wall_and_validate_length,
        finalize_straight,
        initialize_qa_from_records,
    )
    from core.pp.thickness_db import get_full_analysis

    app, pp_api, rfm_api = _make_app()
    tube_db = str(tmp_path / "tube_analysis.db")
    des_db = str(tmp_path / "pp_design.db")
    monkeypatch.setattr(pp_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(rfm_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(rfm_api, "PP_DESIGN_DB", des_db)
    rfm_sess_dir = tmp_path / "rfm_sess"
    rfm_sess_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rfm_api, "_SESS_DIR", str(rfm_sess_dir))
    monkeypatch.setattr(rfm_api, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pp_api, "save_pp_design", lambda **kw: design_db.save_design(db_path=des_db, **kw))
    monkeypatch.setattr(pp_api, "get_pp_design", lambda did: design_db.get_design(did, db_path=des_db))

    sections, rows = _make_sections_and_rows(length=100.0, count=21, p_start=150.0, p_end=120.0, wall=1.2)
    qa = initialize_qa_from_records(rows, centerline_length=100.0, profile_source="stp_raw")
    qa = confirm_wall_and_validate_length(qa, {"T1": 1.8, "TL1": 50.0, "T2": 1.4, "TL2": 50.0})
    qa = finalize_straight(qa)
    qa = choose_profile(qa, "auto", centerline_length=100.0)
    qa["key_section_records"] = [{"id": 1, "target_length": 44.0, "target_width": 44.0, "s_mm": 30.0, "position_delta": 0.2}]

    results = {
        "algorithm": "A",
        "sections_full": copy.deepcopy(sections),
        "wall_thickness_data": copy.deepcopy(rows),
        "centerline_perimeter_data": copy.deepcopy(rows),
        "centerline_length": 100.0,
        "actual_z_length": 100.0,
        "qa": qa,
    }
    results["raw_measurement"] = pp_api._make_raw_measurement_snapshot(results)

    sid = "sess_auto_3ds"
    monkeypatch.setitem(pp_api._pp_sessions, sid, {"results": results, "original_filename": "demo.stp"})
    client = app.test_client()

    # 故意传入被旧前端污染的 manual_segments.perimeter_curve（+20% 周长），后端必须拒绝用它覆写 qa.final_profile
    stale_ms = {
        "count": 2,
        "thicknesses": [1.8, 1.4],
        "drawing_lengths": {"TL1": 50.0, "TL2": 50.0},
        "final_curve": [{"s": r["中心线长度(mm)"], "wall_thickness": 9.9} for r in rows],
        "perimeter_curve": [{"s": r["中心线长度(mm)"], "perimeter": r["外径周长(mm)"] * 1.2} for r in rows],
    }
    save_res = client.post("/api/pp/tubes/save", json={
        "session_id": sid,
        "display_name": "DEMO-AUTO",
        "profile_choice": "auto",
        "manual_segments": stale_ms,
        "grind_allowance_mm": 0.2,
    })
    assert save_res.status_code == 200, save_res.json
    tube_id = save_res.json["tube_id"]

    stored = get_full_analysis(tube_id, tube_db)["results"]
    # 第一套：原始测量存根保持未修改原值
    assert stored["raw_measurement"]["wall_thickness_data"][0]["壁厚(mm)"] == pytest.approx(1.2)
    assert stored["raw_measurement"]["wall_thickness_data"][0]["外径周长(mm)"] == pytest.approx(150.0)
    # 第二套：周长来自 qa.final_profile（未被污染），壁厚按 T1/T2 插值并叠加 +0.2 研磨余量，周长不变
    saved_proc = stored["saved_process_data"]
    assert saved_proc["profile_choice"] == "auto"
    assert saved_proc["grind_allowance_mm"] == pytest.approx(0.2)
    assert saved_proc["centerline_perimeter_data"][0]["外径周长(mm)"] == pytest.approx(150.0)
    assert saved_proc["centerline_perimeter_data"][0]["壁厚(mm)"] == pytest.approx(2.0)  # 1.8 + 0.2
    assert saved_proc["centerline_perimeter_data"][-1]["壁厚(mm)"] == pytest.approx(1.6)  # 1.4 + 0.2
    assert saved_proc["segments"]["T1"] == pytest.approx(2.0)
    assert saved_proc["segments"]["T2"] == pytest.approx(1.6)
    assert stored["grind_allowance_mm"] == pytest.approx(0.2)
    assert stored["qa"]["key_section_records"][0]["id"] == 1
    assert saved_proc["key_section_records"][0]["id"] == 1

    # 保存工艺设计时，关键截面校验记录同步写入 pp_design.db
    monkeypatch.setitem(pp_api._pp_sessions, sid, {"results": stored, "tube_id": tube_id, "original_filename": "demo.stp"})
    des_res = client.post("/api/pp/design/save", json={
        "session_id": sid,
        "display_name": "DESIGN-1",
        "vehicle_spec": "V1",
        "tube_number": "T-1",
        "pp_method": "Taper+TP抽+扩口",
        "solution": {"LL": 100.0, "L1": 30.0, "T3": 1.6},
    })
    assert des_res.status_code == 200, des_res.json
    design_id = des_res.json["design_id"]
    des_row = design_db.get_design(design_id, db_path=des_db)
    assert des_row["params"]["关键截面校验记录"][0]["target_length"] == pytest.approx(44.0)
    assert des_row["params"]["研磨余量(mm)"] == pytest.approx(0.2)

    # RFM 扩口 / 压扁 / 压弯 均读取第二套保存数据（周长 150 未被加余量，壁厚 2.0/1.6 已加余量）
    for op in ("belling", "flattening", "bending"):
        init_res = client.post("/api/rfm/init-from-design", json={"design_id": design_id, "operation": op})
        assert init_res.status_code == 200, init_res.json
        assert init_res.json["qa_applied"] is True
        assert init_res.json["qa_source_info"]["from_saved_process_data"] is True
        rfm_sess = rfm_api._load_sess(init_res.json["session_id"])
        assert rfm_sess["perimeter_data"][0]["外径周长(mm)"] == pytest.approx(150.0)
        assert rfm_sess["perimeter_data"][0]["壁厚(mm)"] == pytest.approx(2.0)
        assert rfm_sess["perimeter_data"][-1]["壁厚(mm)"] == pytest.approx(1.6)


def test_manual_profile_third_dataset_with_grind_allowance_flows_to_rfm(tmp_path, monkeypatch):
    from core.pp.profile_qa.pipeline import (
        choose_profile,
        confirm_wall_and_validate_length,
        finalize_straight,
        initialize_qa_from_records,
    )
    from core.pp.thickness_db import get_full_analysis

    app, pp_api, rfm_api = _make_app()
    tube_db = str(tmp_path / "tube_manual.db")
    monkeypatch.setattr(pp_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(rfm_api, "PP_TUBE_DB", tube_db)
    rfm_sess_dir = tmp_path / "rfm_sess"
    rfm_sess_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rfm_api, "_SESS_DIR", str(rfm_sess_dir))
    monkeypatch.setattr(rfm_api, "DATA_DIR", str(tmp_path))

    sections, rows = _make_sections_and_rows(length=100.0, count=21, p_start=150.0, p_end=120.0, wall=1.2)
    qa = initialize_qa_from_records(rows, centerline_length=100.0, profile_source="stp_raw")
    qa = confirm_wall_and_validate_length(qa, {"T1": 2.0, "TL1": 100.0})
    manual_prof = {
        "s_mm": [0.0, 40.0, 80.0, 120.0],
        "outer_circumference_mm": [160.0, 150.0, 140.0, 130.0],
        "outer_diameter_mm": [160.0 / math.pi, 150.0 / math.pi, 140.0 / math.pi, 130.0 / math.pi],
        "source": "manual_xlsx",
    }
    qa["manual_profile"] = manual_prof
    qa["manual_override"] = {"filename": "manual.xlsx", "ok": True, "point_count": 4}
    qa = finalize_straight(qa)
    qa = choose_profile(qa, "manual", centerline_length=100.0)

    results = {
        "algorithm": "A",
        "sections_full": sections,
        "wall_thickness_data": copy.deepcopy(rows),
        "centerline_perimeter_data": copy.deepcopy(rows),
        "centerline_length": 100.0,
        "actual_z_length": 100.0,
        "qa": qa,
    }
    sid = "sess_manual_3ds"
    monkeypatch.setitem(pp_api._pp_sessions, sid, {"results": results, "original_filename": "manual_demo.stp"})
    client = app.test_client()

    save_res = client.post("/api/pp/tubes/save", json={
        "session_id": sid,
        "display_name": "DEMO-MANUAL",
        "profile_choice": "manual",
        "grind_allowance_mm": 0.25,
    })
    assert save_res.status_code == 200, save_res.json
    stored = get_full_analysis(save_res.json["tube_id"], tube_db)["results"]

    # 第三套独立保留原始人工 XLSX（未加余量）
    assert stored["manual_upload_data"]["profile"]["outer_circumference_mm"] == [160.0, 150.0, 140.0, 130.0]
    # 第二套：坐标/周长/总长来自人工形线，壁厚 = T1(2.0) + 研磨余量(0.25) = 2.25，周长不变
    sp = stored["saved_process_data"]
    assert sp["profile_choice"] == "manual"
    assert sp["centerline_length"] == pytest.approx(120.0)
    assert [r["外径周长(mm)"] for r in sp["centerline_perimeter_data"]] == pytest.approx([160.0, 150.0, 140.0, 130.0])
    assert [r["壁厚(mm)"] for r in sp["centerline_perimeter_data"]] == pytest.approx([2.25, 2.25, 2.25, 2.25])

    # RFM 直接加载管件，压扁/扩口均吃到第三套人工形线 + 研磨后壁厚
    rfm_res = client.post("/api/rfm/db-tubes/load", json={"tube_id": save_res.json["tube_id"], "operation": "belling"})
    assert rfm_res.status_code == 200, rfm_res.json
    assert rfm_res.json["centerline_length"] == pytest.approx(120.0)
    rfm_sess = rfm_api._load_sess(rfm_res.json["session_id"])
    assert rfm_sess["perimeter_data"][0]["外径周长(mm)"] == pytest.approx(160.0)
    assert rfm_sess["perimeter_data"][0]["壁厚(mm)"] == pytest.approx(2.25)


def test_rfm_gate_blocks_unsaved_tube_but_allows_shaping_step(tmp_path, monkeypatch):
    from core.pp.thickness_db import save_full_analysis

    app, pp_api, rfm_api = _make_app()
    tube_db = str(tmp_path / "tube_gate.db")
    monkeypatch.setattr(pp_api, "PP_TUBE_DB", tube_db)
    monkeypatch.setattr(rfm_api, "PP_TUBE_DB", tube_db)
    rfm_sess_dir = tmp_path / "rfm_sess"
    rfm_sess_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rfm_api, "_SESS_DIR", str(rfm_sess_dir))
    monkeypatch.setattr(rfm_api, "DATA_DIR", str(tmp_path))

    stp_file = tmp_path / "raw.stp"
    stp_file.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")
    sections, rows = _make_sections_and_rows()
    tube_id, err = save_full_analysis(
        file_name="raw.stp",
        display_name="RAW-ONLY",
        source_file_path=str(stp_file),
        source_file_type="stp",
        file_hash="",
        payload={"sections_full": sections, "wall_thickness_data": rows, "centerline_perimeter_data": rows, "centerline_length": 100.0},
        db_path=tube_db,
    )
    assert err is None and tube_id > 0

    client = app.test_client()
    for op in ("belling", "flattening", "bending"):
        res = client.post("/api/rfm/db-tubes/load", json={"tube_id": tube_id, "operation": op})
        assert res.status_code == 400
        assert "尚未在模型测量页完成确认并保存第二套工程数据" in res.json["message"]

    # 成型（shaping）跳过测量与修改，只读原始 STP 文件，仍可正常初始化
    shaping_res = client.post("/api/rfm/db-tubes/load", json={"tube_id": tube_id, "operation": "shaping"})
    assert shaping_res.status_code == 200, shaping_res.json
    assert shaping_res.json["source_step_available"] is True
