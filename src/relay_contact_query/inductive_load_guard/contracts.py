"""Data contracts for inductive load safety guard and UTC half-open policy windows."""

from dataclasses import dataclass, field
from datetime import datetime


class InductiveGuardError(ValueError):
    """Raised when policy window timestamps or guard inputs are invalid."""


@dataclass(frozen=True)
class PolicyWindow:
    """UTC half-open [start_utc, end_utc) arc-suppression policy rule."""

    policy_id: str
    scope: str
    start_utc: datetime
    end_utc: datetime
    blocked_alloys: tuple[str, ...]
    min_current_a: float
    recommended_alloy: str
    reason: str

    def contains(self, instant_utc: datetime) -> bool:
        return self.start_utc <= instant_utc < self.end_utc

    def to_dict(self) -> dict[str, object]:
        return {
            "policy_id": self.policy_id,
            "scope": self.scope,
            "start_utc": self.start_utc.isoformat(),
            "end_utc": self.end_utc.isoformat(),
            "blocked_alloys": list(self.blocked_alloys),
            "min_current_a": self.min_current_a,
            "recommended_alloy": self.recommended_alloy,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class WindowConflict:
    """Pair of overlapping policy windows within the same load scope."""

    scope: str
    policy_a: str
    policy_b: str
    overlap_start_utc: str
    overlap_end_utc: str

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "policy_a": self.policy_a,
            "policy_b": self.policy_b,
            "overlap_start_utc": self.overlap_start_utc,
            "overlap_end_utc": self.overlap_end_utc,
        }


@dataclass(frozen=True)
class WindowConflictReport:
    """Summary of policy window validation and half-open overlap checks."""

    valid: bool
    window_count: int
    conflicts: tuple[WindowConflict, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "window_count": self.window_count,
            "conflicts": [c.to_dict() for c in self.conflicts],
        }


@dataclass(frozen=True)
class GuardVerdict:
    """Safety decision blocking unsafe silver alloy substitution in high-inductive duty."""

    allowed: bool
    status_code: str
    evaluated_alloy: str
    recommended_alloy: str
    utilization_category: str
    rated_current_a: float | None
    matched_policy_ids: tuple[str, ...] = ()
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    config_hash: str = ""
    cache_hit: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "status_code": self.status_code,
            "evaluated_alloy": self.evaluated_alloy,
            "recommended_alloy": self.recommended_alloy,
            "utilization_category": self.utilization_category,
            "rated_current_a": self.rated_current_a,
            "matched_policy_ids": list(self.matched_policy_ids),
            "reason_codes": list(self.reason_codes),
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
        }
