"""Data contracts for SQLite WAL optimistic-lock dictionary rollout and cache invalidation."""

from dataclasses import dataclass, field


class RolloutValidationError(ValueError):
    """Raised when an arc-suppression dictionary edition fails validation."""


class StaleVersionError(RuntimeError):
    """Raised when expected_version does not match the active monotonic edition version."""

    def __init__(self, expected_version: int, active_version: int) -> None:
        self.expected_version = expected_version
        self.active_version = active_version
        super().__init__(
            f"stale version conflict: expected_version={expected_version}, active_version={active_version}"
        )


@dataclass(frozen=True)
class EditionRecord:
    """Stored snapshot of an arc-suppression dictionary and policy edition."""

    version: int
    edition_label: str
    config_hash: str
    actor: str
    reason: str
    created_at_utc: str
    parent_version: int | None
    payload: dict[str, object]

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "edition_label": self.edition_label,
            "config_hash": self.config_hash,
            "actor": self.actor,
            "reason": self.reason,
            "created_at_utc": self.created_at_utc,
            "parent_version": self.parent_version,
        }


@dataclass(frozen=True)
class RolloutState:
    """Current active edition state stored in SQLite WAL."""

    active_version: int
    edition_label: str
    config_hash: str
    updated_at_utc: str
    total_editions: int
    payload: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "active_version": self.active_version,
            "edition_label": self.edition_label,
            "config_hash": self.config_hash,
            "updated_at_utc": self.updated_at_utc,
            "total_editions": self.total_editions,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class RolloutResult:
    """Outcome of publishing or rolling back an edition plus downstream invalidation receipts."""

    action: str
    previous_version: int
    new_version: int
    previous_config_hash: str
    new_config_hash: str
    edition_label: str
    invalidated_modules: tuple[dict[str, object], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "previous_version": self.previous_version,
            "new_version": self.new_version,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "edition_label": self.edition_label,
            "invalidated_modules": list(self.invalidated_modules),
        }
