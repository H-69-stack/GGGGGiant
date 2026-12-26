# -*- coding: utf-8 -*-
"""DXF -> DWG 双套图纸导出与 ODA 转换器单元测试 / 端到端测试。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pandas as pd
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config
from core.common import dwg_converter
from core.normal.shrink_tube import ShrinkTubeCalculator
from core.taper.taper import TaperCalculator
from core.tp.shrink_tube import TPShrinkTubeCalculator

STANDARD_DXF_DIR = BACKEND_DIR / "static" / "standard_dxf"
REAL_ODA_EXE = Path(r"D:\ODA\ODAFileConverter.exe")


def _assert_valid_ac1027_bytes(raw: bytes, label: str) -> None:
    assert len(raw) > 64, f"{label} DWG 文件过小: {len(raw)}"
    assert raw[:6] == b"AC1027", f"{label} 魔数不是 AC1027 (ACAD2013): {raw[:6]!r}"


def test_detect_priority_env_over_bundled_and_default(tmp_path, monkeypatch):
    env_exe = tmp_path / "env_oda" / "ODAFileConverter.exe"
    env_exe.parent.mkdir(parents=True)
    env_exe.write_bytes(b"MZ")

    install_root = tmp_path / "install"
    bundled_exe = install_root / "tools" / "oda" / "ODAFileConverter.exe"
    bundled_exe.parent.mkdir(parents=True)
    bundled_exe.write_bytes(b"MZ")

    monkeypatch.setattr(config, "INSTALL_ROOT", str(install_root))
    monkeypatch.setattr(dwg_converter, "find_autocad_console", lambda: None)

    monkeypatch.setenv("GTAPP_ODA_CONVERTER", str(env_exe))
    info = dwg_converter.detect_dwg_converter()
    assert info["engine"] == "oda"
    assert Path(info["path"]) == env_exe.resolve()
    assert info["version"] == "ACAD2013"

    # 移除环境变量后，应优先命中 INSTALL_ROOT/tools/oda
    monkeypatch.delenv("GTAPP_ODA_CONVERTER", raising=False)
    monkeypatch.delenv("ODA_FILE_CONVERTER", raising=False)
    info2 = dwg_converter.detect_dwg_converter()
    assert info2["engine"] == "oda"
    assert Path(info2["path"]) == bundled_exe.resolve()


def test_detect_falls_back_to_autocad(tmp_path, monkeypatch):
    fake_acad = tmp_path / "accoreconsole.exe"
    fake_acad.write_bytes(b"MZ")
    monkeypatch.setattr(dwg_converter, "find_oda_converter", lambda: None)
    monkeypatch.setattr(dwg_converter, "find_autocad_console", lambda: str(fake_acad))
    monkeypatch.setenv("GTAPP_DWG_VERSION", "ACAD2018")

    info = dwg_converter.detect_dwg_converter()
    assert info == {
        "engine": "autocad",
        "path": str(fake_acad),
        "version": "ACAD2018",
    }


def test_get_target_dwg_version_invalid_falls_back(monkeypatch):
    monkeypatch.setenv("GTAPP_DWG_VERSION", "INVALID_VER")
    assert dwg_converter.get_target_dwg_version() == "ACAD2013"


def test_attach_dwg_export_headers_encodes_chinese_warning():
    class _DummyResp:
        def __init__(self):
            self.headers = {}

    resp = _DummyResp()
    report = {
        "status": "skipped",
        "engine": None,
        "version": "ACAD2013",
        "dwg_count": 0,
        "dxf_count": 4,
        "warning": "未检测到 ODA File Converter 或 AutoCAD，本次仅导出 DXF 图纸",
    }
    dwg_converter.attach_dwg_export_headers(resp, report)
    assert resp.headers["X-DWG-Status"] == "skipped"
    assert resp.headers["X-DWG-Engine"] == "none"
    assert resp.headers["X-DWG-Version"] == "ACAD2013"
    assert resp.headers["X-DWG-Count"] == "0"
    assert resp.headers["X-DWG-Total"] == "4"
    # 确保全部响应头都是纯 ASCII（符合 WSGI latin-1 规范）
    for k, v in resp.headers.items():
        v.encode("ascii")
    assert unquote(resp.headers["X-DWG-Warning"]) == report["warning"]


def test_soft_fallback_when_no_converter_or_timeout(tmp_path, monkeypatch):
    sample_dxf = STANDARD_DXF_DIR / "normal" / "DC0124" / "AD01.dxf"
    shutil.copy2(sample_dxf, tmp_path / "测试图号_AD01.dxf")

    monkeypatch.setattr(
        dwg_converter,
        "detect_dwg_converter",
        lambda: {"engine": None, "path": None, "version": "ACAD2013"},
    )
    rep_none = dwg_converter.convert_dxf_dir_to_dwg(str(tmp_path))
    assert rep_none["ok"] is False
    assert rep_none["status"] == "skipped"
    assert rep_none["dxf_count"] == 1
    assert rep_none["dwg_count"] == 0
    assert rep_none["warning"]

    monkeypatch.setattr(
        dwg_converter,
        "detect_dwg_converter",
        lambda: {"engine": "oda", "path": "fake_oda.exe", "version": "ACAD2013"},
    )

    def _boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="fake_oda.exe", timeout=5)

    monkeypatch.setattr(dwg_converter, "_convert_with_oda", _boom)
    rep_timeout = dwg_converter.convert_dxf_dir_to_dwg(str(tmp_path), timeout=5)
    assert rep_timeout["ok"] is False
    assert rep_timeout["status"] == "failed"
    assert rep_timeout["dwg_count"] == 0
    assert "超时" in rep_timeout["warning"]


@pytest.mark.skipif(not REAL_ODA_EXE.is_file(), reason="D:\\ODA\\ODAFileConverter.exe 未安装")
def test_real_oda_converts_three_module_templates_with_chinese_names(tmp_path, monkeypatch):
    monkeypatch.setenv("GTAPP_ODA_CONVERTER", str(REAL_ODA_EXE))
    sources = {
        "普通抽_DC0124_AD01.dxf": STANDARD_DXF_DIR / "normal" / "DC0124" / "AD01.dxf",
        "TP抽_DC0128_AD01.dxf": STANDARD_DXF_DIR / "tp" / "DC0128" / "AD01.dxf",
        "Taper_EC0120_B000.dxf": STANDARD_DXF_DIR / "taper" / "EC0120" / "B000.dxf",
    }
    for name, src in sources.items():
        shutil.copy2(src, tmp_path / name)

    rep = dwg_converter.convert_dxf_dir_to_dwg(str(tmp_path))
    assert rep["ok"] is True, rep
    assert rep["status"] == "ok"
    assert rep["engine"] == "oda"
    assert rep["version"] == "ACAD2013"
    assert rep["dxf_count"] == 3
    assert rep["dwg_count"] == 3
    assert rep["missing"] == []
    assert rep["warning"] is None

    for name in sources:
        dwg_path = tmp_path / (Path(name).stem + ".dwg")
        assert dwg_path.is_file(), f"缺少 DWG: {dwg_path}"
        _assert_valid_ac1027_bytes(dwg_path.read_bytes(), dwg_path.name)


@pytest.mark.skipif(not REAL_ODA_EXE.is_file(), reason="D:\\ODA\\ODAFileConverter.exe 未安装")
def test_normal_tp_taper_export_zip_contain_flat_dxf_and_dwg(tmp_path, monkeypatch):
    monkeypatch.setenv("GTAPP_ODA_CONVERTER", str(REAL_ODA_EXE))
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True)

    import core.normal.shrink_tube as normal_mod
    import core.tp.shrink_tube as tp_mod
    import core.taper.taper as taper_mod

    monkeypatch.setattr(normal_mod, "EXPORTS_DIR", str(exports_dir))
    monkeypatch.setattr(tp_mod, "EXPORTS_DIR", str(exports_dir))
    monkeypatch.setattr(taper_mod, "EXPORTS_DIR", str(exports_dir))

    # 1. Normal
    normal_df = pd.DataFrame([
        {"参数": "T1", "值": 1.6},
        {"参数": "T2", "值": 1.2},
        {"参数": "T3", "值": 0.0},
        {"参数": "T4", "值": 0.0},
        {"参数": "L1", "值": 120},
        {"参数": "L2", "值": 100},
        {"参数": "L3", "值": 0},
        {"参数": "L4", "值": 0},
        {"参数": "M1", "值": 40},
        {"参数": "M2", "值": 0},
        {"参数": "L", "值": 450},
        {"参数": "D", "值": 31.8},
        {"参数": "车种规格", "值": "TEST_NORM"},
    ])
    nc = ShrinkTubeCalculator()
    nc.load_tube_from_params(normal_df)
    nc.calculate("tester", False, ["裁剪夹模", "缩管模", "抽管芯轴", "抽管退料模"], "DC0124")
    normal_zip = nc.export_zip()
    assert nc.last_dwg_report["status"] == "ok", nc.last_dwg_report
    assert nc.last_dwg_report["dxf_count"] > 0
    assert nc.last_dwg_report["dwg_count"] == nc.last_dwg_report["dxf_count"]
    with zipfile.ZipFile(normal_zip, "r") as zf:
        names = zf.namelist()
        assert all("/" not in n and "\\" not in n for n in names), names
        dxf_stems = {Path(n).stem for n in names if n.lower().endswith(".dxf")}
        dwg_stems = {Path(n).stem for n in names if n.lower().endswith(".dwg")}
        assert dxf_stems and dxf_stems == dwg_stems, names
        assert "模具参数汇总.xlsx" in names
        for stem in dwg_stems:
            _assert_valid_ac1027_bytes(zf.read(f"{stem}.dwg"), f"normal/{stem}.dwg")

    # 2. TP
    tp_df = pd.DataFrame([
        {"参数": "T_D", "值": 34.9},
        {"参数": "T1", "值": 1.6},
        {"参数": "T2", "值": 1.2},
        {"参数": "T3", "值": 0.0},
        {"参数": "L1", "值": 120},
        {"参数": "L2", "值": 100},
        {"参数": "L3", "值": 0},
        {"参数": "M1", "值": 40},
        {"参数": "M2", "值": 0},
        {"参数": "L", "值": 450},
        {"参数": "D", "值": 28.6},
        {"参数": "T_LR", "值": 120},
        {"参数": "T_L", "值": 150},
        {"参数": "L4", "值": 80},
        {"参数": "车种规格", "值": "TEST_TP"},
    ])
    tc = TPShrinkTubeCalculator()
    tc.load_tube_from_params(tp_df)
    tc.calculate("tester", True, ["裁剪夹模1", "裁剪夹模2", "抽管退料模", "抽管芯轴", "抽套模"], False, 0)
    tp_zip = tc.export_zip(profile_data=[{"X": 0.0, "Y": 14.3}, {"X": 100.0, "Y": 17.45}])
    assert tc.last_dwg_report["status"] == "ok", tc.last_dwg_report
    assert tc.last_dwg_report["dxf_count"] > 0
    assert tc.last_dwg_report["dwg_count"] == tc.last_dwg_report["dxf_count"]
    with zipfile.ZipFile(tp_zip, "r") as zf:
        names = zf.namelist()
        assert all("/" not in n and "\\" not in n for n in names), names
        dxf_stems = {Path(n).stem for n in names if n.lower().endswith(".dxf")}
        dwg_stems = {Path(n).stem for n in names if n.lower().endswith(".dwg")}
        assert dxf_stems and dxf_stems == dwg_stems, names
        assert "模具参数汇总.xlsx" in names
        assert "line_points.csv" in names
        for stem in dwg_stems:
            _assert_valid_ac1027_bytes(zf.read(f"{stem}.dwg"), f"tp/{stem}.dwg")

    # 3. Taper
    taper_df = pd.DataFrame([
        {"参数": "D", "值": 31.8},
        {"参数": "TL", "值": 220},
        {"参数": "m_D", "值": 16.0},
        {"参数": "BL", "值": 80},
        {"参数": "B_D", "值": 31.8},
        {"参数": "车种规格", "值": "TEST_TAPER"},
    ])
    tac = TaperCalculator()
    tac.load_tube_from_params(taper_df)
    tac.calculate("tester", "EC0120", ["Taper模两瓣", "定位杆", "夹模", "后定位模", "内定位模", "拉杆模"], None)
    taper_zip = tac.export_zip()
    assert tac.last_dwg_report["status"] == "ok", tac.last_dwg_report
    assert tac.last_dwg_report["dxf_count"] > 0
    assert tac.last_dwg_report["dwg_count"] == tac.last_dwg_report["dxf_count"]
    with zipfile.ZipFile(taper_zip, "r") as zf:
        names = zf.namelist()
        assert all("/" not in n and "\\" not in n for n in names), names
        dxf_stems = {Path(n).stem for n in names if n.lower().endswith(".dxf")}
        dwg_stems = {Path(n).stem for n in names if n.lower().endswith(".dwg")}
        assert dxf_stems and dxf_stems == dwg_stems, names
        assert "模具参数汇总.xlsx" in names
        for stem in dwg_stems:
            _assert_valid_ac1027_bytes(zf.read(f"{stem}.dwg"), f"taper/{stem}.dwg")


def test_normal_export_zip_soft_fallback_without_converter(tmp_path, monkeypatch):
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True)

    import core.normal.shrink_tube as normal_mod

    monkeypatch.setattr(normal_mod, "EXPORTS_DIR", str(exports_dir))
    monkeypatch.setattr(
        dwg_converter,
        "detect_dwg_converter",
        lambda: {"engine": None, "path": None, "version": "ACAD2013"},
    )

    normal_df = pd.DataFrame([
        {"参数": "T1", "值": 1.6},
        {"参数": "T2", "值": 1.2},
        {"参数": "T3", "值": 0.0},
        {"参数": "T4", "值": 0.0},
        {"参数": "L1", "值": 120},
        {"参数": "L2", "值": 100},
        {"参数": "L3", "值": 0},
        {"参数": "L4", "值": 0},
        {"参数": "M1", "值": 40},
        {"参数": "M2", "值": 0},
        {"参数": "L", "值": 450},
        {"参数": "D", "值": 31.8},
        {"参数": "车种规格", "值": "TEST_FALLBACK"},
    ])
    nc = ShrinkTubeCalculator()
    nc.load_tube_from_params(normal_df)
    nc.calculate("tester", False, ["缩管模"], "DC0124")
    zip_path = nc.export_zip()
    assert nc.last_dwg_report["status"] == "skipped"
    assert nc.last_dwg_report["dwg_count"] == 0
    assert nc.last_dwg_report["warning"]
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        assert any(n.lower().endswith(".dxf") for n in names), names
        assert not any(n.lower().endswith(".dwg") for n in names), names
        assert "模具参数汇总.xlsx" in names
