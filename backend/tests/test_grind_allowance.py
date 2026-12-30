"""保存前的研磨余量：仅壁厚叠加余量，外径周长保持不变。"""
import os
import sys

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.pp.grind_allowance import apply_grind_allowance  # noqa: E402


def test_grind_allowance_adds_wall_only_and_keeps_perimeter():
    perimeter = 100.0
    thickness = 2.0
    allowance = 0.3
    results = {
        "wall_thickness_data": [{
            "中心线长度(mm)": 10,
            "外径周长(mm)": perimeter,
            "壁厚(mm)": thickness,
        }],
        "manual_segments": {
            "thicknesses": [2.0, 0, 1.5],
            "final_curve": [{"s": 0, "wall_thickness": 2.0}],
            "perimeter_curve": [{"s": 0, "perimeter": perimeter, "wall_thickness": 2.0}],
        },
        "segments": {"T1": 2.0, "T2": 0.0, "T3": 1.5, "TL1": 80.0},
        "qa": {"wall_thickness": {"parsed": {"T1": 2.0, "T2": 0, "TL1": 80}, "values": {"T1": 2.0}}},
    }
    results["centerline_perimeter_data"] = results["wall_thickness_data"]

    apply_grind_allowance(results, allowance)

    row = results["wall_thickness_data"][0]
    assert row["外径周长(mm)"] == perimeter
    assert row["壁厚(mm)"] == 2.3
    assert "中心线长度(mm)" in row
    assert results["manual_segments"]["thicknesses"] == [2.3, 0, 1.8]
    assert results["manual_segments"]["final_curve"][0]["wall_thickness"] == 2.3
    assert results["manual_segments"]["perimeter_curve"][0]["perimeter"] == perimeter
    assert results["manual_segments"]["perimeter_curve"][0]["wall_thickness"] == 2.3
    assert results["qa"]["wall_thickness"]["parsed"]["T1"] == 2.3
    assert results["qa"]["wall_thickness"]["parsed"]["T2"] == 0
    assert results["qa"]["wall_thickness"]["parsed"]["TL1"] == 80
    assert results["segments"]["T1"] == 2.3
    assert results["segments"]["T2"] == 0.0
    assert results["segments"]["T3"] == 1.8
    assert results["segments"]["TL1"] == 80.0
    assert results["centerline_perimeter_data"][0]["壁厚(mm)"] == 2.3
    assert results["grind_allowance_mm"] == 0.3

    apply_grind_allowance(results, 0)
    assert results["wall_thickness_data"][0]["壁厚(mm)"] == 2.3
    assert results["grind_allowance_mm"] == 0.3
