"""Unit tests for silver_syn_graph."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.silver_syn_graph import (  # noqa: E402
    SilverSynGraphService,
    SynonymGraphError,
)


class TestSilverSynGraph(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = SilverSynGraphService(initial_config_hash="cfg-v1")
        self.cyclic_edges = [
            {"src": "银氧化锡", "dst": "氧化锡银", "weight": 0.94, "tag": "alias"},
            {"src": "氧化锡银", "dst": "银氧化锡", "weight": 0.91, "tag": "alias"},
            {"src": "银氧化锡", "dst": "AgSnO2", "weight": 0.98, "tag": "canonical"},
            {"src": "AgSnO2", "dst": "DC-13感性直流灭弧", "weight": 0.93, "tag": "duty"},
            {"src": "AgSnO2", "dst": "AgSnO2", "weight": 0.85, "tag": "self_loop"},
        ]

    def test_tarjan_scc_condenses_cycles_and_blocks_ngram_repeat(self) -> None:
        dag = self.graph.build_condensed_dag(
            self.cyclic_edges,
            canonical_nodes=["AgSnO2", "DC-13感性直流灭弧"],
            config_hash="cfg-v1",
        )
        self.assertGreaterEqual(len(dag.detected_cycles), 1)
        self.assertEqual(dag.node_to_rep["银氧化锡"], dag.node_to_rep["氧化锡银"])
        self.assertEqual(len(dag.topological_order), len(set(dag.node_to_rep.values())))
        for edge in dag.edges:
            self.assertNotEqual(edge.src, edge.dst)

        tree = self.graph.search_rewrites(
            "氧化锡银",
            self.cyclic_edges,
            canonical_nodes=["AgSnO2", "DC-13感性直流灭弧"],
            target_load="DC-13",
            config_hash="cfg-v1",
        )
        self.assertGreaterEqual(len(tree.candidates), 1)
        for cand in tree.candidates:
            self.assertTrue(all(part != "" for part in cand.path))
            self.assertEqual(len(cand.path), len(set(cand.path)))

    def test_strict_acyclic_mode_rejects_cycles_with_details(self) -> None:
        with self.assertRaises(SynonymGraphError) as ctx:
            self.graph.build_condensed_dag(self.cyclic_edges, strict_acyclic=True)
        self.assertIn("cycle detected", str(ctx.exception))

    def test_length_normalized_beam_avoids_empty_or_trivial_collapse(self) -> None:
        edges = [
            {"src": "银锡", "dst": "AgSnO2", "weight": 0.96, "tag": "canonical"},
            {"src": "AgSnO2", "dst": "DC-13感性直流灭弧", "weight": 0.95, "tag": "duty"},
            {"src": "DC-13感性直流灭弧", "dst": "双断点桥式分断", "weight": 0.94, "tag": "structure"},
        ]
        tree = self.graph.search_rewrites("银锡", edges, target_load="DC-13", beam_width=3, max_steps=4)
        self.assertTrue(any(len(c.path) >= 2 for c in tree.candidates))
        for cand in tree.candidates:
            self.assertGreaterEqual(len(cand.path), 1)
            self.assertNotEqual(cand.canonical_target, "")

    def test_config_hash_cache_hit_and_invalidation(self) -> None:
        first = self.graph.search_rewrites("银氧化锡", self.cyclic_edges, config_hash="cfg-v1")
        second = self.graph.search_rewrites("银氧化锡", self.cyclic_edges, config_hash="cfg-v1")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        receipt = self.graph.invalidate_cache("cfg-v2")
        self.assertEqual(receipt["active_config_hash"], "cfg-v2")
        self.assertGreaterEqual(receipt["cleared_rewrites"], 1)

        third = self.graph.search_rewrites("银氧化锡", self.cyclic_edges, config_hash="cfg-v2")
        self.assertFalse(third.cache_hit)

    def test_three_node_cycle_condensation_deterministic(self) -> None:
        tri_edges = [
            {"src": "A术语", "dst": "B术语", "weight": 0.8},
            {"src": "B术语", "dst": "C术语", "weight": 0.8},
            {"src": "C术语", "dst": "A术语", "weight": 0.8},
            {"src": "B术语", "dst": "AgW", "weight": 0.95},
        ]
        dag = self.graph.build_condensed_dag(tri_edges, canonical_nodes=["AgW"], config_hash="tri")
        self.assertEqual(len(dag.detected_cycles), 1)
        self.assertEqual(set(dag.detected_cycles[0]), {"A术语", "B术语", "C术语"})

    def test_invalid_edge_weight_rejected(self) -> None:
        with self.assertRaises(SynonymGraphError):
            self.graph.build_condensed_dag([{"src": "A", "dst": "B", "weight": 1.5}])

    def test_empty_seed_term_rejected(self) -> None:
        with self.assertRaises(SynonymGraphError):
            self.graph.search_rewrites("   ", self.cyclic_edges)
