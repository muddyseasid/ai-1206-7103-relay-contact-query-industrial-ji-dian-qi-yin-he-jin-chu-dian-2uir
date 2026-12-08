"""Standard-library ThreadingHTTPServer JSON API for relay_contact_query."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
from urllib.parse import urlparse

from .relay_workflow import (
    ArcNormalizationError,
    CalibrationError,
    InductiveGuardError,
    OfflineEvalError,
    QueryParseError,
    RelayWorkbench,
    RolloutValidationError,
    StaleVersionError,
    SynonymGraphError,
)

ROUTES_INDEX = [
    {"method": "GET", "path": "/healthz", "description": "Service health and active dictionary state"},
    {"method": "GET", "path": "/routes", "description": "Available JSON API endpoints"},
    {"method": "POST", "path": "/api/relay/normalize", "description": "Parse query offsets and normalize electrical specs"},
    {"method": "POST", "path": "/api/relay/rewrite", "description": "Run full rewrite, guard, and calibration workflow"},
    {"method": "POST", "path": "/api/relay/guard", "description": "Evaluate inductive load and UTC half-open window guard"},
    {"method": "GET", "path": "/api/arc-dict/state", "description": "Inspect active arc dictionary edition and history"},
    {"method": "POST", "path": "/api/arc-dict/publish", "description": "Publish new dictionary edition with optimistic lock"},
    {"method": "POST", "path": "/api/arc-dict/rollback", "description": "Rollback dictionary edition with monotonic versioning"},
    {"method": "POST", "path": "/api/relay/eval", "description": "Run offline ranking evaluation metrics"},
    {"method": "GET", "path": "/api/audit/chain", "description": "Verify and inspect SHA-256 audit hash chain"},
]


class _ApiValidationError(ValueError):
    """Raised when an HTTP JSON request body or parameter is malformed."""


def make_handler(workbench: RelayWorkbench) -> type[BaseHTTPRequestHandler]:
    class RelayApiHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, payload: object) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, object]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                raise _ApiValidationError("Content-Length header is required")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise _ApiValidationError("invalid Content-Length header") from exc
            if length <= 0 or length > 2 * 1024 * 1024:
                raise _ApiValidationError("request body must be non-empty and <= 2MB")
            raw_bytes = self.rfile.read(length)
            try:
                decoded = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _ApiValidationError(f"malformed JSON body: {exc}") from exc
            if not isinstance(decoded, dict):
                raise _ApiValidationError("JSON body must be an object")
            return decoded

        def _require_str(self, data: dict[str, object], key: str) -> str:
            val = data.get(key)
            if not isinstance(val, str) or not val.strip():
                raise _ApiValidationError(f"field '{key}' must be a non-empty string")
            return val

        def _require_int(self, data: dict[str, object], key: str) -> int:
            val = data.get(key)
            if isinstance(val, bool) or not isinstance(val, int):
                raise _ApiValidationError(f"field '{key}' must be an integer")
            return val

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            try:
                if path == "/healthz":
                    state = workbench.rollout.get_state()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "service": "relay_contact_query",
                            "active_version": state.active_version,
                            "config_hash": state.config_hash,
                            "journal_mode": workbench.db.journal_mode(),
                        },
                    )
                elif path == "/routes":
                    self._send_json(HTTPStatus.OK, {"routes": ROUTES_INDEX})
                elif path == "/api/arc-dict/state":
                    state = workbench.rollout.get_state()
                    editions = [e.to_summary_dict() for e in workbench.rollout.list_editions()]
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "state": state.to_dict(),
                            "editions": editions,
                            "downstream_caches": {
                                "silver_syn_graph": workbench.syn_graph.cache_stats,
                                "inductive_load_guard": workbench.load_guard.cache_stats,
                                "contact_trace_log": workbench.trace_log.cache_stats,
                            },
                        },
                    )
                elif path == "/api/audit/chain":
                    summary = workbench.trace_log.get_cached_summary()
                    self._send_json(HTTPStatus.OK, summary)
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": f"route not found: {path}", "code": "NOT_FOUND"},
                    )
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": str(exc), "code": "INTERNAL_ERROR"},
                )

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/relay/normalize":
                    query = self._require_str(body, "query")
                    load_hint = body.get("load_hint")
                    if load_hint is not None and not isinstance(load_hint, str):
                        raise _ApiValidationError("field 'load_hint' must be a string")
                    self._send_json(HTTPStatus.OK, workbench.normalize_query(query, load_hint=load_hint))

                elif path == "/api/relay/rewrite":
                    query = self._require_str(body, "query")
                    load_hint = body.get("load_hint")
                    if load_hint is not None and not isinstance(load_hint, str):
                        raise _ApiValidationError("field 'load_hint' must be a string")
                    logits = body.get("logits")
                    if logits is not None:
                        if not isinstance(logits, list) or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in logits):
                            raise _ApiValidationError("field 'logits' must be a list of numbers")
                        logits = [float(x) for x in logits]
                    candidates = body.get("candidates")
                    if candidates is not None:
                        if not isinstance(candidates, list) or any(not isinstance(c, str) for c in candidates):
                            raise _ApiValidationError("field 'candidates' must be a list of strings")
                    eval_time = body.get("eval_time_utc")
                    if eval_time is not None and not isinstance(eval_time, str):
                        raise _ApiValidationError("field 'eval_time_utc' must be an ISO-8601 string")
                    res = workbench.rewrite_and_guard(
                        raw_query=query,
                        load_hint=load_hint,
                        logits=logits,
                        candidates=candidates,
                        eval_time_utc=eval_time,
                    )
                    self._send_json(HTTPStatus.OK, res)

                elif path == "/api/relay/guard":
                    query = self._require_str(body, "query")
                    load_hint = body.get("load_hint")
                    if load_hint is not None and not isinstance(load_hint, str):
                        raise _ApiValidationError("field 'load_hint' must be a string")
                    eval_time = body.get("eval_time_utc")
                    if eval_time is not None and not isinstance(eval_time, str):
                        raise _ApiValidationError("field 'eval_time_utc' must be an ISO-8601 string")
                    self._send_json(
                        HTTPStatus.OK,
                        workbench.check_guard(query, load_hint=load_hint, eval_time_utc=eval_time),
                    )

                elif path == "/api/arc-dict/publish":
                    expected_version = self._require_int(body, "expected_version")
                    payload = body.get("payload")
                    if not isinstance(payload, dict):
                        raise _ApiValidationError("field 'payload' must be a JSON object")
                    label = str(body.get("edition_label", ""))
                    actor = str(body.get("actor", "api-operator"))
                    reason = str(body.get("reason", "api_publish"))
                    result = workbench.publish_dictionary(
                        payload=payload,
                        expected_version=expected_version,
                        edition_label=label,
                        actor=actor,
                        reason=reason,
                    )
                    self._send_json(HTTPStatus.OK, result.to_dict())

                elif path == "/api/arc-dict/rollback":
                    target_version = self._require_int(body, "target_version")
                    expected_version = self._require_int(body, "expected_version")
                    actor = str(body.get("actor", "api-operator"))
                    reason = str(body.get("reason", "api_rollback"))
                    result = workbench.rollback_dictionary(
                        target_version=target_version,
                        expected_version=expected_version,
                        actor=actor,
                        reason=reason,
                    )
                    self._send_json(HTTPStatus.OK, result.to_dict())

                elif path == "/api/relay/eval":
                    cases = body.get("cases")
                    if not isinstance(cases, list):
                        raise _ApiValidationError("field 'cases' must be a list")
                    k_val = body.get("k", 3)
                    if isinstance(k_val, bool) or not isinstance(k_val, int) or k_val < 1:
                        raise _ApiValidationError("field 'k' must be an integer >= 1")
                    report = workbench.run_eval(cases=cases, k=k_val)
                    self._send_json(HTTPStatus.OK, report.to_dict())

                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": f"route not found: {path}", "code": "NOT_FOUND"},
                    )
            except StaleVersionError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": str(exc),
                        "code": "STALE_VERSION_CONFLICT",
                        "expected_version": exc.expected_version,
                        "active_version": exc.active_version,
                    },
                )
            except (
                _ApiValidationError,
                QueryParseError,
                ArcNormalizationError,
                SynonymGraphError,
                InductiveGuardError,
                CalibrationError,
                RolloutValidationError,
                OfflineEvalError,
            ) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": str(exc), "code": "INVALID_REQUEST"},
                )
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": str(exc), "code": "INTERNAL_ERROR"},
                )

    return RelayApiHandler


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    workbench: RelayWorkbench | None = None,
) -> tuple[ThreadingHTTPServer, RelayWorkbench]:
    wb = workbench or RelayWorkbench()
    server = ThreadingHTTPServer((host, port), make_handler(wb))
    return server, wb


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HTTP JSON API server for relay_contact_query")
    parser.add_argument("--host", default=os.environ.get("RELAY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RELAY_PORT", "8000")))
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args(argv)

    wb = RelayWorkbench(db_path=args.db_path, config_dir=args.config_dir)
    server, _ = create_server(host=args.host, port=args.port, workbench=wb)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        wb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
