"""Unit tests for Algorithm B endpoint inward-retry recovery."""
from __future__ import annotations

import numpy as np
import pytest

from core.pp.tube import fixed_x_engine


def _make_section(valid=True, **extra):
    sec = {"valid": valid}
    sec.update(extra)
    return sec


def test_first_station_recovers_inward_at_025(monkeypatch):
    bbox = [0.0, -10.0, -10.0, 100.0, 10.0, 10.0]
    xs = fixed_x_engine._fixed_x_grid(bbox, 1.0)
    results = [_make_section(True, tag=i) for i in range(len(xs))]
    results[0] = _make_section(False, reason="custom_plane_no_valid_two_loop_section")
    calls = []

    def fake_section_shape(_shape, origin, normal, *, details=True, deflection=0.0005):
        calls.append((float(origin[0]), normal.tolist(), details, deflection))
        if np.isclose(origin[0], 99.75):
            return _make_section(True, tag="recovered_0")
        return _make_section(False, reason="miss")

    monkeypatch.setattr(fixed_x_engine, "section_shape", fake_section_shape)
    xs_out, res_out, recoveries = fixed_x_engine._recover_failed_end_stations(
        object(), xs, results, bbox, 1.0
    )

    assert len(calls) == 1
    assert np.isclose(xs_out[0], 99.75)
    assert res_out[0]["valid"] is True
    assert res_out[0]["measurement_source"] == "local_ocp_end_inset_recovery"
    assert res_out[0]["plane_offset_mm"] == pytest.approx(0.15)
    assert np.allclose(xs_out[1:], xs[1:])
    assert [r["tag"] for r in res_out[1:]] == list(range(1, len(xs)))
    assert recoveries == [{
        "index": 0,
        "original_x": pytest.approx(99.9),
        "recovered_x": pytest.approx(99.75),
        "inset_mm": pytest.approx(0.25),
    }]


def test_last_station_recovers_inward_at_05(monkeypatch):
    bbox = [10.0, -10.0, -10.0, 110.0, 10.0, 10.0]
    xs = fixed_x_engine._fixed_x_grid(bbox, 1.0)
    results = [_make_section(True, tag=i) for i in range(len(xs))]
    results[-1] = _make_section(False, reason="custom_plane_no_valid_two_loop_section")
    calls = []

    def fake_section_shape(_shape, origin, normal, *, details=True, deflection=0.0005):
        calls.append(float(origin[0]))
        if np.isclose(origin[0], 10.5):
            return _make_section(True, tag="recovered_last")
        return _make_section(False, reason="miss")

    monkeypatch.setattr(fixed_x_engine, "section_shape", fake_section_shape)
    xs_out, res_out, recoveries = fixed_x_engine._recover_failed_end_stations(
        object(), xs, results, bbox, 1.0
    )

    assert calls == [pytest.approx(10.25), pytest.approx(10.5)]
    assert np.isclose(xs_out[-1], 10.5)
    assert res_out[-1]["valid"] is True
    assert res_out[-1]["measurement_source"] == "local_ocp_end_inset_recovery"
    assert res_out[-1]["plane_offset_mm"] == pytest.approx(0.4)
    assert np.allclose(xs_out[:-1], xs[:-1])
    assert recoveries == [{
        "index": len(xs) - 1,
        "original_x": pytest.approx(10.1),
        "recovered_x": pytest.approx(10.5),
        "inset_mm": pytest.approx(0.5),
    }]


def test_small_step_never_crosses_neighbor(monkeypatch):
    bbox = [0.0, -10.0, -10.0, 20.0, 10.0, 10.0]
    xs = fixed_x_engine._fixed_x_grid(bbox, 0.4)
    # xs[0] = 19.9, xs[1] = 19.5; only inset 0.25 (19.65 > 19.55) is valid.
    # xs[-1] = 0.1, xs[-2] > 0.1 (<= 0.5); inset 0.5/0.8 would cross xs[-2].
    results = [_make_section(True) for _ in range(len(xs))]
    results[0] = _make_section(False, reason="miss")
    results[-1] = _make_section(False, reason="miss")
    tried_x = []

    def fake_section_shape(_shape, origin, normal, *, details=True, deflection=0.0005):
        tried_x.append(float(origin[0]))
        return _make_section(False, reason="still_miss")

    monkeypatch.setattr(fixed_x_engine, "section_shape", fake_section_shape)
    xs_out, res_out, recoveries = fixed_x_engine._recover_failed_end_stations(
        object(), xs, results, bbox, 0.4
    )

    assert all(x > float(xs[1]) + 0.05 or x < float(xs[-2]) - 0.05 for x in tried_x)
    assert np.all(np.diff(xs_out) < 0)
    assert recoveries == []
    assert not res_out[0]["valid"]
    assert not res_out[-1]["valid"]


def test_valid_endpoints_skip_section_shape_calls(monkeypatch):
    bbox = [0.0, -10.0, -10.0, 50.0, 10.0, 10.0]
    xs = fixed_x_engine._fixed_x_grid(bbox, 1.0)
    results = [_make_section(True) for _ in range(len(xs))]
    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("section_shape should not be called when endpoints are valid")

    monkeypatch.setattr(fixed_x_engine, "section_shape", fail_if_called)
    xs_out, res_out, recoveries = fixed_x_engine._recover_failed_end_stations(
        object(), xs, results, bbox, 1.0
    )

    assert not called
    assert np.allclose(xs_out, xs)
    assert len(res_out) == len(results)
    assert recoveries == []
