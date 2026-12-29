"""普通抽+Taper 路线：确认直线段后，Taper 长度 L3 再减去 L4。"""
from __future__ import annotations

import os
import sys

import pandas as pd

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.pp.legacy_opt.opt_nor_taper import OPT_Nor_Taper  # noqa: E402
from core.pp.legacy_opt.opt_nor_taper_kuo import OPT_Nor_Taper_Kuo  # noqa: E402


def _analysis(l4=0.0):
    rows = []
    for s in range(0, 201):
        diameter = 50.0 - 10.0 * s / 200.0
        rows.append({
            "中心线长度(mm)": float(s),
            "外径周长(mm)": diameter * 3.141592653589793,
            "壁厚(mm)": 1.5,
        })
    return {
        "wall_thickness_data": pd.DataFrame(rows),
        "segments": {"D1": 50.0, "D3": 40.0, "T1": 1.5, "T2": 1.5, "T3": 1.5, "T4": 0, "TL1": 200},
        "centerline_length": 200.0,
        "volume": 80000.0,
        "L4": l4,
    }


def test_nor_taper_l3_subtracts_confirmed_straight_length():
    without = OPT_Nor_Taper(_analysis(0), L4=0)
    with_l4 = OPT_Nor_Taper(_analysis(40), L4=40)
    _, _, l3_without, *_ = without._calculate_fitness_change({"D0": 52, "T0": 1.6})
    _, _, l3_with, *_ = with_l4._calculate_fitness_change({"D0": 52, "T0": 1.6})
    assert l3_without == 200
    assert l3_with == 160


def test_nor_taper_kuo_l3_subtracts_confirmed_straight_length():
    without = OPT_Nor_Taper_Kuo(_analysis(0), L4=0)
    with_l4 = OPT_Nor_Taper_Kuo(_analysis(40), L4=40)
    _, _, _, l3_without, *_ = without._calculate_fitness_change({"D0": 48, "T0": 1.6, "Dn": 46})
    _, _, _, l3_with, *_ = with_l4._calculate_fitness_change({"D0": 48, "T0": 1.6, "Dn": 46})
    assert l3_with == max(0, l3_without - 40)
