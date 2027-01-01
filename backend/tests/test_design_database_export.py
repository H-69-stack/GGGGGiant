# -*- coding: utf-8 -*-
"""工艺设计数据库（pp_design.db）列表摘要、单条双 Sheet Excel 导出、批量 Excel/CSV 导出与删除测试。"""
import csv
import io
import os
import sys

from flask import Flask
from openpyxl import load_workbook

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _make_design_app(tmp_path, monkeypatch):
    import api.pp as pp_api
    import core.pp.design_db as design_db

    des_db = str(tmp_path / "pp_design.db")
    design_db._reset_init_state()
    design_db.init_database(des_db).close()

    monkeypatch.setattr(pp_api, "list_pp_designs", lambda: design_db.list_designs(db_path=des_db))
    monkeypatch.setattr(pp_api, "get_pp_design", lambda did: design_db.get_design(did, db_path=des_db))
    monkeypatch.setattr(pp_api, "delete_pp_designs", lambda ids: design_db.delete_designs(ids, db_path=des_db))
    monkeypatch.setattr(pp_api, "save_pp_design", lambda **kw: design_db.save_design(db_path=des_db, **kw))

    app = Flask(__name__)
    app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
    return app, design_db, des_db


def _seed_designs(design_db, des_db):
    cp1 = [
        {"中心线长度(mm)": 0.0, "外径周长(mm)": 180.0, "壁厚(mm)": 1.4},
        {"中心线长度(mm)": 50.0, "外径周长(mm)": 160.0, "壁厚(mm)": 0.9},
        {"中心线长度(mm)": 100.0, "外径周长(mm)": 144.0, "壁厚(mm)": 1.4},
    ]
    id1, err1 = design_db.save_design(
        display_name="DESIGN-ONE",
        vehicle_spec="V2027",
        tube_number="T001",
        pp_method="仅TP抽",
        source_tube_id=10,
        source_file_name="part1.stp",
        source_file_path="",
        solution={"D0": 57.3, "T0": 1.5, "L0": 537.0, "LL": 629.0, "T1": 1.4, "T2": 0.9},
        fitness=1.2345,
        area_change_rate=[10.5, 12.1],
        extension_ratio=[1.12],
        centerline_perimeter_data=cp1,
        extra_params={"研磨余量(mm)": 0.2, "形线来源": "auto", "Taper段壁厚过渡": False},
        db_path=des_db,
    )
    id2, err2 = design_db.save_design(
        display_name="DESIGN-TWO",
        vehicle_spec="V2028",
        tube_number="T002",
        pp_method="普通抽+Taper+扩口",
        source_tube_id=11,
        source_file_name="part2.stp",
        source_file_path="",
        solution={"D0": 48.0, "T0": 1.8, "L0": 420.0, "LL": 500.0},
        fitness=2.6789,
        area_change_rate=None,
        extension_ratio=None,
        centerline_perimeter_data=[],
        extra_params={"研磨余量(mm)": 0.0, "形线来源": "manual", "Taper段壁厚过渡": True},
        db_path=des_db,
    )
    assert err1 is None and err2 is None and id1 > 0 and id2 > 0
    return id1, id2


def test_design_list_summary_and_export_detail_summary_csv(tmp_path, monkeypatch):
    app, design_db, des_db = _make_design_app(tmp_path, monkeypatch)
    id1, id2 = _seed_designs(design_db, des_db)
    client = app.test_client()

    # 1) 列表接口返回核心标量摘要 params_summary，且不含曲线大数组
    list_res = client.get("/api/pp/design/list")
    assert list_res.status_code == 200
    designs = list_res.get_json()["designs"]
    assert len(designs) == 2
    by_id = {d["id"]: d for d in designs}
    assert by_id[id1]["params_summary"] == {
        "D0": 57.3,
        "T0": 1.5,
        "L0": 537.0,
        "LL": 629.0,
        "研磨余量(mm)": 0.2,
    }
    assert "centerline_perimeter_data" not in by_id[id1]
    assert "params_json" not in by_id[id1]

    # 2) 单条双 Sheet Excel 明细导出
    detail_res = client.post(
        "/api/pp/design/export",
        json={"ids": [id1], "format": "xlsx", "mode": "detail"},
    )
    assert detail_res.status_code == 200
    wb_detail = load_workbook(io.BytesIO(detail_res.data))
    assert wb_detail.sheetnames == ["工艺设计参数", "中心线周长壁厚数据"]

    ws_param = wb_detail["工艺设计参数"]
    kv = {ws_param.cell(r, 1).value: ws_param.cell(r, 2).value for r in range(1, ws_param.max_row + 1)}
    assert kv["设计名称"] == "DESIGN-ONE"
    assert kv["车种号"] == "V2027"
    assert kv["D0"] == 57.3
    assert kv["T0"] == 1.5
    assert kv["L0"] == 537.0
    assert kv["LL"] == 629.0

    ws_cp = wb_detail["中心线周长壁厚数据"]
    assert [ws_cp.cell(1, c).value for c in range(1, 4)] == ["中心线长度(mm)", "外径周长(mm)", "壁厚(mm)"]
    assert ws_cp.max_row == 4
    assert ws_cp.cell(2, 1).value == 0.0
    assert ws_cp.cell(3, 2).value == 160.0
    assert ws_cp.cell(4, 3).value == 1.4

    # 3) 批量 / 全部汇总 Excel 导出
    sum_res = client.post(
        "/api/pp/design/export",
        json={"ids": [], "format": "xlsx", "mode": "summary"},
    )
    assert sum_res.status_code == 200
    wb_sum = load_workbook(io.BytesIO(sum_res.data))
    assert wb_sum.sheetnames == ["工艺设计汇总表"]
    ws_sum = wb_sum["工艺设计汇总表"]
    headers = [ws_sum.cell(1, c).value for c in range(1, ws_sum.max_column + 1)]
    assert "设计名称" in headers
    assert "D0(素材外径)" in headers
    assert ws_sum.max_row == 3

    # 4) CSV 汇总导出（带 UTF-8 BOM）
    csv_res = client.post(
        "/api/pp/design/export",
        json={"ids": [id1, id2], "format": "csv", "mode": "summary"},
    )
    assert csv_res.status_code == 200
    assert csv_res.data.startswith(b"\xef\xbb\xbf")
    text = csv_res.data.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 2
    assert {r["设计名称"] for r in rows} == {"DESIGN-ONE", "DESIGN-TWO"}
    assert {r["抽管方式"] for r in rows} == {"仅TP抽", "普通抽+Taper+扩口"}

    # 5) 批量删除后列表与导出均不再包含已删记录
    del_res = client.post("/api/pp/design/delete", json={"ids": [id1]})
    assert del_res.status_code == 200 and del_res.get_json()["deleted"] == 1
    assert [d["id"] for d in client.get("/api/pp/design/list").get_json()["designs"]] == [id2]
    after_res = client.post("/api/pp/design/export", json={"ids": [id1], "format": "xlsx", "mode": "detail"})
    assert after_res.status_code == 404


def test_design_export_validation_errors(tmp_path, monkeypatch):
    app, _design_db, _des_db = _make_design_app(tmp_path, monkeypatch)
    client = app.test_client()

    assert client.post("/api/pp/design/export", json={"format": "pdf"}).status_code == 400
    assert client.post("/api/pp/design/export", json={"ids": [1, 2], "format": "xlsx", "mode": "detail"}).status_code == 400
    assert client.post("/api/pp/design/export", json={"ids": [999], "format": "xlsx", "mode": "detail"}).status_code == 404
    assert client.post("/api/pp/design/export", json={"ids": [], "format": "xlsx", "mode": "summary"}).status_code == 404
