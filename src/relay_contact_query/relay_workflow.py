"""Top-level workflow orchestrating all eight relay contact query subsystems."""

import json
import os
from pathlib import Path

from relay_contact_query.arc_current_norm import ArcCurrentNormService, ArcNormalizationError, NormalizedRelaySpec
from relay_contact_query.arc_dict_rollout import (
    ArcDictRolloutService,
    RolloutResult,
    RolloutState,
    RolloutValidationError,
    StaleVersionError,
)
from relay_contact_query.contact_query_parser import ContactQueryParserService, ParsedQuery, QueryParseError
from relay_contact_query.contact_trace_log import ContactTraceLogService
from relay_contact_query.inductive_load_guard import (
    GuardVerdict,
    InductiveGuardError,
    InductiveLoadGuardService,
)
from relay_contact_query.relay_offline_eval import OfflineEvalError, OfflineEvalReport, RelayOfflineEvalService
from relay_contact_query.relay_prob_cal import CalibratedPrediction, CalibrationError, RelayProbCalService
from relay_contact_query.relay_wal_db import RelayWalDatabase
from relay_contact_query.silver_syn_graph import RewriteTree, SilverSynGraphService, SynonymGraphError

_DEFAULT_CANDIDATES = ("AgSnO2", "AgCdO", "AgNi", "AgW", "Ag")


def default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


class RelayWorkbench:
    """Coordinated workbench wiring parser, normalizer, graph, guard, calibrator, rollout, trace, and eval."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        config_dir: str | Path | None = None,
        export_dir: str | Path | None = None,
    ) -> None:
        root = default_project_root()
        self.config_dir = Path(config_dir or os.environ.get("RELAY_CONFIG_DIR") or (root / "configs"))
        self.sample_dir = root / "sample_data"
        resolved_db = db_path or os.environ.get("RELAY_DB_PATH") or ":memory:"
        self.export_dir = Path(export_dir or os.environ.get("RELAY_EXPORT_DIR") or "/tmp/relay_contact_query/exports")

        self.db = RelayWalDatabase(resolved_db)
        self.parser = ContactQueryParserService()
        self.normalizer = ArcCurrentNormService()
        self.syn_graph = SilverSynGraphService()
        self.load_guard = InductiveLoadGuardService()
        self.prob_cal = RelayProbCalService()
        self.trace_log = ContactTraceLogService(self.db)
        self.rollout = ArcDictRolloutService(
            db=self.db,
            syn_graph=self.syn_graph,
            load_guard=self.load_guard,
            trace_log=self.trace_log,
        )
        self.evaluator = RelayOfflineEvalService()
        self._bootstrap_seed_edition()

    def _bootstrap_seed_edition(self) -> None:
        policy_data = _load_json(self.config_dir / "arc_policy.json")
        seed_dict = _load_json(self.config_dir / "contact_seed_dict.json")
        merged_seed = {
            **policy_data,
            "edition_label": seed_dict.get("edition_label", "seed-relay-contact-v1"),
            "canonical_nodes": seed_dict.get("canonical_nodes", []),
            "edges": seed_dict.get("edges", []),
        }
        state = self.rollout.seed_initial_edition(
            merged_seed,
            edition_label=str(merged_seed["edition_label"]),
            actor="bootstrap",
            reason="seed_initial_edition",
        )
        if not self.trace_log.list_entries(limit=1):
            self.trace_log.append_event(
                "WORKBENCH_BOOTSTRAPPED",
                state.config_hash,
                {"active_version": state.active_version, "edition_label": state.edition_label},
            )

    def _synthesize_logits(
        self,
        spec: NormalizedRelaySpec,
        candidates: tuple[str, ...],
    ) -> list[float]:
        if spec.alloy_grade == "UNKNOWN" and "MISSING_CURRENT" in spec.diagnostics:
            return [0.15, 0.10, -0.05, 0.08, -0.12][: len(candidates)]
        base_map = {
            "AgSnO2": [5.9, 1.8, -0.9, 2.2, -4.2],
            "AgCdO": [2.4, 5.4, -0.4, 1.5, -3.5],
            "AgNi": [2.9, 1.1, 5.1, 0.4, -2.8],
            "AgW": [2.8, 1.3, -1.1, 6.1, -4.5],
            "Ag": [1.8, 0.7, 1.5, 0.2, 4.4],
            "UNKNOWN": [1.2, 0.8, 0.6, 0.5, 0.2],
        }
        table = base_map.get(spec.alloy_grade, base_map["UNKNOWN"])
        return [float(table[idx % len(table)]) for idx in range(len(candidates))]

    def normalize_query(self, raw_query: str, load_hint: str | None = None) -> dict[str, object]:
        parsed: ParsedQuery = self.parser.parse(raw_query)
        alignment = self.parser.verify_alignment(parsed)
        spec: NormalizedRelaySpec = self.normalizer.normalize(parsed, load_hint=load_hint)
        return {
            "parsed": parsed.to_dict(),
            "alignment": alignment.to_dict(),
            "spec": spec.to_dict(),
        }

    def check_guard(
        self,
        raw_query: str,
        load_hint: str | None = None,
        eval_time_utc: str | None = None,
    ) -> dict[str, object]:
        state = self.rollout.get_state()
        parsed = self.parser.parse(raw_query)
        spec = self.normalizer.normalize(parsed, load_hint=load_hint)
        verdict: GuardVerdict = self.load_guard.evaluate(
            spec,
            state.payload,
            eval_time_utc=eval_time_utc,
            config_hash=state.config_hash,
        )
        return {
            "config_hash": state.config_hash,
            "active_version": state.active_version,
            "spec": spec.to_dict(),
            "verdict": verdict.to_dict(),
        }

    def rewrite_and_guard(
        self,
        raw_query: str,
        load_hint: str | None = None,
        logits: list[float] | None = None,
        candidates: list[str] | None = None,
        eval_time_utc: str | None = None,
        record_trace: bool = True,
    ) -> dict[str, object]:
        state: RolloutState = self.rollout.get_state()
        parsed = self.parser.parse(raw_query)
        alignment = self.parser.verify_alignment(parsed)
        spec = self.normalizer.normalize(parsed, load_hint=load_hint)

        seed_term = spec.matched_alias or spec.alloy_grade
        if seed_term == "UNKNOWN" and parsed.tokens:
            seed_term = parsed.tokens[0].text

        edges = list(state.payload.get("edges") or [])
        canon = list(state.payload.get("canonical_nodes") or [])
        rewrite_tree: RewriteTree = self.syn_graph.search_rewrites(
            seed_term=seed_term,
            edges_raw=edges,
            canonical_nodes=canon,
            target_load=spec.utilization_category,
            config_hash=state.config_hash,
        )
        verdict: GuardVerdict = self.load_guard.evaluate(
            spec,
            state.payload,
            eval_time_utc=eval_time_utc,
            config_hash=state.config_hash,
        )

        cand_tuple = tuple(candidates) if candidates else _DEFAULT_CANDIDATES
        eff_logits = list(logits) if logits is not None else self._synthesize_logits(spec, cand_tuple)
        cal_cfg = dict(state.payload.get("calibration") or {})
        temp = float(cal_cfg.get("temperature", 1.35))
        energy_thresh = float(cal_cfg.get("free_energy_threshold", -3.0))
        min_conf = float(cal_cfg.get("min_confidence", 0.42))

        calibration: CalibratedPrediction = self.prob_cal.calibrate_and_gate(
            logits=eff_logits,
            candidates=cand_tuple,
            temperature=temp,
            free_energy_threshold=energy_thresh,
            min_confidence=min_conf,
            query_text=parsed.normalized_text,
        )

        effective_alloy = (
            "REJECTED_OOD"
            if calibration.is_ood
            else (verdict.recommended_alloy if not verdict.allowed else spec.alloy_grade)
        )
        if record_trace:
            self.trace_log.append_event(
                "QUERY_REWRITE_GUARDED",
                state.config_hash,
                {
                    "normalized_query": parsed.normalized_text,
                    "alloy_grade": spec.alloy_grade,
                    "effective_alloy": effective_alloy,
                    "guard_status": verdict.status_code,
                    "is_ood": calibration.is_ood,
                },
            )

        return {
            "active_version": state.active_version,
            "config_hash": state.config_hash,
            "parsed": parsed.to_dict(),
            "alignment": alignment.to_dict(),
            "spec": spec.to_dict(),
            "rewrite_tree": rewrite_tree.to_dict(),
            "guard_verdict": verdict.to_dict(),
            "calibration": calibration.to_dict(),
            "effective_alloy": effective_alloy,
        }

    def publish_dictionary(
        self,
        payload: dict[str, object],
        expected_version: int,
        edition_label: str = "",
        actor: str = "operator",
        reason: str = "publish",
    ) -> RolloutResult:
        state = self.rollout.get_state()
        merged = {
            "alloy_profiles": state.payload.get("alloy_profiles", {}),
            "calibration": state.payload.get("calibration", {}),
            "canonical_nodes": state.payload.get("canonical_nodes", []),
            "policy_windows": state.payload.get("policy_windows", []),
            **payload,
        }
        return self.rollout.publish_edition(
            merged,
            expected_version=expected_version,
            edition_label=edition_label,
            actor=actor,
            reason=reason,
        )

    def rollback_dictionary(
        self,
        target_version: int,
        expected_version: int,
        actor: str = "operator",
        reason: str = "rollback",
    ) -> RolloutResult:
        return self.rollout.rollback_edition(
            target_version=target_version,
            expected_version=expected_version,
            actor=actor,
            reason=reason,
        )

    def run_eval(self, cases: list[dict[str, object]], k: int = 3) -> OfflineEvalReport:
        report = self.evaluator.evaluate_dataset(cases, k=k)
        state = self.rollout.get_state()
        self.trace_log.append_event(
            "OFFLINE_EVAL_EXECUTED",
            state.config_hash,
            {
                "k": k,
                "status_code": report.status_code,
                "total_queries": report.total_queries,
                "macro_valid_ndcg_at_k": report.macro_valid_ndcg_at_k,
            },
        )
        return report

    def run_demo(self) -> dict[str, object]:
        normal_res = self.rewrite_and_guard("银氧化锡 30A 感性直流 1NO1NC 24VDC")
        cached_res = self.rewrite_and_guard("银氧化锡 30A 感性直流 1NO1NC 24VDC")
        eval_payload = _load_json(self.sample_dir / "relay_eval_cases.json")
        eval_report = self.run_eval(list(eval_payload["cases"]), k=int(eval_payload.get("k", 3)))
        chain = self.trace_log.verify_chain()
        return {
            "mode": "demo",
            "primary_rewrite": normal_res,
            "cache_hit_check": {
                "rewrite_cache_hit": cached_res["rewrite_tree"]["cache_hit"],  # type: ignore[index]
                "guard_cache_hit": cached_res["guard_verdict"]["cache_hit"],  # type: ignore[index]
            },
            "eval_summary": eval_report.to_dict(),
            "audit_chain": chain.to_dict(),
        }

    def run_degraded_demo(self) -> dict[str, object]:
        dirty_queries = _load_json(self.sample_dir / "relay_queries_dirty.json")["queries"]
        editions_data = _load_json(self.sample_dir / "arc_editions_dirty.json")
        eval_payload = _load_json(self.sample_dir / "relay_eval_cases.json")

        query_results = []
        for item in dirty_queries:  # type: ignore[attr-defined]
            res = self.rewrite_and_guard(
                raw_query=str(item["raw_query"]),
                logits=[float(x) for x in item["logits"]],
                candidates=[str(c) for c in item["candidates"]],
            )
            query_results.append({"id": item["id"], "kind": item["kind"], "result": res})

        parity = self.prob_cal.verify_decimal_parity([-498.0, -499.0, -500.0, 500.0, -495.0], temperature=1.35)
        overlap_report = self.load_guard.detect_window_conflicts(
            editions_data["conflicting_window_edition"]["policy_windows"],  # type: ignore[index]
            config_hash="overlap-probe",
        )

        # Demonstrate rollout + stale version rejection + rollback
        cur_state = self.rollout.get_state()
        pub_result = self.publish_dictionary(
            editions_data["valid_rollout_edition"],  # type: ignore[index]
            expected_version=cur_state.active_version,
            actor="degraded-demo",
            reason="publish_v2",
        )
        stale_rejected = False
        try:
            self.publish_dictionary(
                editions_data["valid_rollout_edition"],  # type: ignore[index]
                expected_version=cur_state.active_version,
                actor="stale-writer",
                reason="stale_attempt",
            )
        except StaleVersionError:
            stale_rejected = True

        rb_result = self.rollback_dictionary(
            target_version=cur_state.active_version,
            expected_version=pub_result.new_version,
            actor="degraded-demo",
            reason="rollback_to_seed",
        )

        eval_report = self.run_eval(list(eval_payload["cases"]), k=int(eval_payload.get("k", 3)))
        export_path = self.export_dir / "degraded_audit_export.json"
        export_receipt = self.trace_log.export_atomic_json(export_path, raise_on_error=False)
        chain_check = self.trace_log.verify_chain()

        return {
            "mode": "degraded",
            "dirty_query_results": query_results,
            "decimal_parity_extreme_logits": parity.to_dict(),
            "overlapping_window_conflict": overlap_report.to_dict(),
            "rollout_publish": pub_result.to_dict(),
            "stale_version_rejected": stale_rejected,
            "rollout_rollback": rb_result.to_dict(),
            "eval_summary": eval_report.to_dict(),
            "atomic_export": export_receipt.to_dict(),
            "audit_chain": chain_check.to_dict(),
        }

    def close(self) -> None:
        self.db.close()


__all__ = [
    "ArcNormalizationError",
    "CalibrationError",
    "InductiveGuardError",
    "OfflineEvalError",
    "QueryParseError",
    "RelayWorkbench",
    "RolloutValidationError",
    "StaleVersionError",
    "SynonymGraphError",
    "default_project_root",
]
