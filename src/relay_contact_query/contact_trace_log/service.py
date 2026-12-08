"""Service maintaining SHA-256 audit hash chains, config-bound caches, and atomic JSON export."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

from relay_contact_query.relay_wal_db import RelayWalDatabase, canonical_json, utc_now_iso
from .contracts import (
    AtomicExportResult,
    ChainVerificationResult,
    TraceEntry,
    TraceLogError,
)

GENESIS_HASH = "0" * 64


def compute_entry_hash(
    seq: int,
    prev_hash: str,
    timestamp_utc: str,
    event_type: str,
    config_hash: str,
    payload: dict[str, object],
) -> str:
    body = {
        "seq": seq,
        "prev_hash": prev_hash,
        "timestamp_utc": timestamp_utc,
        "event_type": event_type,
        "config_hash": config_hash,
        "payload": payload,
    }
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


class ContactTraceLogService:
    """Append-only SHA-256 hash-chained audit ledger with config_hash-bound summary cache."""

    def __init__(self, db: RelayWalDatabase, initial_config_hash: str = "seed-v0") -> None:
        self._db = db
        self._active_config_hash = initial_config_hash
        self._summary_cache: dict[str, dict[str, object]] = {}
        self._invalidation_count = 0

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self._active_config_hash,
            "summary_cache_size": len(self._summary_cache),
            "invalidation_count": self._invalidation_count,
        }

    def invalidate_cache(self, new_config_hash: str | None = None) -> dict[str, object]:
        cleared = len(self._summary_cache)
        self._summary_cache.clear()
        if new_config_hash:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return {
            "module": "contact_trace_log",
            "cleared_summaries": cleared,
            "active_config_hash": self._active_config_hash,
            "invalidation_count": self._invalidation_count,
        }

    def append_event(
        self,
        event_type: str,
        config_hash: str,
        payload: dict[str, object],
    ) -> TraceEntry:
        clean_type = str(event_type).strip()
        if not clean_type:
            raise TraceLogError("event_type cannot be empty")
        ts = utc_now_iso()
        payload_dict = dict(payload)
        payload_json = canonical_json(payload_dict)

        with self._db.immediate_transaction() as conn:
            row = conn.execute(
                "SELECT seq, entry_hash FROM audit_trace ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if row is None:
                seq = 1
                prev_hash = GENESIS_HASH
            else:
                seq = int(row["seq"]) + 1
                prev_hash = str(row["entry_hash"])
            entry_hash = compute_entry_hash(seq, prev_hash, ts, clean_type, config_hash, payload_dict)
            conn.execute(
                """
                INSERT INTO audit_trace (seq, prev_hash, entry_hash, timestamp_utc, event_type, config_hash, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (seq, prev_hash, entry_hash, ts, clean_type, config_hash, payload_json),
            )

        self._summary_cache.clear()
        return TraceEntry(
            seq=seq,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            timestamp_utc=ts,
            event_type=clean_type,
            config_hash=config_hash,
            payload=payload_dict,
        )

    def list_entries(self, limit: int = 200) -> list[TraceEntry]:
        if limit < 1:
            raise TraceLogError("limit must be >= 1")
        with self._db.read_cursor() as cur:
            rows = cur.execute(
                """
                SELECT seq, prev_hash, entry_hash, timestamp_utc, event_type, config_hash, payload_json
                FROM audit_trace
                ORDER BY seq ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        entries: list[TraceEntry] = []
        for row in rows:
            entries.append(
                TraceEntry(
                    seq=int(row["seq"]),
                    prev_hash=str(row["prev_hash"]),
                    entry_hash=str(row["entry_hash"]),
                    timestamp_utc=str(row["timestamp_utc"]),
                    event_type=str(row["event_type"]),
                    config_hash=str(row["config_hash"]),
                    payload=json.loads(str(row["payload_json"])),
                )
            )
        return entries

    def verify_chain(self) -> ChainVerificationResult:
        with self._db.read_cursor() as cur:
            rows = cur.execute(
                """
                SELECT seq, prev_hash, entry_hash, timestamp_utc, event_type, config_hash, payload_json
                FROM audit_trace
                ORDER BY seq ASC
                """
            ).fetchall()

        if not rows:
            return ChainVerificationResult(
                valid=True,
                total_entries=0,
                head_hash=GENESIS_HASH,
                broken_seq=None,
                reason="EMPTY_CHAIN",
            )

        expected_seq = 1
        expected_prev = GENESIS_HASH
        head_hash = GENESIS_HASH

        for row in rows:
            seq = int(row["seq"])
            prev_hash = str(row["prev_hash"])
            entry_hash = str(row["entry_hash"])
            ts = str(row["timestamp_utc"])
            event_type = str(row["event_type"])
            cfg_hash = str(row["config_hash"])
            payload = json.loads(str(row["payload_json"]))

            if seq != expected_seq:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    head_hash=head_hash,
                    broken_seq=seq,
                    reason=f"SEQUENCE_GAP_EXPECTED_{expected_seq}_GOT_{seq}",
                )
            if prev_hash != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    head_hash=head_hash,
                    broken_seq=seq,
                    reason=f"PREV_HASH_MISMATCH_AT_SEQ_{seq}",
                )
            recomputed = compute_entry_hash(seq, prev_hash, ts, event_type, cfg_hash, payload)
            if recomputed != entry_hash:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    head_hash=head_hash,
                    broken_seq=seq,
                    reason=f"ENTRY_HASH_TAMPERED_AT_SEQ_{seq}",
                )
            expected_seq += 1
            expected_prev = entry_hash
            head_hash = entry_hash

        return ChainVerificationResult(
            valid=True,
            total_entries=len(rows),
            head_hash=head_hash,
            broken_seq=None,
            reason="OK",
        )

    def get_cached_summary(self, config_hash: str | None = None) -> dict[str, object]:
        cfg_hash = config_hash or self._active_config_hash
        cached = self._summary_cache.get(cfg_hash)
        if cached is not None:
            return {**cached, "cache_hit": True}

        verification = self.verify_chain()
        entries = self.list_entries(limit=500)
        summary = {
            "config_hash": cfg_hash,
            "cache_hit": False,
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        self._summary_cache[cfg_hash] = summary
        return summary

    def export_atomic_json(
        self,
        dest_path: str | Path,
        raise_on_error: bool = True,
    ) -> AtomicExportResult:
        target = Path(dest_path)
        verification = self.verify_chain()
        entries = self.list_entries(limit=10000)
        payload = {
            "exported_at_utc": utc_now_iso(),
            "active_config_hash": self._active_config_hash,
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

        tmp_path: str | None = None
        try:
            if target.parent.exists() and not target.parent.is_dir():
                raise NotADirectoryError(f"parent path is not a directory: {target.parent}")
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except OSError as exc:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            if raise_on_error:
                raise TraceLogError(f"atomic export failed for {target}: {exc}") from exc
            return AtomicExportResult(
                exported=False,
                dest_path=str(target),
                entry_count=len(entries),
                head_hash=verification.head_hash,
                chain_valid=verification.valid,
                error_code="ATOMIC_EXPORT_IO_ERROR",
                details={"message": str(exc)},
            )

        return AtomicExportResult(
            exported=True,
            dest_path=str(target),
            entry_count=len(entries),
            head_hash=verification.head_hash,
            chain_valid=verification.valid,
            error_code="",
            details={"bytes_written": len(encoded)},
        )
