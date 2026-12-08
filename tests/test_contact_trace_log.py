"""Unit tests for contact_trace_log."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.contact_trace_log import (  # noqa: E402
    ContactTraceLogService,
    GENESIS_HASH,
    TraceLogError,
)
from relay_contact_query.relay_wal_db import RelayWalDatabase  # noqa: E402


class TestContactTraceLog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = RelayWalDatabase(Path(self.tmpdir.name) / "trace.sqlite")
        self.trace = ContactTraceLogService(self.db, initial_config_hash="cfg-1")

    def tearDown(self) -> None:
        self.db.close()
        self.tmpdir.cleanup()

    def test_hash_chain_links_from_genesis_and_verifies(self) -> None:
        e1 = self.trace.append_event("REWRITE", "cfg-1", {"query": "银氧化锡 30A"})
        e2 = self.trace.append_event("GUARD_BLOCK", "cfg-1", {"alloy": "Ag"})
        self.assertEqual(e1.seq, 1)
        self.assertEqual(e1.prev_hash, GENESIS_HASH)
        self.assertEqual(e2.seq, 2)
        self.assertEqual(e2.prev_hash, e1.entry_hash)

        check = self.trace.verify_chain()
        self.assertTrue(check.valid)
        self.assertEqual(check.total_entries, 2)
        self.assertEqual(check.head_hash, e2.entry_hash)

    def test_tampered_payload_detected_by_chain_verification(self) -> None:
        self.trace.append_event("REWRITE", "cfg-1", {"alloy": "AgSnO2"})
        self.trace.append_event("PUBLISH", "cfg-2", {"version": 2})

        with self.db.immediate_transaction() as conn:
            conn.execute(
                "UPDATE audit_trace SET payload_json = ? WHERE seq = 1",
                ('{"alloy":"Ag"}',),
            )
        check = self.trace.verify_chain()
        self.assertFalse(check.valid)
        self.assertEqual(check.broken_seq, 1)
        self.assertIn("ENTRY_HASH_TAMPERED", check.reason)

    def test_atomic_json_export_fsync_and_replace(self) -> None:
        self.trace.append_event("REWRITE", "cfg-1", {"query": "AgW 50A"})
        export_file = Path(self.tmpdir.name) / "exports" / "audit.json"
        receipt = self.trace.export_atomic_json(export_file)
        self.assertTrue(receipt.exported)
        self.assertTrue(receipt.chain_valid)
        self.assertEqual(receipt.entry_count, 1)
        loaded = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertEqual(loaded["verification"]["valid"], True)
        self.assertEqual(len(loaded["entries"]), 1)

    def test_unwritable_parent_file_fallback_triggers_gracefully(self) -> None:
        self.trace.append_event("REWRITE", "cfg-1", {"query": "AgNi 15A"})
        blocker = Path(self.tmpdir.name) / "blocker_file"
        blocker.write_text("not a directory", encoding="utf-8")
        bad_dest = blocker / "nested.json"

        receipt = self.trace.export_atomic_json(bad_dest, raise_on_error=False)
        self.assertFalse(receipt.exported)
        self.assertEqual(receipt.error_code, "ATOMIC_EXPORT_IO_ERROR")

        with self.assertRaises(TraceLogError):
            self.trace.export_atomic_json(bad_dest, raise_on_error=True)

    def test_summary_cache_hit_and_invalidation(self) -> None:
        self.trace.append_event("REWRITE", "cfg-1", {"query": "AgSnO2"})
        s1 = self.trace.get_cached_summary("cfg-1")
        s2 = self.trace.get_cached_summary("cfg-1")
        self.assertFalse(s1["cache_hit"])
        self.assertTrue(s2["cache_hit"])
        self.trace.invalidate_cache("cfg-2")
        s3 = self.trace.get_cached_summary("cfg-2")
        self.assertFalse(s3["cache_hit"])

    def test_empty_chain_verifies_cleanly(self) -> None:
        check = self.trace.verify_chain()
        self.assertTrue(check.valid)
        self.assertEqual(check.total_entries, 0)
        self.assertEqual(check.reason, "EMPTY_CHAIN")
