"""Service managing monotonic WAL dictionary rollout, rollback, and cache invalidation broadcast."""

import json

from relay_contact_query.contact_trace_log.service import ContactTraceLogService
from relay_contact_query.inductive_load_guard.contracts import InductiveGuardError
from relay_contact_query.inductive_load_guard.service import InductiveLoadGuardService
from relay_contact_query.relay_wal_db import (
    RelayWalDatabase,
    canonical_json,
    compute_config_hash,
    utc_now_iso,
)
from relay_contact_query.silver_syn_graph.service import SilverSynGraphService
from .contracts import (
    EditionRecord,
    RolloutResult,
    RolloutState,
    RolloutValidationError,
    StaleVersionError,
)


class ArcDictRolloutService:
    """Executes optimistic-locked dictionary publishes/rollbacks and broadcasts cache invalidation."""

    def __init__(
        self,
        db: RelayWalDatabase,
        syn_graph: SilverSynGraphService | None = None,
        load_guard: InductiveLoadGuardService | None = None,
        trace_log: ContactTraceLogService | None = None,
    ) -> None:
        self._db = db
        self._syn_graph = syn_graph
        self._load_guard = load_guard
        self._trace_log = trace_log

    def _validate_payload(self, payload: dict[str, object]) -> None:
        if not isinstance(payload, dict):
            raise RolloutValidationError("edition payload must be a dict")
        edges = payload.get("edges")
        if not isinstance(edges, list) or not edges:
            raise RolloutValidationError("edition payload must include a non-empty 'edges' list")
        windows = payload.get("policy_windows") or []
        if not isinstance(windows, list):
            raise RolloutValidationError("'policy_windows' must be a list")
        if windows:
            verifier = InductiveLoadGuardService()
            try:
                report = verifier.detect_window_conflicts(windows, config_hash="validation-probe")
            except InductiveGuardError as exc:
                raise RolloutValidationError(f"invalid policy window: {exc}") from exc
            if not report.valid:
                conflict = report.conflicts[0]
                raise RolloutValidationError(
                    f"overlapping policy windows detected: {conflict.policy_a} vs {conflict.policy_b}"
                )

    def _broadcast_invalidation(self, new_config_hash: str) -> tuple[dict[str, object], ...]:
        receipts: list[dict[str, object]] = []
        for svc in (self._syn_graph, self._load_guard, self._trace_log):
            if svc is not None:
                receipts.append(svc.invalidate_cache(new_config_hash))
        return tuple(receipts)

    def seed_initial_edition(
        self,
        payload: dict[str, object],
        edition_label: str = "seed-edition-v1",
        actor: str = "system",
        reason: str = "initial_seed",
    ) -> RolloutState:
        self._validate_payload(payload)
        cfg_hash = compute_config_hash(payload)
        payload_json = canonical_json(payload)
        now = utc_now_iso()

        with self._db.immediate_transaction() as conn:
            existing = conn.execute(
                "SELECT active_version, config_hash FROM rollout_state WHERE id = 1"
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO dict_editions
                        (version, edition_label, config_hash, payload_json, actor, reason, created_at_utc, parent_version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (1, edition_label, cfg_hash, payload_json, actor, reason, now),
                )
                conn.execute(
                    """
                    INSERT INTO rollout_state (id, active_version, config_hash, updated_at_utc)
                    VALUES (1, 1, ?, ?)
                    """,
                    (cfg_hash, now),
                )
                active_hash = cfg_hash
            else:
                active_hash = str(existing["config_hash"])

        self._broadcast_invalidation(active_hash)
        return self.get_state()

    def get_state(self) -> RolloutState:
        with self._db.read_cursor() as cur:
            row = cur.execute(
                """
                SELECT s.active_version, s.config_hash, s.updated_at_utc,
                       e.edition_label, e.payload_json,
                       (SELECT COUNT(*) FROM dict_editions) AS total_editions
                FROM rollout_state s
                JOIN dict_editions e ON e.version = s.active_version
                WHERE s.id = 1
                """
            ).fetchone()
        if row is None:
            raise RolloutValidationError("rollout_state has not been seeded")
        return RolloutState(
            active_version=int(row["active_version"]),
            edition_label=str(row["edition_label"]),
            config_hash=str(row["config_hash"]),
            updated_at_utc=str(row["updated_at_utc"]),
            total_editions=int(row["total_editions"]),
            payload=json.loads(str(row["payload_json"])),
        )

    def list_editions(self) -> list[EditionRecord]:
        with self._db.read_cursor() as cur:
            rows = cur.execute(
                """
                SELECT version, edition_label, config_hash, payload_json, actor, reason, created_at_utc, parent_version
                FROM dict_editions
                ORDER BY version ASC
                """
            ).fetchall()
        return [
            EditionRecord(
                version=int(row["version"]),
                edition_label=str(row["edition_label"]),
                config_hash=str(row["config_hash"]),
                actor=str(row["actor"]),
                reason=str(row["reason"]),
                created_at_utc=str(row["created_at_utc"]),
                parent_version=int(row["parent_version"]) if row["parent_version"] is not None else None,
                payload=json.loads(str(row["payload_json"])),
            )
            for row in rows
        ]

    def publish_edition(
        self,
        payload: dict[str, object],
        expected_version: int,
        edition_label: str = "",
        actor: str = "operator",
        reason: str = "publish",
    ) -> RolloutResult:
        if expected_version < 1:
            raise RolloutValidationError("expected_version must be >= 1")
        self._validate_payload(payload)
        label = edition_label.strip() or str(payload.get("edition_label", "")).strip() or f"edition-v{expected_version + 1}"
        new_hash = compute_config_hash(payload)
        payload_json = canonical_json(payload)
        now = utc_now_iso()

        with self._db.immediate_transaction() as conn:
            state_row = conn.execute(
                "SELECT active_version, config_hash FROM rollout_state WHERE id = 1"
            ).fetchone()
            if state_row is None:
                raise RolloutValidationError("rollout_state has not been seeded")
            cur_ver = int(state_row["active_version"])
            prev_hash = str(state_row["config_hash"])
            if cur_ver != expected_version:
                raise StaleVersionError(expected_version=expected_version, active_version=cur_ver)

            new_ver = cur_ver + 1
            conn.execute(
                """
                INSERT INTO dict_editions
                    (version, edition_label, config_hash, payload_json, actor, reason, created_at_utc, parent_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (new_ver, label, new_hash, payload_json, actor, reason, now, cur_ver),
            )
            conn.execute(
                """
                UPDATE rollout_state
                SET active_version = ?, config_hash = ?, updated_at_utc = ?
                WHERE id = 1
                """,
                (new_ver, new_hash, now),
            )

        receipts = self._broadcast_invalidation(new_hash)
        if self._trace_log is not None:
            self._trace_log.append_event(
                "DICT_EDITION_PUBLISHED",
                new_hash,
                {
                    "previous_version": expected_version,
                    "new_version": new_ver,
                    "edition_label": label,
                    "actor": actor,
                    "reason": reason,
                    "invalidated_modules": [r["module"] for r in receipts],
                },
            )
        return RolloutResult(
            action="publish",
            previous_version=expected_version,
            new_version=new_ver,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            edition_label=label,
            invalidated_modules=receipts,
        )

    def rollback_edition(
        self,
        target_version: int,
        expected_version: int,
        actor: str = "operator",
        reason: str = "rollback",
    ) -> RolloutResult:
        if target_version < 1 or expected_version < 1:
            raise RolloutValidationError("target_version and expected_version must be >= 1")
        now = utc_now_iso()

        with self._db.immediate_transaction() as conn:
            state_row = conn.execute(
                "SELECT active_version, config_hash FROM rollout_state WHERE id = 1"
            ).fetchone()
            if state_row is None:
                raise RolloutValidationError("rollout_state has not been seeded")
            cur_ver = int(state_row["active_version"])
            prev_hash = str(state_row["config_hash"])
            if cur_ver != expected_version:
                raise StaleVersionError(expected_version=expected_version, active_version=cur_ver)

            target_row = conn.execute(
                "SELECT edition_label, config_hash, payload_json FROM dict_editions WHERE version = ?",
                (target_version,),
            ).fetchone()
            if target_row is None:
                raise RolloutValidationError(f"target_version {target_version} does not exist")

            new_ver = cur_ver + 1
            new_hash = str(target_row["config_hash"])
            rollback_label = f"{target_row['edition_label']}@rollback-v{target_version}"
            conn.execute(
                """
                INSERT INTO dict_editions
                    (version, edition_label, config_hash, payload_json, actor, reason, created_at_utc, parent_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_ver,
                    rollback_label,
                    new_hash,
                    str(target_row["payload_json"]),
                    actor,
                    reason,
                    now,
                    target_version,
                ),
            )
            conn.execute(
                """
                UPDATE rollout_state
                SET active_version = ?, config_hash = ?, updated_at_utc = ?
                WHERE id = 1
                """,
                (new_ver, new_hash, now),
            )

        receipts = self._broadcast_invalidation(new_hash)
        if self._trace_log is not None:
            self._trace_log.append_event(
                "DICT_EDITION_ROLLED_BACK",
                new_hash,
                {
                    "previous_version": cur_ver,
                    "new_version": new_ver,
                    "restored_from_version": target_version,
                    "actor": actor,
                    "reason": reason,
                    "invalidated_modules": [r["module"] for r in receipts],
                },
            )
        return RolloutResult(
            action="rollback",
            previous_version=cur_ver,
            new_version=new_ver,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            edition_label=rollback_label,
            invalidated_modules=receipts,
        )
