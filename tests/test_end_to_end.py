"""End-to-end integration tests for RelayWorkbench, CLI, and HTTP JSON API."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query import cli  # noqa: E402
from relay_contact_query.relay_workflow import RelayWorkbench  # noqa: E402
from relay_contact_query.server import create_server  # noqa: E402


class TestEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "e2e.sqlite"
        self.export_dir = Path(self.tmpdir.name) / "exports"
        self.wb = RelayWorkbench(db_path=self.db_path, export_dir=self.export_dir)
        self.server, _ = create_server(host="127.0.0.1", port=0, workbench=self.wb)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.wb.close()
        self.tmpdir.cleanup()

    def _http_json(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_http_health_routes_and_full_rewrite_flow(self) -> None:
        status, health = self._http_json("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["journal_mode"].lower(), "wal")

        status, routes = self._http_json("GET", "/routes")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(routes["routes"]), 10)

        status, rw = self._http_json(
            "POST",
            "/api/relay/rewrite",
            {"query": "\ufeff银氧化锡\u200b 30A 感性直流 1NO1NC 24VDC"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(rw["alignment"]["valid"])
        self.assertEqual(rw["spec"]["alloy_grade"], "AgSnO2")
        self.assertTrue(rw["guard_verdict"]["allowed"])
        self.assertFalse(rw["calibration"]["is_ood"])
        self.assertEqual(rw["effective_alloy"], "AgSnO2")

    def test_http_guard_blocks_soft_silver_and_rejects_ood(self) -> None:
        status, guard_res = self._http_json(
            "POST",
            "/api/relay/guard",
            {"query": "纯银 10A 直流电机启停 48VDC"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(guard_res["verdict"]["allowed"])
        self.assertEqual(guard_res["verdict"]["recommended_alloy"], "AgSnO2")

        status, ood_res = self._http_json(
            "POST",
            "/api/relay/rewrite",
            {"query": "304不锈钢门锁合页 厨房水龙头硅胶垫圈"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(ood_res["calibration"]["is_ood"])
        self.assertEqual(ood_res["effective_alloy"], "REJECTED_OOD")

    def test_http_rollout_publish_stale_conflict_and_rollback(self) -> None:
        status, state_before = self._http_json("GET", "/api/arc-dict/state")
        self.assertEqual(status, 200)
        v1 = state_before["state"]["active_version"]

        status, pub = self._http_json(
            "POST",
            "/api/arc-dict/publish",
            {
                "expected_version": v1,
                "edition_label": "v2-rohs",
                "payload": {
                    "rohs_cadmium_strict": True,
                    "edges": [{"src": "银氧化锡", "dst": "AgSnO2", "weight": 0.99}],
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(pub["new_version"], v1 + 1)

        # Stale version conflict must return 409
        status, conflict = self._http_json(
            "POST",
            "/api/arc-dict/publish",
            {
                "expected_version": v1,
                "payload": {"edges": [{"src": "银锡", "dst": "AgSnO2", "weight": 0.95}]},
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["code"], "STALE_VERSION_CONFLICT")

        status, rb = self._http_json(
            "POST",
            "/api/arc-dict/rollback",
            {"target_version": v1, "expected_version": pub["new_version"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(rb["new_version"], pub["new_version"] + 1)

        status, chain = self._http_json("GET", "/api/audit/chain")
        self.assertEqual(status, 200)
        self.assertTrue(chain["verification"]["valid"])

    def test_http_invalid_requests_return_400_json(self) -> None:
        status, err1 = self._http_json("POST", "/api/relay/rewrite", {"query": "   "})
        self.assertEqual(status, 400)
        self.assertEqual(err1["code"], "INVALID_REQUEST")

        status, err2 = self._http_json("POST", "/api/relay/eval", {"cases": "bad", "k": 3})
        self.assertEqual(status, 400)
        self.assertEqual(err2["code"], "INVALID_REQUEST")

        status, err3 = self._http_json("POST", "/api/arc-dict/publish", {"expected_version": "1", "payload": {}})
        self.assertEqual(status, 400)
        self.assertEqual(err3["code"], "INVALID_REQUEST")

    def test_cli_demo_and_degraded_modes_succeed(self) -> None:
        demo_res = self.wb.run_demo()
        self.assertTrue(demo_res["cache_hit_check"]["rewrite_cache_hit"])
        self.assertTrue(demo_res["audit_chain"]["valid"])

        degraded_res = self.wb.run_degraded_demo()
        self.assertTrue(degraded_res["decimal_parity_extreme_logits"]["within_tolerance"])
        self.assertFalse(degraded_res["overlapping_window_conflict"]["valid"])
        self.assertTrue(degraded_res["stale_version_rejected"])
        self.assertTrue(degraded_res["atomic_export"]["exported"])
        self.assertTrue(degraded_res["audit_chain"]["valid"])

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["demo"]), 0)
            self.assertEqual(cli.main(["degraded"]), 0)
