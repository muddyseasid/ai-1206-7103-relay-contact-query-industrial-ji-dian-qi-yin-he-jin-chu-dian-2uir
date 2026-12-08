"""Unit tests for arc_current_norm."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.arc_current_norm import (  # noqa: E402
    ArcCurrentNormService,
    ArcNormalizationError,
)
from relay_contact_query.contact_query_parser import ContactQueryParserService  # noqa: E402


class TestArcCurrentNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = ContactQueryParserService()
        self.norm = ArcCurrentNormService()

    def test_chinese_slang_dc_inductive_normalization(self) -> None:
        spec = self.norm.normalize("银氧化锡 30A 感性直流 1NO1NC 24VDC")
        self.assertEqual(spec.alloy_grade, "AgSnO2")
        self.assertEqual(spec.contact_form, "1NO1NC")
        self.assertEqual(spec.rated_current_a, 30.0)
        self.assertEqual(spec.rated_voltage_v, 24.0)
        self.assertEqual(spec.current_type, "DC")
        self.assertEqual(spec.utilization_category, "DC-13")
        self.assertTrue(spec.is_inductive)
        self.assertGreater(spec.arc_energy_limit_mj, 0.0)

    def test_parsed_query_input_and_agni_subspec(self) -> None:
        parsed = self.parser.parse("\ufeffＡｇ\u200bＮｉ１０　１ＮＯ１ＮＣ　24VDC 15A 感性直流")
        spec = self.norm.normalize(parsed)
        self.assertEqual(spec.alloy_grade, "AgNi")
        self.assertEqual(spec.alloy_subspec, "AgNi10")
        self.assertEqual(spec.utilization_category, "DC-13")
        self.assertEqual(spec.rated_current_a, 15.0)

    def test_double_break_reduces_arc_energy_limit(self) -> None:
        single_break = self.norm.normalize("耐弧钨银 40A 48VDC 感性直流")
        double_break = self.norm.normalize("耐弧钨银 40A 48VDC 感性直流 双断点")
        self.assertFalse(single_break.is_double_break)
        self.assertTrue(double_break.is_double_break)
        self.assertLess(double_break.arc_energy_limit_mj, single_break.arc_energy_limit_mj)

    def test_milliamp_and_kilovolt_unit_scaling(self) -> None:
        spec = self.norm.normalize("细晶银镍 500mA 1.2kV AC-15 2C")
        self.assertEqual(spec.alloy_grade, "AgNi")
        self.assertAlmostEqual(spec.rated_current_a or 0.0, 0.5)
        self.assertAlmostEqual(spec.rated_voltage_v or 0.0, 1200.0)
        self.assertEqual(spec.utilization_category, "AC-15")
        self.assertEqual(spec.contact_form, "2C")

    def test_cadmium_bearing_alloy_emits_diagnostic(self) -> None:
        spec = self.norm.normalize("镉银 20A 220VAC 电机启停")
        self.assertEqual(spec.alloy_grade, "AgCdO")
        self.assertEqual(spec.utilization_category, "AC-3")
        self.assertTrue(spec.is_motor_duty)
        self.assertIn("CADMIUM_RESTRICTION_NOTE", spec.diagnostics)

    def test_negative_or_out_of_range_current_flagged(self) -> None:
        spec = self.norm.normalize("纯银 -12A 24VDC")
        self.assertIsNone(spec.rated_current_a)
        self.assertIn("OUT_OF_RANGE_CURRENT", spec.diagnostics)

    def test_empty_query_raises_error(self) -> None:
        with self.assertRaises(ArcNormalizationError):
            self.norm.normalize("   ")
