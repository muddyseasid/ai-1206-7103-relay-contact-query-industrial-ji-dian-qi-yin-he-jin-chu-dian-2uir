"""Unit tests for arc_dict_rollout."""

import sys
from pathlib import Path
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.arc_dict_rollout import (  # noqa: E402
    ArcDictRolloutService,
    RolloutValidationError,
    StaleVersionError,
)
from relay_contact_query.contact_trace_log import ContactTraceLogService  # noqa: E402
from relay_contact_query.inductive_load_guard import InductiveLoadGuardService  # noqa: E402
from relay_contact_query.relay_wal_db import RelayWalDatabase  # noqa: E402
from relay_contact_query.silver_syn_graph import SilverSynGraphService  # noqa: E402


class TestArcDictRollout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "rollout.sqlite"
        self.db = RelayWalDatabase(self.db_path)
        self.syn = SilverSynGraphService()
        self.guard = InductiveLoadGuardService()
        self.trace = ContactTraceLogService(self.db)
        self.rollout = ArcDictRolloutService(self.db, self.syn, self.guard, self.trace)
        self.seed_payload = {
            "edition_label": "seed-v1",
            "edges": [{"src": "银氧化锡", "dst": "AgSnO2", "weight": 0.98}],
            "policy_windows": [
                {
                    "policy_id": "w1",
                    "scope": "DC-13",
                    "start_utc": "2026-01-01T00:00:00Z",
                    "end_utc": "2027-01-01T00:00:00Z",
                    "blocked_alloys": ["Ag", "AgNi"],
                    "min_current_a": 10.0,
                    "recommended_alloy": "AgSnO2",
                }
            ],
        }
        self.rollout.seed_initial_edition(self.seed_payload, edition_label="seed-v1")

    def tearDown(self) -> None:
        self.db.close()
        self.tmpdir.cleanup()

    def test_stale_version_rejected_and_cache_invalidated(self) -> None:
        # Warm caches in all 3 downstream modules
        self.syn.search_rewrites("银氧化锡", self.seed_payload["edges"])
        self.guard.compile_windows(self.seed_payload["policy_windows"])
        self.trace.get_cached_summary()
        self.assertGreater(self.syn.cache_stats["rewrite_cache_size"], 0)
        self.assertGreater(self.guard.cache_stats["window_cache_size"], 0)
        self.assertGreater(self.trace.cache_stats["summary_cache_size"], 0)

        v2_payload = {
            "edition_label": "v2",
            "edges": [{"src": "银氧化锡", "dst": "AgSnO2", "weight": 0.99}],
            "policy_windows": self.seed_payload["policy_windows"],
        }
        res = self.rollout.publish_edition(v2_payload, expected_version=1, edition_label="v2")
        self.assertEqual(res.new_version, 2)
        self.assertEqual(len(res.invalidated_modules), 3)
        self.assertEqual(self.syn.cache_stats["rewrite_cache_size"], 0)
        self.assertEqual(self.guard.cache_stats["window_cache_size"], 0)
        self.assertEqual(self.trace.cache_stats["summary_cache_size"], 0)
        self.assertEqual(self.syn.active_config_hash, res.new_config_hash)
        self.assertEqual(self.guard.active_config_hash, res.new_config_hash)
        self.assertEqual(self.trace.active_config_hash, res.new_config_hash)

        # Stale commit still claiming expected_version=1 must be rejected
        with self.assertRaises(StaleVersionError) as ctx:
            self.rollout.publish_edition(v2_payload, expected_version=1, edition_label="stale-write")
        self.assertEqual(ctx.exception.active_version, 2)

    def test_rollback_creates_monotonic_new_version_and_restores_hash(self) -> None:
        v1_state = self.rollout.get_state()
        v2_payload = {
            "edition_label": "v2",
            "edges": [{"src": "银锡", "dst": "AgSnO2", "weight": 0.97}],
            "policy_windows": self.seed_payload["policy_windows"],
        }
        pub = self.rollout.publish_edition(v2_payload, expected_version=1, edition_label="v2")
        rb = self.rollout.rollback_edition(target_version=1, expected_version=pub.new_version)
        self.assertEqual(rb.new_version, 3)
        self.assertEqual(rb.new_config_hash, v1_state.config_hash)
        editions = self.rollout.list_editions()
        self.assertEqual([e.version for e in editions], [1, 2, 3])

    def test_overlapping_policy_window_rejected_before_commit(self) -> None:
        bad_payload = {
            "edition_label": "overlap",
            "edges": [{"src": "银氧化锡", "dst": "AgSnO2", "weight": 0.98}],
            "policy_windows": [
                {
                    "policy_id": "w1",
                    "scope": "DC-13",
                    "start_utc": "2026-01-01T00:00:00Z",
                    "end_utc": "2026-08-01T00:00:00Z",
                    "blocked_alloys": ["Ag"],
                },
                {
                    "policy_id": "w2",
                    "scope": "DC-13",
                    "start_utc": "2026-06-01T00:00:00Z",
                    "end_utc": "2026-10-01T00:00:00Z",
                    "blocked_alloys": ["AgNi"],
                },
            ],
        }
        with self.assertRaises(RolloutValidationError):
            self.rollout.publish_edition(bad_payload, expected_version=1)
        self.assertEqual(self.rollout.get_state().active_version, 1)

    def test_wal_journal_mode_enabled_for_disk_db(self) -> None:
        self.assertEqual(self.db.journal_mode().lower(), "wal")

    def test_stale_rollback_rejected(self) -> None:
        v2_payload = {
            "edition_label": "v2",
            "edges": [{"src": "银锡", "dst": "AgSnO2", "weight": 0.97}],
        }
        self.rollout.publish_edition(v2_payload, expected_version=1)
        with self.assertRaises(StaleVersionError):
            self.rollout.rollback_edition(target_version=1, expected_version=1)

    def test_missing_target_version_rejected(self) -> None:
        with self.assertRaises(RolloutValidationError):
            self.rollout.rollback_edition(target_version=99, expected_version=1)
