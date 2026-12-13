# -*- coding: utf-8 -*-
"""直线段预测量 / 等截面免精测填充：纯函数单测（合成数据，不跑真实 STP/OCP 测量）。"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy.interpolate import CubicSpline

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.pp import parse_measurement_options  # noqa: E402
from core.entity import settings  # noqa: E402
from core.pp.tube import brep_engine, station_plan  # noqa: E402


_STRAIGHT_ENV_PREFIXES = ('GTAPP_STRAIGHT_', 'GTAPP_STATION_MM', 'GTAPP_STATION_GRID')


def _clean_env(**extra):
    """只去掉测量相关变量，避免影响解释器自身环境。"""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_STRAIGHT_ENV_PREFIXES)}
    env.update({k: str(v) for k, v in extra.items()})
    return mock.patch.dict(os.environ, env, clear=True)


def _ring(radius, wall=2.0, perimeter=None, station=0.0, status='measured'):
    """造一行带 2D 轮廓的截面读数（字段与 brep_engine.section_record 对齐）。"""
    ring = [[float(radius), 0.0], [0.0, float(radius)],
            [-float(radius), 0.0], [0.0, -float(radius)]]
    inner = [[float(radius - wall), 0.0], [0.0, float(radius - wall)],
             [-float(radius - wall), 0.0], [0.0, -float(radius - wall)]]
    return {
        'cumulative_length': float(station),
        'position': [0.0, 0.0, float(station)], 'normal': [0.0, 0.0, 1.0],
        'basis_u': [1.0, 0.0, 0.0], 'basis_v': [0.0, 1.0, 0.0],
        'perimeter': float(perimeter if perimeter is not None else 2.0 * np.pi * radius),
        'inner_perimeter': 2.0 * np.pi * max(float(radius) - float(wall), 1e-3),
        'equivalent_diameter': float(perimeter if perimeter is not None
                                     else 2.0 * np.pi * radius) / np.pi,
        'wall_thickness': float(wall), 'wall_thickness_min': float(wall) * 0.9,
        'wall_thickness_max': float(wall) * 1.1, 'wall_thickness_mean': float(wall),
        'wall_area': 0.5, 'centroid_residual_mm': 0.01, 'normal_deviation_deg': 0.1,
        'measurement_status': status, 'thickness_sample_count': 96,
        'contour_repairs': [], 'plane_offset_mm': 0.0, 'intersection_fuzzy_mm': 0.0,
        'outer_2d': ring, 'inner_2d': inner,
    }


def _straight_spline(length=100.0, samples=801):
    """沿 Z 的直线中心线：弧长参数 = 样条参数。"""
    t = np.linspace(0.0, length, samples)
    points = np.column_stack([np.zeros_like(t), np.zeros_like(t), t])
    return CubicSpline(t, points), t


def _bent_spline(radius=100.0, samples=801):
    """XZ 平面内半径 R 的圆弧：曲率 = 1/R。"""
    length = 0.5 * np.pi * radius
    t = np.linspace(0.0, length, samples)
    points = np.column_stack([
        radius * np.sin(t / radius),
        np.zeros_like(t),
        radius * (1.0 - np.cos(t / radius)),
    ])
    return CubicSpline(t, points), t


def _fill_options(**overrides):
    options = {
        'probes': 8, 'fill_mode': 'const', 'end_mm': 15.0, 'span_mm': 40.0,
        'curvature_radius_mm': 2000.0,
        'perim_tol_mm': 0.02, 'wall_tol_mm': 0.005, 'radial_tol_mm': 0.01,
    }
    options.update(overrides)
    return options


class StraightReaderTest(unittest.TestCase):
    """环境变量 / 请求级显式值的优先级与夹取。"""

    def test_defaults_are_feature_off(self):
        with _clean_env():
            options = station_plan.straight_options()
        self.assertEqual(options['probes'], 0)
        self.assertEqual(options['fill_mode'], 'const')
        self.assertAlmostEqual(options['end_mm'], 15.0)
        self.assertAlmostEqual(options['span_mm'], 40.0)

    def test_request_value_beats_environment(self):
        with _clean_env(GTAPP_STRAIGHT_PROBES='30', GTAPP_STRAIGHT_FILL='linear',
                        GTAPP_STRAIGHT_END_MM='25', GTAPP_STRAIGHT_SPAN_MM='80'):
            options = station_plan.straight_options(
                probes=12, fill='const', end_mm=20, span_mm=60)
        self.assertEqual(options['probes'], 12)
        self.assertEqual(options['fill_mode'], 'const')
        self.assertAlmostEqual(options['end_mm'], 20.0)
        self.assertAlmostEqual(options['span_mm'], 60.0)

    def test_auto_probes_from_env_and_literal(self):
        with _clean_env(GTAPP_STRAIGHT_PROBES='auto'):
            self.assertEqual(station_plan.straight_options()['probes'], 'auto')
        with _clean_env():
            self.assertEqual(station_plan.straight_options(probes='on')['probes'], 'auto')
            self.assertEqual(station_plan.straight_options(probes='off')['probes'], 0)
            self.assertEqual(station_plan.straight_options(probes=999)['probes'], 200)
            self.assertEqual(station_plan.straight_options(probes=-3)['probes'], 0)

    def test_clamps_end_and_span(self):
        with _clean_env():
            self.assertAlmostEqual(station_plan.straight_options(span_mm=1)['span_mm'], 5.0)
            self.assertAlmostEqual(station_plan.straight_options(span_mm=999)['span_mm'], 200.0)
            self.assertAlmostEqual(station_plan.straight_options(end_mm=-5)['end_mm'], 0.0)
            self.assertAlmostEqual(station_plan.straight_options(end_mm=99)['end_mm'], 50.0)

    def test_tolerance_aliases_and_env(self):
        with _clean_env(GTAPP_STRAIGHT_WALL_MM='0.02'):
            options = station_plan.straight_options(
                tolerances={'perim_tol_mm': 0.05, 'radial_tol_mm': 0.03})
        self.assertAlmostEqual(options['perim_tol_mm'], 0.05)
        self.assertAlmostEqual(options['wall_tol_mm'], 0.02)
        self.assertAlmostEqual(options['radial_tol_mm'], 0.03)


class ProbePlanTest(unittest.TestCase):
    """判定站规划：自动站数公式、禁用条件、端部有效长度。"""

    def test_auto_probe_formula_and_bounds(self):
        self.assertEqual(brep_engine.auto_straight_probe_count(100.0, 40.0), 4)
        self.assertEqual(brep_engine.auto_straight_probe_count(200.0, 40.0), 6)
        self.assertEqual(brep_engine.auto_straight_probe_count(1000.0, 40.0), 26)
        self.assertEqual(brep_engine.auto_straight_probe_count(10 ** 6, 5.0), 200)
        self.assertEqual(brep_engine.auto_straight_probe_count(100.0, 0.0), 4)

    def test_end_treatment_fit_window(self):
        self.assertEqual(brep_engine._end_treatment_fit_window(None), 10.0)
        self.assertEqual(brep_engine._end_treatment_fit_window({'fit_window_mm': 20}), 20.0)
        self.assertEqual(brep_engine._end_treatment_fit_window({'fit_window_mm': 0}), 2.0)
        self.assertEqual(brep_engine._end_treatment_fit_window({'fit_window_mm': 500}), 100.0)
        self.assertEqual(brep_engine._end_treatment_fit_window({'fit_window_mm': 'x'}), 10.0)

    def _plan(self, **overrides):
        stations = np.arange(0, 200, 1.0)
        kwargs = dict(step_mm=1.0, n_stations=len(stations), arc_length=float(stations[-1]),
                      options=_fill_options(probes=8), fit_window_mm=10.0, stations=stations)
        kwargs.update(overrides)
        return brep_engine.resolve_probe_plan(**kwargs)

    def test_enabled_plan(self):
        plan = self._plan()
        self.assertTrue(plan['enabled'])
        self.assertIsNone(plan['reason'])
        self.assertEqual(plan['probe_count'], 8)
        self.assertEqual(len(plan['probe_idx']), 8)
        self.assertEqual(plan['probe_spacing_mm'], 28.0)
        self.assertAlmostEqual(plan['end_mm'], 15.0)
        self.assertGreater(plan['forced_stations'], 0)

    def test_effective_end_follows_fit_window(self):
        plan = self._plan(fit_window_mm=20.0)
        self.assertTrue(plan['enabled'])
        self.assertAlmostEqual(plan['end_mm'], 22.0)
        plan = self._plan(options=_fill_options(probes=8, end_mm=5.0), fit_window_mm=30.0)
        self.assertAlmostEqual(plan['end_mm'], 32.0)

    def test_auto_probes(self):
        plan = self._plan(options=_fill_options(probes='auto'))
        self.assertTrue(plan['enabled'])
        self.assertEqual(plan['probe_count'], 6)

    def test_disable_reasons(self):
        self.assertEqual(self._plan(options=_fill_options(fill_mode='off'))['reason'],
                         'straight_fill=off')
        self.assertIn('仅 1 mm 布点', self._plan(step_mm=2.0)['reason'])
        self.assertIn('站位不足（7 < 8）', self._plan(n_stations=7)['reason'])
        self.assertEqual(self._plan(options=_fill_options(probes=0))['reason'],
                         'straight_probes=0')
        self.assertIn('判定站数不足', self._plan(options=_fill_options(probes=2))['reason'])
        self.assertIn('站位不足（200 < 201）',
                      self._plan(options=_fill_options(probes=193))['reason'])

    def test_forced_end_coverage_disables(self):
        stations = np.arange(0, 20, dtype=float) * 5.0
        plan = brep_engine.resolve_probe_plan(
            1.0, len(stations), float(stations[-1]), _fill_options(probes=4, end_mm=50.0),
            10.0, stations=stations)
        self.assertFalse(plan['enabled'])
        self.assertEqual(plan['reason'], '端部强制精测已覆盖全部站位')

    def test_summary_is_full_dict_even_when_disabled(self):
        plan = self._plan(options=_fill_options(fill_mode='off'))
        summary = brep_engine.build_straight_summary(plan, _fill_options(fill_mode='off'))
        expected = {
            'enabled', 'reason', 'arc_length_mm', 'probe_count', 'probe_spacing_mm',
            'end_mm', 'span_mm', 'fill_mode', 'thresholds', 'planned_stations',
            'measured_fine_stations', 'filled_stations', 'filled_ratio', 'intervals',
            'passed_intervals', 'blocked_intervals', 'max_interval_mm', 'saved_cuts',
            'suspect_fill_rows',
        }
        self.assertEqual(set(summary), expected)
        self.assertEqual(set(summary['thresholds']),
                         {'perim_mm', 'wall_mm', 'radial_mm', 'curvature_radius_mm'})
        self.assertFalse(summary['enabled'])
        self.assertEqual(summary['reason'], 'straight_fill=off')
        self.assertEqual(summary['filled_ratio'], 0.0)
        self.assertEqual(summary['blocked_intervals'], 0)

    def test_summary_counts(self):
        plan = self._plan()
        summary = brep_engine.build_straight_summary(
            plan, _fill_options(), measured_fine_stations=64, filled_stations=40,
            intervals=7, passed_intervals=6, max_interval_mm=37.5, suspect_fill_rows=3)
        self.assertTrue(summary['enabled'])
        self.assertEqual(summary['planned_stations'], 200)
        self.assertAlmostEqual(summary['filled_ratio'], 40.0 / 200.0)
        self.assertEqual(summary['blocked_intervals'], 1)
        self.assertEqual(summary['saved_cuts'], 40)
        self.assertEqual(summary['suspect_fill_rows'], 3)
        self.assertAlmostEqual(summary['max_interval_mm'], 37.5)
        self.assertAlmostEqual(summary['thresholds']['perim_mm'], 0.02)


class PlanStraightFillTest(unittest.TestCase):
    """四项判据 + span 上限。"""

    def _cases(self, fill_options=None, bent=False):
        spline, dense_t = (_bent_spline() if bent else _straight_spline())
        stations = np.arange(0, 101, 1.0)
        probe_idx = np.array([0, 10, 20, 30, 40])
        arc = dense_t
        rows = {int(index): _ring(1.0, station=float(index)) for index in probe_idx}
        return rows, probe_idx, stations, spline, arc, dense_t

    def test_straight_identical_passes(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertTrue(result)
        self.assertTrue(all(result.values()))

    def test_perimeter_jump_blocks_interval(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        rows[10] = _ring(1.0, perimeter=2.0 * np.pi + 0.1, station=10.0)
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(result[(0, 10)])
        self.assertTrue(result[(20, 30)])

    def test_wall_jump_blocks_interval(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        rows[10] = _ring(1.0, wall=2.05, station=10.0)
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(result[(0, 10)])

    def test_radial_shape_jump_blocks_interval(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        shifted = _ring(1.05, station=10.0)
        shifted['perimeter'] = rows[0]['perimeter']
        rows[10] = shifted
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(result[(0, 10)])

    def test_curvature_blocks_interval(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases(bent=True)
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(any(result.values()))

    def test_span_hard_cap_blocks_long_interval(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        wide_idx = np.array([0, 60])
        wide_rows = {int(index): _ring(1.0, station=float(index)) for index in wide_idx}
        result = brep_engine._plan_straight_fill(
            wide_rows, wide_idx, stations, spline, arc, dense_t,
            _fill_options(span_mm=40.0))
        self.assertFalse(result[(0, 60)])
        result = brep_engine._plan_straight_fill(
            wide_rows, wide_idx, stations, spline, arc, dense_t,
            _fill_options(span_mm=80.0))
        self.assertTrue(result[(0, 60)])

    def test_missing_row_and_adjacent_probe(self):
        rows, probe_idx, stations, spline, arc, dense_t = self._cases()
        del rows[10]
        result = brep_engine._plan_straight_fill(
            rows, probe_idx, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(result[(0, 10)])
        adjacent = np.array([0, 1, 2])
        adjacent_rows = {i: _ring(1.0, station=float(i)) for i in adjacent}
        result = brep_engine._plan_straight_fill(
            adjacent_rows, adjacent, stations, spline, arc, dense_t, _fill_options())
        self.assertFalse(any(result.values()))


class FilledSectionContractTest(unittest.TestCase):
    """填充行契约：浅拷贝、标记、无 fill_from/to、恒定/线性权重。"""

    def _rows(self):
        return _ring(1.0, wall=2.0, station=0.0), _ring(1.2, wall=2.4, station=10.0)

    def test_flags_and_no_stale_keys(self):
        row_a, row_b = self._rows()
        row_a['refined_station'] = True
        row_a['fill_from_mm'] = 0.0
        row_a['fill_to_mm'] = 10.0
        entry = brep_engine._filled_section(
            row_a, row_b, 0.5, cumulative_length=5.0,
            position=np.array([0.0, 0.0, 5.0]), normal=np.array([0.0, 0.0, 1.0]))
        self.assertEqual(entry['measurement_status'], 'interpolated')
        self.assertEqual(entry['station_source'], 'straight_fill')
        self.assertTrue(entry['straight_fill'])
        self.assertEqual(entry['thickness_sample_count'], 0)
        self.assertNotIn('fill_from_mm', entry)
        self.assertNotIn('fill_to_mm', entry)
        self.assertNotIn('refined_station', entry)
        self.assertAlmostEqual(entry['cumulative_length'], 5.0)
        self.assertEqual(entry['position'], [0.0, 0.0, 5.0])
        self.assertIsNot(entry['outer_2d'], row_a['outer_2d'])
        self.assertEqual(len(entry['outer_2d']), 192)
        self.assertEqual(len(entry['inner_2d']), 192)
        self.assertNotIn('straight_fill', row_a)
        self.assertAlmostEqual(entry['perimeter'], (row_a['perimeter'] + row_b['perimeter']) / 2.0,
                               places=6)
        self.assertAlmostEqual(entry['wall_thickness'], 2.2, places=6)

    def test_linear_weight(self):
        row_a, row_b = self._rows()
        entry = brep_engine._filled_section(
            row_a, row_b, 0.25, cumulative_length=2.5,
            position=np.array([0.0, 0.0, 2.5]), normal=np.array([0.0, 0.0, 1.0]))
        expected_perim = 0.75 * row_a['perimeter'] + 0.25 * row_b['perimeter']
        self.assertAlmostEqual(entry['perimeter'], expected_perim, places=6)
        self.assertAlmostEqual(entry['wall_thickness'], 2.1, places=6)
        self.assertAlmostEqual(entry['inner_perimeter'],
                               0.75 * row_a['inner_perimeter'] + 0.25 * row_b['inner_perimeter'],
                               places=6)


class FillReviewPropagationTest(unittest.TestCase):
    """填充行两侧端点需复核时降级为 needs_review。"""

    def _fill(self, station):
        entry = _ring(1.0, station=station)
        entry.update({'measurement_status': 'interpolated',
                      'station_source': 'straight_fill', 'straight_fill': True})
        return entry

    def test_no_fill_rows_is_noop(self):
        rows = [_ring(1.0, status='measured'), _ring(1.0, status='needs_review')]
        self.assertEqual(brep_engine.propagate_fill_review(rows), 0)

    def test_bracketed_by_needs_review(self):
        rows = [_ring(1.0, station=0.0, status='measured'),
                self._fill(1.0), self._fill(2.0),
                _ring(1.0, station=3.0, status='needs_review')]
        self.assertEqual(brep_engine.propagate_fill_review(rows), 2)
        for row in rows[1:3]:
            self.assertEqual(row['measurement_status'], 'needs_review')
            self.assertTrue(row['straight_fill_bracketed'])

    def test_bracketed_by_missing_station(self):
        rows = [self._fill(0.0), _ring(1.0, station=1.0, status='measured')]
        self.assertEqual(brep_engine.propagate_fill_review(rows), 1)
        self.assertEqual(rows[0]['measurement_status'], 'needs_review')

    def test_clean_neighbours_stay_interpolated(self):
        rows = [_ring(1.0, station=0.0), self._fill(1.0), _ring(1.0, station=2.0)]
        self.assertEqual(brep_engine.propagate_fill_review(rows), 0)
        self.assertEqual(rows[1]['measurement_status'], 'interpolated')


class MeasurementSignatureTest(unittest.TestCase):
    """缓存键要随布点/网格/直线段选项变化，默认组合保持历史空串。"""

    def test_default_is_empty(self):
        with _clean_env():
            self.assertEqual(settings.measurement_signature(), '')

    def test_straight_env_changes_signature(self):
        with _clean_env(GTAPP_STRAIGHT_PROBES='auto'):
            signature = settings.measurement_signature()
        self.assertEqual(signature, 'pautofconste15sp40')
        with _clean_env(GTAPP_STRAIGHT_PROBES='auto', GTAPP_STATION_MM='3'):
            self.assertEqual(settings.measurement_signature(), 's3g1_pautofconste15sp40')

    def test_straight_off_keeps_empty(self):
        with _clean_env(GTAPP_STRAIGHT_PROBES='off'):
            self.assertEqual(settings.measurement_signature(), '')
        with _clean_env(GTAPP_STRAIGHT_PROBES='auto', GTAPP_STRAIGHT_FILL='off'):
            self.assertEqual(settings.measurement_signature(), '')

    def test_explicit_options_and_backward_compatible_call(self):
        self.assertEqual(
            settings.measurement_signature(
                step_mm=2, grid=2,
                straight={'probes': 12, 'fill_mode': 'linear',
                          'end_mm': 15.0, 'span_mm': 40.0}),
            's2g2_p12flineare15sp40')
        self.assertNotEqual(
            settings.measurement_signature(
                straight={'probes': 12, 'fill_mode': 'const',
                          'end_mm': 15.0, 'span_mm': 40.0}),
            settings.measurement_signature(
                straight={'probes': 12, 'fill_mode': 'const',
                          'end_mm': 15.0, 'span_mm': 80.0}))
        with _clean_env():
            self.assertEqual(settings.measurement_signature(step_mm=1, grid=1), '')


class MeasurementParseTest(unittest.TestCase):
    """上传接口的 measurement JSON / 独立字段解析与校验。"""

    def test_measurement_json(self):
        payload = json.dumps({'straight_probes': 'auto', 'straight_fill': 'const',
                              'straight_end_mm': 15, 'straight_span_mm': 40})
        kwargs, error = parse_measurement_options({'measurement': payload})
        self.assertIsNone(error)
        self.assertEqual(kwargs, {'straight_probes': 'auto', 'straight_fill': 'const',
                                  'straight_end_mm': 15.0, 'straight_span_mm': 40.0})

    def test_individual_form_fields(self):
        kwargs, error = parse_measurement_options(
            {'straight_probes': '12', 'straight_fill': 'linear',
             'straight_end_mm': '20', 'straight_span_mm': '80'})
        self.assertIsNone(error)
        self.assertEqual(kwargs, {'straight_probes': 12, 'straight_fill': 'linear',
                                  'straight_end_mm': 20.0, 'straight_span_mm': 80.0})

    def test_empty_form_keeps_legacy_behaviour(self):
        self.assertEqual(parse_measurement_options({}), ({}, None))
        self.assertEqual(parse_measurement_options({'straight_end_mm': ''}), ({}, None))

    def test_invalid_payloads(self):
        cases = [
            ({'measurement': 'not-json'}, '不是合法 JSON'),
            ({'measurement': '[]'}, '必须是 JSON 对象'),
            ({'measurement': json.dumps({'straight_probes': 250})}, '0～200'),
            ({'measurement': json.dumps({'straight_probes': 4.5})}, '必须是整数'),
            ({'measurement': json.dumps({'straight_fill': 'wild'})}, 'const / linear / off'),
            ({'straight_end_mm': '60'}, '0～50'),
            ({'straight_span_mm': '3'}, '5～200'),
        ]
        for form, needle in cases:
            kwargs, error = parse_measurement_options(form)
            self.assertEqual(kwargs, {})
            self.assertIsInstance(error, str)
            self.assertIn(needle, error)


if __name__ == '__main__':
    unittest.main()
