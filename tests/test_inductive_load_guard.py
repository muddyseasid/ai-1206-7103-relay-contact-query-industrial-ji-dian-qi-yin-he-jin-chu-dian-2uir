"""Unit tests for inductive_load_guard."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.arc_current_norm import ArcCurrentNormService  # noqa: E402
from relay_contact_query.inductive_load_guard import (  # noqa: E402
    InductiveGuardError,
    InductiveLoadGuardService,
    parse_utc_timestamp,
)


class TestInductiveLoadGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.norm = ArcCurrentNormService()
        self.guard = InductiveLoadGuardService(initial_config_hash="guard-v1")
        self.policy = {
            "rohs_cadmium_strict": False,
            "alloy_profiles": {
                "AgNi": {"max_dc_inductive_a": 8.0, "max_ac_motor_a": 12.0, "max_arc_energy_mj": 45.0},
                "Ag": {"max_dc_inductive_a": 2.0, "max_ac_motor_a": 3.0, "max_arc_energy_mj": 12.0},
            },
            "policy_windows": [
                {
                    "policy_id": "win-ac3-h1",
                    "scope": "AC-3",
                    "start_utc": "2026-01-01T00:00:00Z",
                    "end_utc": "2026-07-01T00:00:00Z",
                    "blocked_alloys": ["Ag", "AgNi"],
                    "min_current_a": 12.0,
                    "recommended_alloy": "AgSnO2",
                    "reason": "H1 motor rule",
                },
                {
                    "policy_id": "win-ac3-h2",
                    "scope": "AC-3",
                    "start_utc": "2026-07-01T00:00:00Z",
                    "end_utc": "2027-01-01T00:00:00Z",
                    "blocked_alloys": ["Ag", "AgNi"],
                    "min_current_a": 10.0,
                    "recommended_alloy": "AgSnO2",
                    "reason": "H2 motor rule",
                },
            ],
        }

    def test_blocks_soft_silver_on_dc_inductive_duty(self) -> None:
        spec = self.norm.normalize("纯银 10A 直流电机启停 48VDC")
        verdict = self.guard.evaluate(spec, self.policy, eval_time_utc="2026-08-01T00:00:00Z")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.status_code, "BLOCKED_SOFT_SILVER_INDUCTIVE")
        self.assertEqual(verdict.recommended_alloy, "AgSnO2")

    def test_blocks_agni_on_high_dc13_inductive_current(self) -> None:
        spec = self.norm.normalize("AgNi10 1NO1NC 24VDC 15A 感性直流")
        verdict = self.guard.evaluate(spec, self.policy, eval_time_utc="2026-08-01T00:00:00Z")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.status_code, "BLOCKED_AGNI_WELD_RISK")
        self.assertEqual(verdict.recommended_alloy, "AgSnO2")

    def test_allows_agsno2_on_30a_dc13_inductive(self) -> None:
        spec = self.norm.normalize("银氧化锡 30A 感性直流 24VDC")
        verdict = self.guard.evaluate(spec, self.policy, eval_time_utc="2026-08-01T00:00:00Z")
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.status_code, "ALLOWED")

    def test_half_open_window_boundary_and_overlap_detection(self) -> None:
        # Exact boundary 2026-07-01T00:00:00Z must belong ONLY to H2, not H1
        spec = self.norm.normalize("AgNi 10A 380VAC 电机启停")
        verdict = self.guard.evaluate(spec, self.policy, eval_time_utc="2026-07-01T00:00:00Z")
        self.assertEqual(verdict.matched_policy_ids, ("win-ac3-h2",))
        self.assertFalse(verdict.allowed)

        # Adjacent windows [T0, T1) and [T1, T2) must report zero conflicts
        clean_report = self.guard.detect_window_conflicts(self.policy["policy_windows"], config_hash="adj")
        self.assertTrue(clean_report.valid)

        # Overlapping windows (including +08:00 timezone normalization) must be detected
        overlap_windows = [
            {
                "policy_id": "ov-a",
                "scope": "DC-13",
                "start_utc": "2026-05-01T00:00:00+08:00",
                "end_utc": "2026-07-01T00:00:00Z",
                "blocked_alloys": ["Ag"],
                "min_current_a": 5.0,
                "recommended_alloy": "AgSnO2",
            },
            {
                "policy_id": "ov-b",
                "scope": "DC-13",
                "start_utc": "2026-06-15T00:00:00Z",
                "end_utc": "2026-08-01T00:00:00Z",
                "blocked_alloys": ["AgNi"],
                "min_current_a": 8.0,
                "recommended_alloy": "AgW",
            },
        ]
        conflict_report = self.guard.detect_window_conflicts(overlap_windows, config_hash="ov")
        self.assertFalse(conflict_report.valid)
        self.assertEqual(len(conflict_report.conflicts), 1)

    def test_rohs_cadmium_strict_blocks_agcdo(self) -> None:
        strict_policy = {**self.policy, "rohs_cadmium_strict": True}
        spec = self.norm.normalize("银氧化镉 20A 感性直流 24VDC")
        verdict = self.guard.evaluate(spec, strict_policy, config_hash="rohs-strict")
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.status_code, "BLOCKED_ROHS_CADMIUM")

    def test_inverted_half_open_window_raises_error(self) -> None:
        bad_windows = [
            {
                "policy_id": "bad-win",
                "scope": "DC-13",
                "start_utc": "2026-07-01T00:00:00Z",
                "end_utc": "2026-07-01T00:00:00Z",
                "blocked_alloys": ["Ag"],
            }
        ]
        with self.assertRaises(InductiveGuardError):
            self.guard.compile_windows(bad_windows, config_hash="bad")

    def test_utc_timestamp_offset_normalization(self) -> None:
        dt_z = parse_utc_timestamp("2026-06-01T00:00:00Z")
        dt_bj = parse_utc_timestamp("2026-06-01T08:00:00+08:00")
        self.assertEqual(dt_z, dt_bj)
