"""Unit tests for relay_prob_cal."""

import math
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.relay_prob_cal import (  # noqa: E402
    CalibrationError,
    RelayProbCalService,
)


class TestRelayProbCal(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = RelayProbCalService()
        self.cands = ("AgSnO2", "AgCdO", "AgNi", "AgW", "Ag")

    def test_extreme_logits_decimal_parity_and_ood_rejection(self) -> None:
        extreme_pos = [-498.0, -499.0, -500.0, 500.0, -495.0]
        parity_pos = self.cal.verify_decimal_parity(extreme_pos, temperature=1.35, tolerance=1e-6)
        self.assertTrue(parity_pos.within_tolerance)
        self.assertLess(parity_pos.max_rel_error, 1e-6)

        extreme_neg = [-500.0, -501.0, -502.5, -505.0, -520.0]
        parity_neg = self.cal.verify_decimal_parity(extreme_neg, temperature=1.0, tolerance=1e-6)
        self.assertTrue(parity_neg.within_tolerance)
        probs = self.cal.temperature_softmax(extreme_neg, temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

        ood_pred = self.cal.calibrate_and_gate(
            logits=[0.15, 0.10, -0.05, 0.08, -0.12],
            candidates=self.cands,
            temperature=1.35,
            free_energy_threshold=-3.0,
            min_confidence=0.42,
            query_text="304不锈钢门锁合页 厨房水龙头硅胶垫圈",
        )
        self.assertTrue(ood_pred.is_ood)
        self.assertEqual(ood_pred.rejection_reason, "OOD_HIGH_FREE_ENERGY")

    def test_in_distribution_relay_query_accepted(self) -> None:
        pred = self.cal.calibrate_and_gate(
            logits=[6.4, 2.1, -1.2, 1.8, -4.5],
            candidates=self.cands,
            temperature=1.35,
            free_energy_threshold=-3.0,
            min_confidence=0.42,
            query_text="银氧化锡 30A 感性直流",
        )
        self.assertFalse(pred.is_ood)
        self.assertEqual(pred.top_candidate, "AgSnO2")
        self.assertGreater(pred.top_confidence, 0.9)

    def test_temperature_fitting_reduces_nll_and_ece(self) -> None:
        # Overconfident uncalibrated logits -> T > 1 reduces NLL and ECE
        logits_batch = [
            [8.0, 2.0, 0.0],
            [7.5, 5.5, 0.0],
            [0.5, 6.0, 4.5],
            [6.0, 5.0, 1.0],
            [1.0, 0.5, 5.5],
            [4.5, 3.8, 0.2],
        ]
        labels = [0, 1, 2, 0, 2, 1]
        fit = self.cal.fit_temperature(logits_batch, labels)
        self.assertGreater(fit.optimal_temperature, 1.0)
        self.assertLessEqual(fit.nll_after, fit.nll_before)
        self.assertLessEqual(fit.ece_after, fit.ece_before)

    def test_shift_invariance_of_temperature_softmax(self) -> None:
        base = [3.2, 1.4, -0.8, 2.1, -1.5]
        shifted = [x + 400.0 for x in base]
        p1 = self.cal.temperature_softmax(base, temperature=1.4)
        p2 = self.cal.temperature_softmax(shifted, temperature=1.4)
        for a, b in zip(p1, p2):
            self.assertAlmostEqual(a, b, places=10)

    def test_non_finite_logits_rejected(self) -> None:
        with self.assertRaises(CalibrationError):
            self.cal.stable_logsumexp([1.0, float("nan"), 2.0])
        with self.assertRaises(CalibrationError):
            self.cal.temperature_softmax([1.0, float("inf")])

    def test_invalid_temperature_and_empty_logits_rejected(self) -> None:
        with self.assertRaises(CalibrationError):
            self.cal.temperature_softmax([1.0, 2.0], temperature=0.0)
        with self.assertRaises(CalibrationError):
            self.cal.stable_logsumexp([])

    def test_helmholtz_free_energy_monotone_with_logit_scale(self) -> None:
        weak_fe = self.cal.helmholtz_free_energy([0.1, 0.0, -0.1], temperature=1.2)
        strong_fe = self.cal.helmholtz_free_energy([6.0, 1.0, -1.0], temperature=1.2)
        self.assertGreater(weak_fe, strong_fe)
