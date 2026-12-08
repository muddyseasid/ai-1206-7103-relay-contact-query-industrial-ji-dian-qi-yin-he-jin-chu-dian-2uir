"""Unit tests for relay_offline_eval."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.relay_offline_eval import (  # noqa: E402
    OfflineEvalError,
    RelayOfflineEvalService,
)


class TestRelayOfflineEval(unittest.TestCase):
    def setUp(self) -> None:
        self.evaluator = RelayOfflineEvalService()

    def test_empty_positives_and_all_negative_buckets(self) -> None:
        cases = [
            {
                "query_id": "q-good",
                "query": "银氧化锡 30A",
                "ranked_ids": ["AgSnO2-30A", "AgW-40A", "AgNi-10A"],
                "relevant_ids": ["AgSnO2-30A"],
            },
            {
                "query_id": "q-empty-pos",
                "query": "木工自攻螺丝",
                "ranked_ids": ["AgSnO2-30A", "AgNi-10A"],
                "relevant_ids": [],
            },
            {
                "query_id": "q-all-neg",
                "query": "细晶银镍 20A",
                "ranked_ids": ["Ag-2A", "Cu-bar"],
                "relevant_ids": ["AgSnO2-20A"],
            },
        ]
        report = self.evaluator.evaluate_dataset(cases, k=3)
        self.assertEqual(report.status_code, "OK_WITH_DEGRADED_BUCKETS")
        self.assertEqual(report.total_queries, 3)
        self.assertEqual(report.valid_queries, 2)
        self.assertEqual(report.empty_positive_queries, 1)
        self.assertEqual(report.all_negative_buckets, 1)
        self.assertAlmostEqual(report.macro_valid_mrr, 0.5, places=6)
        self.assertAlmostEqual(report.all_queries_zero_fill_mrr, 1.0 / 3.0, places=5)

    def test_empty_dataset_returns_explicit_status(self) -> None:
        report = self.evaluator.evaluate_dataset([], k=3)
        self.assertEqual(report.status_code, "EMPTY_DATASET")
        self.assertEqual(report.total_queries, 0)
        self.assertEqual(report.macro_valid_ndcg_at_k, 0.0)

    def test_empty_candidates_handled_without_zero_division(self) -> None:
        report = self.evaluator.evaluate_dataset(
            [
                {
                    "query_id": "q-no-cand",
                    "query": "纯银 50A",
                    "ranked_ids": [],
                    "relevant_ids": ["AgW-50A"],
                }
            ],
            k=3,
        )
        self.assertEqual(report.empty_candidate_queries, 1)
        self.assertEqual(report.per_query[0].status_code, "EMPTY_CANDIDATES")
        self.assertEqual(report.macro_valid_recall_at_k, 0.0)

    def test_ndcg_mrr_recall_exact_values(self) -> None:
        report = self.evaluator.evaluate_dataset(
            [
                {
                    "query_id": "q1",
                    "query": "耐弧钨银",
                    "ranked_ids": ["A", "B", "C"],
                    "relevant_ids": ["B", "C"],
                }
            ],
            k=3,
        )
        item = report.per_query[0]
        self.assertAlmostEqual(item.mrr, 0.5, places=6)
        self.assertAlmostEqual(item.recall_at_k, 1.0, places=6)
        self.assertGreater(item.ndcg_at_k, 0.65)
        self.assertLess(item.ndcg_at_k, 0.75)

    def test_query_order_permutation_invariance(self) -> None:
        cases = [
            {"query_id": "b", "query": "qB", "ranked_ids": ["x", "y"], "relevant_ids": ["y"]},
            {"query_id": "a", "query": "qA", "ranked_ids": ["p", "q"], "relevant_ids": ["p"]},
            {"query_id": "c", "query": "qC", "ranked_ids": ["m"], "relevant_ids": []},
        ]
        r1 = self.evaluator.evaluate_dataset(cases, k=2)
        r2 = self.evaluator.evaluate_dataset(list(reversed(cases)), k=2)
        self.assertEqual(r1.to_dict(), r2.to_dict())

    def test_invalid_cutoff_k_raises_error(self) -> None:
        with self.assertRaises(OfflineEvalError):
            self.evaluator.evaluate_dataset([], k=0)
