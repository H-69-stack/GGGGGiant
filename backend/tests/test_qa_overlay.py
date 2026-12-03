# -*- coding: utf-8 -*-
"""硬模成型套用工艺页 QA 形线（``core.entity.qa_overlay``）的纯逻辑测试。

不依赖 OCP / FreeCAD / 真实管件：用合成站位和合成的 QA payload 校验
「件号 → QA 记录 → 站位周长缩放 / 长度外推」这条链路，以及各条兜底路径
（没有 QA、QA 形线为空、环境变量关闭、入口函数异常时不能破坏几何导出）。
"""
import copy
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.entity import qa_overlay


# ---------------------------------------------------------------------------
# 合成数据
# ---------------------------------------------------------------------------


def _ring(radius, count=32):
    return [[radius * math.cos(2 * math.pi * i / count), radius * math.sin(2 * math.pi * i / count)]
            for i in range(count)]


def _sections(count=11, outer=50.0, wall=2.0, length=200.0):
    """一段等径直管的合成站位（含 outer_2d / inner_2d / outline_3d）。"""
    sections = []
    step = length / (count - 1)
    for index in range(count):
        s = round(index * step, 6)
        sections.append({
            "position": [0.0, 0.0, s],
            "normal": [0.0, 0.0, 1.0],
            "basis_u": [1.0, 0.0, 0.0],
            "basis_v": [0.0, 1.0, 0.0],
            "perimeter": round(2 * math.pi * outer, 6),
            "inner_perimeter": round(2 * math.pi * (outer - wall), 6),
            "equivalent_diameter": round(2 * outer, 6),
            "wall_thickness": wall,
            "cumulative_length": s,
            "measurement_status": "measured",
            "outer_2d": _ring(outer),
            "inner_2d": _ring(outer - wall),
            "outline_3d": [[outer * math.cos(2 * math.pi * i / 32),
                            outer * math.sin(2 * math.pi * i / 32), s] for i in range(32)],
            "inner_outline_3d": [[(outer - wall) * math.cos(2 * math.pi * i / 32),
                                  (outer - wall) * math.sin(2 * math.pi * i / 32), s] for i in range(32)],
            "index": index,
        })
    return sections


def _profile(s_values, circumference, source="stp_raw"):
    return {
        "s_mm": [round(float(v), 4) for v in s_values],
        "outer_circumference_mm": [round(float(v), 4) for v in circumference],
        "outer_diameter_mm": [round(float(v) / math.pi, 4) for v in circumference],
        "source": source,
    }


def _payload(profile, *, choice=None, length_validation=None):
    bundle = {
        "status": "pass",
        "profile_source": "stp_raw",
        "raw_profile": profile,
        "working_profile": copy.deepcopy(profile),
        "final_profile": copy.deepcopy(profile) if choice else None,
        "profile_choice": choice,
        "length_validation": length_validation or {},
        "wall_thickness": {"value_mm": 2.0},
    }
    return {"qa": bundle, "sections_full": []}


# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------


def test_overlay_scales_perimeter_and_keeps_shape():
    analysis = {"sections_full": _sections(), "center_line_length": 200.0}
    # QA 把整段周长放大 1%：半径 50 → 50.5
    base = 2 * math.pi * 50.0
    payload = _payload(_profile([0, 50, 100, 150, 200], [base * 1.01] * 5))

    out, info = qa_overlay.apply("DEMO-1", analysis, payload=payload, force=True)

    assert info["applied"] is True
    assert info["sections_after"] == 11
    assert info["scaled_stations"] == 11
    assert info["max_perimeter_change"] == pytest.approx(0.01, abs=1e-6)

    first = out["sections_full"][0]
    assert first["perimeter"] == pytest.approx(base * 1.01, rel=1e-6)
    assert first["perimeter_source"] == "qa_overlay"
    # 轮廓保形缩放：半径等比变化，不是重新拟合
    assert first["outer_2d"][0][0] == pytest.approx(50.0 * 1.01, rel=1e-6)
    # 壁厚不被等比放大（内轮廓按周长差保持不变）
    inner_gap = first["perimeter"] - first["inner_perimeter"]
    assert inner_gap == pytest.approx(2 * math.pi * 2.0, rel=1e-6)


def test_overlay_no_change_when_profile_matches_measurement():
    analysis = {"sections_full": _sections(), "center_line_length": 200.0}
    base = 2 * math.pi * 50.0
    payload = _payload(_profile([0, 100, 200], [base] * 3))

    out, info = qa_overlay.apply("DEMO-2", analysis, payload=payload, force=True)

    assert info["applied"] is True
    assert info["scaled_stations"] == 0
    for section in out["sections_full"]:
        assert "perimeter_source" not in section


def test_overlay_extends_length_with_linear_extrapolation():
    analysis = {"sections_full": _sections(length=200.0), "center_line_length": 200.0}
    base = 2 * math.pi * 50.0
    payload = _payload(
        _profile([0, 100, 200], [base] * 3),
        length_validation={
            "status": "extended",
            "correction_side": "end",
            "small_end_correction_mm": 10.0,
            "large_end_correction_mm": 0.0,
        },
    )

    out, info = qa_overlay.apply("DEMO-3", analysis, payload=payload, force=True)

    assert info["applied"] is True
    assert info["sections_after"] > info["sections_before"]
    assert info["center_line_length_after_mm"] == pytest.approx(210.0, abs=1e-3)
    assert out["center_line_length"] == pytest.approx(210.0, abs=1e-3)
    # 外推站沿端部切线平移，周长不变
    last = out["sections_full"][-1]
    assert last["measurement_status"] == "extrapolated"
    assert last["perimeter"] == pytest.approx(base, rel=1e-6)


def test_overlay_trims_length():
    analysis = {"sections_full": _sections(length=200.0), "center_line_length": 200.0}
    base = 2 * math.pi * 50.0
    payload = _payload(
        _profile([0, 100, 200], [base] * 3),
        length_validation={
            "status": "trimmed",
            "correction_side": "start",
            "small_end_correction_mm": -5.0,
            "large_end_correction_mm": 0.0,
        },
    )

    out, info = qa_overlay.apply("DEMO-4", analysis, payload=payload, force=True)
    assert info["applied"] is True
    assert info["center_line_length_after_mm"] == pytest.approx(195.0, abs=1e-3)
    assert out["sections_full"][0]["cumulative_length"] == pytest.approx(0.0, abs=1e-6)


def test_overlay_copies_wall_thickness_from_qa_rows():
    analysis = {"sections_full": _sections(wall=2.0), "center_line_length": 200.0}
    base = 2 * math.pi * 50.0
    profile = _profile([0, 100, 200], [base] * 3)
    payload = _payload(profile)
    # QA payload 里的 wall_thickness_data 给了逐站壁厚 1.5
    payload["wall_thickness_data"] = [
        {"中心线长度(mm)": 0.0, "外径周长(mm)": base, "壁厚(mm)": 1.5},
        {"中心线长度(mm)": 200.0, "外径周长(mm)": base, "壁厚(mm)": 1.5},
    ]

    out, info = qa_overlay.apply("DEMO-5", analysis, payload=payload, force=True)

    assert info["applied"] is True
    assert info["wall_thickness_stations"] > 0
    assert out["sections_full"][0]["wall_thickness"] == pytest.approx(1.5, rel=1e-6)


def test_overlay_returns_original_when_no_qa(monkeypatch):
    analysis = {"sections_full": _sections()}
    monkeypatch.setattr(qa_overlay, "find_qa_payload", lambda *a, **k: (None, {"reason": "没有记录"}))

    out, info = qa_overlay.apply("DEMO-6", analysis, force=True)

    assert info["applied"] is False
    assert info["reason"] == "没有记录"
    assert out is analysis


def test_overlay_returns_original_when_profile_empty():
    analysis = {"sections_full": _sections()}
    payload = {"qa": {"status": "pending", "raw_profile": None, "working_profile": None}}

    out, info = qa_overlay.apply("DEMO-7", analysis, payload=payload, force=True)

    assert info["applied"] is False
    assert out is analysis


def test_overlay_respects_env_flag(monkeypatch):
    analysis = {"sections_full": _sections()}
    monkeypatch.setenv(qa_overlay.ENV_FLAG, "0")
    base = 2 * math.pi * 50.0
    payload = _payload(_profile([0, 200], [base * 1.02] * 2))

    out, info = qa_overlay.apply("DEMO-8", analysis, payload=payload)

    assert info["applied"] is False
    assert out is analysis


def test_overlay_rejects_absurd_station_count(monkeypatch):
    analysis = {"sections_full": _sections()}
    base = 2 * math.pi * 50.0
    payload = _payload(
        _profile([0, 100, 200], [base] * 3),
        length_validation={
            "status": "extended",
            "correction_side": "end",
            "small_end_correction_mm": 1.0e6,
            "large_end_correction_mm": 0.0,
        },
    )
    monkeypatch.setattr(qa_overlay, "_MAX_OVERLAY_STATIONS", 50)

    out, info = qa_overlay.apply("DEMO-9", analysis, payload=payload, force=True)

    assert info["applied"] is False
    assert "站位过多" in info["reason"]
    assert out is analysis


def test_qa_bundle_of_requires_nonempty_profile():
    base = 2 * math.pi * 50.0
    assert qa_overlay.qa_bundle_of({"qa": {"status": "pending"}}) is None
    assert qa_overlay.qa_bundle_of({}) is None
    assert qa_overlay.qa_bundle_of(None) is None
    assert qa_overlay.qa_bundle_of(
        {"qa": {"raw_profile": _profile([0, 200], [base] * 2)}}
    ) is not None


def test_overlay_keeps_perimeter_consistent_with_axes_for_flattening():
    """QA 覆盖后周长必须与轮廓轴长自洽，否则压扁会在椭圆反解处报"不相容"。

    回归点：``_rescale_sections`` 曾把 ``perimeter`` 四舍五入到 6 位小数，
    与未取整的轮廓轴长差 4e-7 mm，恰好是圆形截面的 ``min(ai, bi)`` 与
    ``perimeter/(2π)`` 相等的情形，会触发椭圆反解的短轴相容性检查。
    """
    from core.entity import giant_adapter
    from core.rfm.processors import ellipse_params_from_perimeter

    analysis = {"sections_full": _sections(), "center_line_length": 200.0}
    base = 2 * math.pi * 50.0
    payload = _payload(_profile([0, 100, 200], [base * 1.01] * 3))

    out, info = qa_overlay.apply("DEMO-13", analysis, payload=payload, force=True)
    assert info["applied"] is True

    sections = out["sections_full"]
    rows = giant_adapter.build_rows(sections)
    for row in rows:
        perimeter = row["外径周长(mm)"]
        # 压扁在过渡段 t=0 时 short 取 min(ai, bi)，圆形截面下恰为等效圆半径
        for short_axis in (min(row["x_length"], row["y_length"]), 2 * perimeter / (2 * math.pi)):
            major, minor = ellipse_params_from_perimeter(perimeter, short_axis)
            assert major >= minor > 0


def test_export_models_marks_data_source(monkeypatch):
    """export_models 的兜底：QA 层抛异常时不能把几何导出整件拖垮。"""
    from core.entity import giant_adapter

    def boom(*args, **kwargs):
        raise RuntimeError("模拟 QA 层故障")

    monkeypatch.setattr(qa_overlay, "apply", boom)
    analysis = {"sections_full": _sections(), "center_line_length": 200.0}

    out, info = giant_adapter._qa_overlay("DEMO-10", analysis)

    assert info["applied"] is False
    assert "模拟 QA 层故障" in info["reason"]
    assert out is analysis


def test_find_qa_payload_roundtrip_through_sqlite(tmp_path):
    """件号 → tube_analysis → QA payload 的真实数据库往返（用临时库）。"""
    from core.pp import thickness_db

    db_path = str(tmp_path / "tube_analysis.db")
    base = 2 * math.pi * 50.0
    payload = _payload(_profile([0, 100, 200], [base * 1.01] * 3))
    payload["centerline_length"] = 200.0
    payload["sections_full"] = _sections()
    tube_id, err = thickness_db.save_full_analysis(
        "DEMO-12.stp", "DEMO-12", "D:/fake/DEMO-12.stp", "stp", "hash",
        payload, db_path=db_path, origin="entity",
    )
    assert err is None and tube_id > 0

    # 一条没有 QA 的更晚记录：必须跳过它继续往前找
    bare = {"centerline_length": 200.0, "sections_full": _sections()}
    thickness_db.save_full_analysis(
        "DEMO-12.stp", "DEMO-12", "D:/fake/DEMO-12.stp", "stp", "hash2",
        bare, db_path=db_path, origin="entity",
    )

    found, meta = qa_overlay.find_qa_payload("DEMO-12", db_path=db_path)

    assert found is not None
    assert meta["tube_id"] == tube_id
    assert meta["display_name"] == "DEMO-12"
    assert qa_overlay.qa_bundle_of(found) is not None


def test_find_qa_payload_missing_part(tmp_path):
    db_path = str(tmp_path / "empty.db")
    found, meta = qa_overlay.find_qa_payload("NOT-THERE", db_path=db_path)
    assert found is None
    assert "reason" in meta


def test_export_models_records_qa_source(monkeypatch):
    """成功覆盖时，各模型记录里的 data_source 标成 qa。"""
    from core.entity import giant_adapter

    analysis = {"sections_full": _sections(), "center_line_length": 200.0}

    monkeypatch.setattr(
        giant_adapter, "_qa_overlay",
        lambda part, data, log=None: (data, {"applied": True, "tube_id": 7}),
    )
    monkeypatch.setattr(
        giant_adapter, "_write_step",
        lambda shape, path: {"step": path, "volume_mm3": 1.0, "faces": 4,
                             "edges": 2, "bytes": 10, "solids": 1, "bbox": [0, 0, 0, 1, 1, 1]},
    )
    # 只要 成型 一类，避开 OCP 放样
    proc = type("P", (), {})()
    proc.shape = object()
    proc.generate_model = lambda: None
    monkeypatch.setattr(giant_adapter, "make_processor", lambda *a, **k: proc)

    out = giant_adapter.export_models("DEMO-11", analysis, "ignore", models=["成型_外径形腔"])

    record = out["成型_外径形腔"]
    assert record["status"] == "ok"
    assert record["data_source"] == "qa"
    assert record["qa_tube_id"] == 7


# ---------------------------------------------------------------------------
# data_source 透传到 pipe / selfref 路（它们的输入是 00_models 的 STEP）
# ---------------------------------------------------------------------------


class _Ctx:
    """最小 ctx：路由只读 ``_entity_data_sources``。"""

    def __init__(self, store=None):
        if store is not None:
            self._entity_data_sources = store


class _Spec:
    def __init__(self, part="DEMO-20", key="扩口_扩口腔体"):
        self.part = part
        self.key = key
        self.out_dir = "ignore"
        self.measured_path = "ignore"
        self.reference_step = None
        self.end_treatment = "c1"


def test_pipe_model_data_source_passes_through():
    from core.entity.routes import pipe

    ctx = _Ctx({"DEMO-20": {"扩口_扩口腔体": {"data_source": "qa", "qa_tube_id": 3}}})

    got = pipe._model_data_source(_Spec(), ctx, "扩口_扩口腔体")

    assert got == {"data_source": "qa", "qa_tube_id": 3}


def test_pipe_model_data_source_missing_returns_empty():
    from core.entity.routes import pipe

    # 没有留痕（老 ctx / prepare 未返回）：不写这两个键，报告保持原样
    assert pipe._model_data_source(_Spec(), _Ctx(), "扩口_扩口腔体") == {}
    assert pipe._model_data_source(
        _Spec(), _Ctx({"OTHER": {}}), "扩口_扩口腔体") == {}
    # 有该件但没该模型
    assert pipe._model_data_source(
        _Spec(), _Ctx({"DEMO-20": {"压扁_压扁模型": {"data_source": "qa"}}}),
        "扩口_扩口腔体") == {}


def test_selfref_model_data_source_passes_through():
    from core.entity.routes import selfref

    ctx = _Ctx({"DEMO-21": {"成型_外径形腔": {"data_source": "measured"}}})

    assert selfref._model_data_source(
        _Spec(part="DEMO-21", key="成型_外径形腔"), ctx
    ) == {"data_source": "measured"}


def test_orchestrator_records_data_sources(monkeypatch):
    """``_measure_export_models`` 把每类的 data_source 记在 ctx 上，供 pipe/selfref 透传。"""
    from core.entity import orchestrator, giant_adapter

    ctx = _Ctx()
    ctx.out_root = "ignore"
    ctx.models = ("扩口_扩口腔体", "压扁_压扁模型")
    ctx.force = True
    spec = _Spec()

    monkeypatch.setattr(orchestrator, "_measure", lambda spec, ctx, log: {"sections_full": []})
    monkeypatch.setattr(
        giant_adapter, "export_models",
        lambda *a, **k: {
            "扩口_扩口腔体": {"status": "ok", "step": "/tmp/a.stp", "data_source": "qa",
                              "qa_tube_id": 5},
            "压扁_压扁模型": {"status": "ok", "step": "/tmp/b.stp", "data_source": "measured"},
            "成型_外径形腔": {"status": "skipped", "reason": "缺数据"},
        },
    )

    orchestrator._measure_export_models(spec, ctx, lambda *_: None)

    store = ctx._entity_data_sources
    assert store["DEMO-20"] == {
        "扩口_扩口腔体": {"data_source": "qa", "qa_tube_id": 5},
        "压扁_压扁模型": {"data_source": "measured"},
    }



