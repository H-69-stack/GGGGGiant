"""Post-measurement alarm tests (wall jump + algorithm-B end faces)."""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.pp.tube.measurement_alarms import (  # noqa: E402
    B_END_FACE_TILT_LIMIT_DEG,
    CODE_B_END_FACE_NONSTANDARD,
    CODE_B_END_FACE_TILT,
    CODE_WALL_JUMP,
    WALL_JUMP_THRESHOLD_MM,
    alarms_from_end_face_diagnostics,
    attach_measurement_alarms,
    detect_wall_thickness_jumps,
)


def row(s, wall, status="measured", source="", **extra):
    item = {
        "cumulative_length": float(s),
        "wall_thickness": float(wall),
        "measurement_status": status,
        "station_source": source,
    }
    item.update(extra)
    return item


class WallJumpTests(unittest.TestCase):
    def test_h0a2z3_shaped_drop_is_detected_once(self):
        rows = [row(i, 1.2439) for i in range(0, 6)] + [row(i, 0.9000) for i in range(6, 12)]
        alarms = detect_wall_thickness_jumps(rows)
        self.assertEqual(len(alarms), 1)
        alarm = alarms[0]
        self.assertEqual(alarm["code"], CODE_WALL_JUMP)
        self.assertEqual(alarm["category"], "wall_thickness")
        self.assertTrue(alarm["requires_review"])
        ev = alarm["evidence"]
        self.assertEqual(ev["from_s_mm"], 5.0)
        self.assertEqual(ev["to_s_mm"], 6.0)
        self.assertAlmostEqual(ev["delta_mm"], -0.3439, places=6)
        self.assertGreater(ev["abs_delta_mm"], WALL_JUMP_THRESHOLD_MM)
        self.assertIn("1.2439 mm", alarm["reason"])
        self.assertIn("0.9000 mm", alarm["reason"])
        self.assertIn("中途突变", alarm["reason"])

    def test_normal_smooth_taper_does_not_alarm(self):
        # 24TK_1442-1-like smooth slope: about 0.0072 mm per station.
        rows = [row(i, 0.94 + 0.0072 * i) for i in range(30)]
        self.assertEqual(detect_wall_thickness_jumps(rows), [])

    def test_threshold_is_inclusive_at_0_minus_05(self):
        hit = detect_wall_thickness_jumps([row(0, 2.0), row(1, 1.95)])
        miss = detect_wall_thickness_jumps([row(0, 2.0), row(1, 1.95001)])
        self.assertEqual(len(hit), 1)
        self.assertEqual(miss, [])

    def test_upward_jump_is_also_an_alarm(self):
        alarms = detect_wall_thickness_jumps([row(0, 1.0), row(1, 1.08)])
        self.assertEqual(len(alarms), 1)
        self.assertAlmostEqual(alarms[0]["evidence"]["delta_mm"], 0.08)

    def test_extrapolated_interpolated_and_straight_fill_are_ignored(self):
        rows = [
            row(0, 2.0),
            row(1, 1.0, status="extrapolated"),
            row(2, 2.0),
            row(3, 3.0, status="straight_fill"),
            row(4, 2.0),
            row(5, 9.0, status="measured", source="interpolated"),
            row(6, 2.0),
            row(7, 8.0, status="interpolated"),
            row(8, 2.0),
        ]
        self.assertEqual(detect_wall_thickness_jumps(rows), [])

    def test_jump_between_measured_stations_survives_an_interpolated_row(self):
        rows = [row(0, 1.2), row(1, 1.1, status="interpolated"), row(2, 0.8)]
        alarms = detect_wall_thickness_jumps(rows)
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["evidence"]["station_gap_mm"], 2.0)

    def test_needs_review_measured_station_still_participates(self):
        rows = [row(0, 1.2), row(1, 0.9, status="needs_review")]
        self.assertEqual(len(detect_wall_thickness_jumps(rows)), 1)

    def test_empty_or_missing_sections_are_safe(self):
        self.assertEqual(detect_wall_thickness_jumps(None), [])
        self.assertEqual(detect_wall_thickness_jumps([]), [])


def fake_end_diagnostics(small_angle=None, large_angle=None, small_patches=None):
    ends = {}
    for side, angle, patches in (
        ("small", small_angle, small_patches),
        ("large", large_angle, []),
    ):
        label = "小径端" if side == "small" else "大径端"
        if angle is not None:
            ends[side] = {
                "side": side,
                "label": label,
                "standard_face": {
                    "axial_mm": 0.0 if side == "small" else 632.0,
                    "wires": 2,
                    "area_mm2": 157.59 if side == "small" else 251.11,
                    "normal": [1.0, 0.0, 0.0],
                },
                "angle_to_axis_deg": angle,
                "planar_patches_near_end": [],
                "issue_code": CODE_B_END_FACE_TILT if angle > B_END_FACE_TILT_LIMIT_DEG else None,
            }
        else:
            ends[side] = {
                "side": side,
                "label": label,
                "standard_face": None,
                "angle_to_axis_deg": None,
                "planar_patches_near_end": patches or [],
                "issue_code": CODE_B_END_FACE_NONSTANDARD,
            }
    return {
        "axis": [1.0, 0.0, 0.0],
        "axial_range_mm": [0.0, 632.0],
        "tilt_limit_deg": 2.0,
        "ends": ends,
        "issues": [],
    }


class EndFaceAlarmTests(unittest.TestCase):
    def test_tilt_over_limit_reports_side_angle_and_reason(self):
        diag = fake_end_diagnostics(small_angle=0.0, large_angle=6.133)
        alarms = alarms_from_end_face_diagnostics(diag)
        self.assertEqual(len(alarms), 1)
        alarm = alarms[0]
        self.assertEqual(alarm["code"], CODE_B_END_FACE_TILT)
        self.assertEqual(alarm["side"], "large")
        self.assertEqual(alarm["side_label"], "大径端")
        self.assertIn("6.133°", alarm["reason"])
        self.assertIn("2.0°", alarm["reason"])
        self.assertIn("固定X", alarm["reason"])

    def test_composite_end_reports_patch_count_and_single_wire_reason(self):
        patches = [
            {"axial_mm": 0.2142, "wires": 1, "area_mm2": 244.62, "normal": [1, 0, 0]},
            {"axial_mm": 0.2142, "wires": 1, "area_mm2": 69.61, "normal": [-1, 0, 0]},
        ]
        diag = fake_end_diagnostics(small_angle=None, large_angle=0.0, small_patches=patches)
        alarms = alarms_from_end_face_diagnostics(diag)
        self.assertEqual(len(alarms), 1)
        alarm = alarms[0]
        self.assertEqual(alarm["code"], CODE_B_END_FACE_NONSTANDARD)
        self.assertEqual(alarm["side"], "small")
        self.assertIn("小径端", alarm["title"])
        self.assertIn("2 个平面面片", alarm["reason"])
        self.assertIn("单wire", alarm["reason"])
        self.assertIn("共面", alarm["reason"])

    def test_both_ends_can_alarm_and_tilt_limit_is_strict(self):
        diag = fake_end_diagnostics(small_angle=None, large_angle=None)
        self.assertEqual(len(alarms_from_end_face_diagnostics(diag)), 2)
        at_limit = fake_end_diagnostics(small_angle=2.0, large_angle=2.0001)
        alarms = alarms_from_end_face_diagnostics(at_limit)
        self.assertEqual([a["side"] for a in alarms], ["large"])


class AttachTests(unittest.TestCase):
    def _payload(self, algorithm="A", diag=None):
        payload = {
            "algorithm": algorithm,
            "analysis_quality": {"warnings": [], "requires_review": False, "engine": "test"},
            "sections_full": [row(0, 1.2439), row(1, 0.9000)],
        }
        if diag is not None:
            payload["analysis_quality"]["end_face_diagnostics"] = diag
        return payload

    def test_a_gets_wall_alarm_but_never_end_face_alarm(self):
        diag = fake_end_diagnostics(small_angle=None, large_angle=6.133)
        out = attach_measurement_alarms(self._payload("A", diag))
        codes = [a["code"] for a in out["analysis_quality"]["alarms"]]
        self.assertEqual(codes, [CODE_WALL_JUMP])
        self.assertTrue(out["analysis_quality"]["requires_review"])
        self.assertEqual(len(out["analysis_quality"]["warnings"]), 1)
        self.assertIn("实测壁厚中途突变", out["analysis_quality"]["warnings"][0])

    def test_b_gets_both_families(self):
        diag = fake_end_diagnostics(small_angle=0.0, large_angle=6.133)
        out = attach_measurement_alarms(self._payload("B", diag))
        codes = [a["code"] for a in out["analysis_quality"]["alarms"]]
        self.assertEqual(codes, [CODE_B_END_FACE_TILT, CODE_WALL_JUMP])
        self.assertEqual(len(out["analysis_quality"]["warnings"]), 2)

    def test_attach_is_idempotent(self):
        diag = fake_end_diagnostics(small_angle=None, large_angle=0.0, small_patches=[])
        payload = self._payload("B", diag)
        attach_measurement_alarms(payload)
        once = copy.deepcopy(payload["analysis_quality"])
        attach_measurement_alarms(payload)
        twice = payload["analysis_quality"]
        self.assertEqual(len(once["alarms"]), 2)
        self.assertEqual(once["alarms"], twice["alarms"])
        self.assertEqual(once["warnings"], twice["warnings"])

    def test_smooth_result_gets_no_alarm_and_keeps_existing_warnings(self):
        payload = {
            "algorithm": "C",
            "analysis_quality": {"warnings": ["既有提醒"], "requires_review": False},
            "sections_full": [row(0, 2.0), row(1, 2.002)],
        }
        before = copy.deepcopy(payload)
        out = attach_measurement_alarms(payload)
        self.assertEqual(out["analysis_quality"]["alarms"], [])
        self.assertEqual(out["analysis_quality"]["warnings"], before["analysis_quality"]["warnings"])
        self.assertFalse(out["analysis_quality"]["requires_review"])

    def test_error_payload_untouched(self):
        payload = {"error": "boom"}
        self.assertIs(attach_measurement_alarms(payload), payload)


class CoverageGateTests(unittest.TestCase):
    def test_tilted_end_reference_run_may_skip_strict_coverage_gate(self):
        import numpy as np
        from core.pp.tube.fixed_x_engine import validate_fixed_x_coverage

        xs = np.arange(100.0, 0.0, -1.0)
        mask = np.ones(len(xs), dtype=bool)
        mask[:5] = False  # first valid station is 5 mm inside the X extreme
        with self.assertRaises(ValueError):
            validate_fixed_x_coverage(xs, mask)
        coverage, missing_large, missing_small = validate_fixed_x_coverage(
            xs, mask, allow_end_face_degraded=True
        )
        self.assertAlmostEqual(missing_large, 5.0)
        self.assertAlmostEqual(missing_small, 0.0)
        self.assertAlmostEqual(coverage, 0.95)

    def test_degraded_mode_still_requires_enough_valid_stations(self):
        import numpy as np
        from core.pp.tube.fixed_x_engine import validate_fixed_x_coverage

        xs = np.arange(10.0, 0.0, -1.0)
        mask = np.zeros(len(xs), dtype=bool)
        mask[:5] = True
        with self.assertRaises(ValueError):
            validate_fixed_x_coverage(xs, mask, allow_end_face_degraded=True)

    def test_degraded_mode_still_rejects_poor_coverage_geometry(self):
        import numpy as np
        from core.pp.tube.fixed_x_engine import validate_fixed_x_coverage

        xs = np.arange(100.0, 0.0, -1.0)
        mask = np.zeros(len(xs), dtype=bool)
        mask[:84] = True  # 84% coverage, like the synthetic 45-degree elbow
        with self.assertRaises(ValueError) as ctx:
            validate_fixed_x_coverage(xs, mask, allow_end_face_degraded=True)
        self.assertIn("算法 A 或 C", str(ctx.exception))


class ManualWallConfirmationClearTests(unittest.TestCase):
    def test_confirm_wall_clears_wall_jump_alarm_and_resets_review(self):
        from core.pp.tube.measurement_alarms import sync_wall_jump_alarms_with_manual_confirmation

        payload = {
            "algorithm": "A",
            "analysis_quality": {"warnings": ["既有提示"], "requires_review": False},
            "sections_full": [row(0, 1.2439), row(1, 0.9000)],
        }
        attach_measurement_alarms(payload)
        self.assertEqual(len(payload["analysis_quality"]["alarms"]), 1)
        self.assertTrue(payload["analysis_quality"]["requires_review"])

        payload["qa"] = {
            "wall_thickness": {
                "values": {"T1": 1.2, "TL1": 100.0},
                "confirmed_at": "2026-12-29T15:30:00",
            }
        }
        sync_wall_jump_alarms_with_manual_confirmation(payload)
        self.assertEqual(payload["analysis_quality"]["alarms"], [])
        self.assertEqual(payload["analysis_quality"]["warnings"], ["既有提示"])
        self.assertFalse(payload["analysis_quality"]["requires_review"])
        self.assertTrue(payload["analysis_quality"]["wall_jump_resolved_by_manual_confirm"])

    def test_preserves_b_end_face_alarm_when_clearing_wall_jump(self):
        from core.pp.tube.measurement_alarms import sync_wall_jump_alarms_with_manual_confirmation

        diag = fake_end_diagnostics(small_angle=0.0, large_angle=6.133)
        payload = {
            "algorithm": "B",
            "analysis_quality": {"warnings": [], "requires_review": False, "end_face_diagnostics": diag},
            "sections_full": [row(0, 1.2439), row(1, 0.9000)],
            "qa": {"wall_thickness": {"values": {"T1": 1.2, "TL1": 100.0}}},
        }
        attach_measurement_alarms(payload)
        sync_wall_jump_alarms_with_manual_confirmation(payload)
        codes = [a["code"] for a in payload["analysis_quality"]["alarms"]]
        self.assertEqual(codes, [CODE_B_END_FACE_TILT])
        self.assertTrue(payload["analysis_quality"]["requires_review"])
        self.assertEqual(len(payload["analysis_quality"]["warnings"]), 1)
        self.assertIn("端面倾斜", payload["analysis_quality"]["warnings"][0])

    def test_legacy_manual_segments_also_suppress_wall_jump_alarm(self):
        from core.pp.tube.measurement_alarms import sync_wall_jump_alarms_with_manual_confirmation

        payload = {
            "algorithm": "C",
            "analysis_quality": {"warnings": [], "requires_review": False},
            "sections_full": [row(0, 1.2), row(1, 0.85)],
            "manual_segments": {"segments": [{"length": 100, "thickness": 1.2}]},
        }
        attach_measurement_alarms(payload)
        sync_wall_jump_alarms_with_manual_confirmation(payload)
        self.assertEqual(payload["analysis_quality"]["alarms"], [])
        self.assertEqual(payload["analysis_quality"]["warnings"], [])
        self.assertFalse(payload["analysis_quality"]["requires_review"])


if __name__ == "__main__":
    unittest.main()
