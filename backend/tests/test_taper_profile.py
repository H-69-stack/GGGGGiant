"""Taper 形线：从大径截到 Taper 小径端，完整保留测点。"""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.common.profile_compute import compute_taper_profile  # noqa: E402


def _centerline():
    rows = []
    for s in range(0, 21):
        if s < 4:
            diameter = 60.0
        elif s < 10:
            diameter = 55.0 - (s - 4) * 1.5
        elif s < 16:
            diameter = 47.53
        else:
            diameter = 45.999
        rows.append({
            "中心线长度(mm)": float(s),
            "外径周长(mm)": diameter * 3.141592653589793,
        })
    return rows


def test_taper_profile_runs_from_large_diameter_to_tube_end_without_dedup():
    params = [
        {"参数": "B_D", "值": 55.0},
        {"参数": "m_D", "值": 46.0},
        {"参数": "TL", "值": 16.0},
    ]
    result = compute_taper_profile(_centerline(), params)
    assert result["success"] is True
    line = result["line_data"]
    xs = [point["X"] for point in line]
    ys = [point["Y"] for point in line]
    assert xs[0] == 0.0
    assert xs[-1] == 16.0
    assert ys[0] == 55.0
    assert ys[-1] == 45.999
    assert len(line) == 17
    assert ys.count(47.53) == 6
    assert max(xs[i + 1] - xs[i] for i in range(len(xs) - 1)) == 1.0


def test_taper_profile_stops_at_confirmed_straight_start():
    params = [
        {"参数": "B_D", "值": 55.0},
        {"参数": "m_D", "值": 46.0},
        {"参数": "TL", "值": 11.0},
        {"参数": "L4", "值": 5.0},
    ]
    result = compute_taper_profile(_centerline(), params)
    assert result["success"] is True
    line = result["line_data"]
    xs = [point["X"] for point in line]
    ys = [point["Y"] for point in line]
    assert xs[0] == 0.0
    assert xs[-1] == 11.0
    assert ys[0] == 55.0
    # 管尾 20，往回让出 L4=5 后落在中心线 15，直径仍是直线段前的 47.53。
    assert ys[-1] == 47.53
    assert 45.999 not in ys
    assert max(xs) == 11.0
