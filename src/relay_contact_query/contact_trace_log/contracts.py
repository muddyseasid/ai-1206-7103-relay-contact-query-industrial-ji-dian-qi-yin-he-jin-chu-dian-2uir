"""Data contracts for SHA-256 hash-chained audit ledger and atomic JSON export."""

from dataclasses import dataclass, field


class TraceLogError(RuntimeError):
    """Raised when hash-chain recording, verification, or atomic export fails."""


@dataclass(frozen=True)
class TraceEntry:
    """Immutable entry in the SHA-256 tamper-evident audit hash chain."""

    seq: int
    prev_hash: str
    entry_hash: str
    timestamp_utc: str
    event_type: str
    config_hash: str
    payload: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "timestamp_utc": self.timestamp_utc,
            "event_type": self.event_type,
            "config_hash": self.config_hash,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    """Integrity report across the complete SHA-256 audit hash chain."""

    valid: bool
    total_entries: int
    head_hash: str
    broken_seq: int | None = None
    reason: str = "OK"

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "head_hash": self.head_hash,
            "broken_seq": self.broken_seq,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AtomicExportResult:
    """Receipt of atomic fsync + os.replace audit ledger export."""

    exported: bool
    dest_path: str
    entry_count: int
    head_hash: str
    chain_valid: bool
    error_code: str = ""
    details: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "exported": self.exported,
            "dest_path": self.dest_path,
            "entry_count": self.entry_count,
            "head_hash": self.head_hash,
            "chain_valid": self.chain_valid,
            "error_code": self.error_code,
            "details": self.details,
        }
