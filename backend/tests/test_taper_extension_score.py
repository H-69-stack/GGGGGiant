"""Taper 外延伸率：≤25% 满分，25%～30% 略扣，超过 30% 重罚。"""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.pp.legacy_opt.common import taper_extension_score  # noqa: E402


def test_within_25_percent_is_full_score():
    assert taper_extension_score(0.098, 1 / 3, 1 / 3) == 1.0
    assert taper_extension_score(0.25, 0.25, 0.25) == 1.0
    assert taper_extension_score(0.1636, 1 / 3, 1 / 3) == 1.0


def test_between_25_and_30_is_slightly_reduced():
    at_ideal = taper_extension_score(0.25, 0.25, 0.25)
    mid = taper_extension_score(0.275, 0.25, 0.25)
    at_limit = taper_extension_score(0.30, 0.25, 0.25)
    assert at_ideal > mid > at_limit > 0
    assert abs(at_limit - (0.25 / 0.30)) < 1e-9


def test_over_30_percent_keeps_hard_penalty():
    assert taper_extension_score(0.3000001, 0.25, 0.25) == -3
    assert taper_extension_score(0.31, 1 / 3, 1 / 3) == -3


def test_lower_weight_scales_full_score():
    assert abs(taper_extension_score(0.20, 0.125, 0.25) - 0.5) < 1e-9
