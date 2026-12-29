"""Taper 模形线：按轴向等间距取样，line1 为大径，line17 为小径。"""
from __future__ import annotations

import os
import sys

import pandas as pd

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.taper.molds.taper_molds import EC0120_B000, EC0121_B000  # noqa: E402

_EXT = {"图号": "EC0121-B0000001", "件数": "1", "车种规格": "2Z3", "设计者": "tester"}


def _tube():
    return pd.DataFrame([
        {"参数": "D", "值": 55.0},
        {"参数": "TL", "值": 565.0},
        {"参数": "m_D", "值": 46.0},
        {"参数": "BL", "值": 0.0},
        {"参数": "B_D", "值": 55.0},
        {"参数": "车种规格", "值": "2Z3"},
    ])


def _profile():
    # 大径在前、小径在后，与当前 Taper 形线方向一致。
    return [{"X": float(i), "Y": 55.0 - 9.0 * i / 16.0} for i in range(17)]


def _uneven_profile():
    # 小径端点更密，用来确认取样按轴向间距，不按点序号。
    points = [{"X": float(x), "Y": 55.0 - 9.0 * x / 160.0} for x in range(0, 161, 10)]
    points.extend({"X": float(x), "Y": 55.0 - 9.0 * x / 160.0} for x in range(150, 161))
    points.sort(key=lambda item: item["X"])
    return points


def test_taper_lines_start_at_large_diameter_and_end_at_small_diameter():
    mold = EC0121_B000(line_data=_profile())
    mold.set_params(_tube(), _EXT)
    assert mold.parameters["%%CB"] == "46.0"
    assert mold.parameters["%%CD"] == "55.0"
    assert mold.parameters["P"] == "55"
    assert mold.parameters["L"] == "565"
    assert mold.parameters["line1"] == "55.0"
    assert mold.parameters["line17"] == "46.0"
    assert "line15" in mold.parameters
    assert "line16" in mold.parameters
    values = [float(mold.parameters[f"line{i}"]) for i in range(1, 18)]
    assert values == sorted(values, reverse=True)
    assert mold.parameters["L_s"] == "1.0"
    for i in range(2, 17):
        text = mold.parameters[f"line{i}"]
        assert text.count(".") == 1
        assert len(text.split(".")[1]) == 2
    assert len(mold.parameters["line1"].split(".")[1]) == 1
    assert len(mold.parameters["line17"].split(".")[1]) == 1

    mold_120 = EC0120_B000(line_data=_profile())
    mold_120.set_params(_tube(), {**_EXT, "图号": "EC0120-B0000001"})
    assert mold_120.parameters["L"] == "565"
    assert mold_120.parameters["line1"] == "55.0"
    assert mold_120.parameters["line17"] == "46.0"
    assert "P" not in mold_120.parameters
    assert len(mold_120.parameters["line2"].split(".")[1]) == 2


def _profile_with_small_end_straight():
    # 大径后先收到小径，再保持到管件末尾。
    points = [{"X": float(x), "Y": 55.0 - 9.0 * x / 12.0} for x in range(0, 13)]
    points.extend({"X": float(x), "Y": 46.0} for x in range(13, 17))
    return points


def test_taper_lines_span_the_provided_profile():
    mold = EC0121_B000(line_data=_profile_with_small_end_straight())
    mold.set_params(_tube(), _EXT)
    assert mold.parameters["L_s"] == "1.0"
    assert mold.parameters["line1"] == "55.0"
    assert mold.parameters["line17"] == "46.0"


def test_taper_lines_use_shortened_span_after_straight_is_removed():
    # 截掉末端直线段后，跨度 12，L_s = 12/16 = 0.75，保留一位小数为 0.8。
    profile = [{"X": float(x), "Y": 55.0 - 9.0 * x / 12.0} for x in range(0, 13)]
    mold = EC0121_B000(line_data=profile)
    mold.set_params(_tube(), _EXT)
    assert mold.parameters["L_s"] == "0.8"
    assert mold.parameters["line1"] == "55.0"
    assert mold.parameters["line17"] == "46.0"


def test_taper_lines_use_equal_axial_spacing_not_index_spacing():
    mold = EC0121_B000(line_data=_uneven_profile())
    mold.set_params(_tube(), _EXT)
    assert mold.parameters["L_s"] == "10.0"
    assert mold.parameters["line1"] == "55.0"
    assert mold.parameters["line17"] == "46.0"
    # 轴向 0→160，间距 10；第 2 点应落在 X=10，直径 54.44。
    assert mold.parameters["line2"] == "54.44"
    # 若按点序号取样，小径端加密后 line2 不会是 54.44。
    values = [float(mold.parameters[f"line{i}"]) for i in range(1, 18)]
    assert values == sorted(values, reverse=True)
