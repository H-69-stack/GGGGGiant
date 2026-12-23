"""可搜索扩口小径路线：扩口段优化度含冷扩优先分。"""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.pp.legacy_opt.common import flaring_segment_score  # noqa: E402
from core.pp.legacy_opt.opt_nor_kuo import OPT_Nor_Kuo  # noqa: E402


def test_cold_ratio_adds_half_expansion_weight():
    weight = 1 / 3
    hot = flaring_segment_score(0.328, weight)
    cold = flaring_segment_score(0.231, weight)
    ratio_only_hot = min(1.0, (0.8 / 0.328) * weight)
    ratio_only_cold = min(1.0, (0.8 / 0.231) * weight)
    assert abs(hot - ratio_only_hot) < 1e-9
    assert abs(cold - (ratio_only_cold + weight * 0.5)) < 1e-9
    assert cold > hot


def test_boundary_25_percent_is_cold():
    weight = 0.25
    at_limit = flaring_segment_score(0.25, weight)
    just_over = flaring_segment_score(0.2500001, weight)
    assert at_limit > just_over
    ratio_score = min(1.0, (0.8 / 0.25) * weight)
    assert abs(at_limit - (ratio_score + weight * 0.5)) < 1e-9


def test_over_80_percent_keeps_penalty_without_cold_bonus():
    assert flaring_segment_score(0.81, 0.25) == -3


def test_normal_flaring_route_keeps_ratio_only_score():
    """普通抽+扩口的扩口小径固定为 D3，不叠加冷扩优先分。"""
    import inspect
    source = inspect.getsource(OPT_Nor_Kuo._calculate_fitness)
    assert "flaring_segment_score" not in source
    assert "KKYHXS" in source
