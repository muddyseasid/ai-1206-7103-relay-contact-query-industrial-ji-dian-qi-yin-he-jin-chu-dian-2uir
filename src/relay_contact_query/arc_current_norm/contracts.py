"""Data contracts for electrical rating and silver alloy contact normalization."""

from dataclasses import dataclass, field


class ArcNormalizationError(ValueError):
    """Raised when electrical parameter input is malformed or unparseable."""


@dataclass(frozen=True)
class AlloyProfileSpec:
    """Canonical specification for a silver-alloy contact material grade."""

    alloy_grade: str
    family_name: str
    matched_alias: str
    is_cadmium_bearing: bool
    weld_resistance_index: float


@dataclass(frozen=True)
class NormalizedRelaySpec:
    """Normalized electrical duty parameters and silver contact alloy profile."""

    normalized_query: str
    alloy_grade: str
    alloy_subspec: str
    matched_alias: str
    contact_form: str
    is_double_break: bool
    rated_current_a: float | None
    rated_voltage_v: float | None
    current_type: str
    utilization_category: str
    is_inductive: bool
    is_motor_duty: bool
    arc_energy_limit_mj: float
    inductive_tau_ms: float
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "normalized_query": self.normalized_query,
            "alloy_grade": self.alloy_grade,
            "alloy_subspec": self.alloy_subspec,
            "matched_alias": self.matched_alias,
            "contact_form": self.contact_form,
            "is_double_break": self.is_double_break,
            "rated_current_a": self.rated_current_a,
            "rated_voltage_v": self.rated_voltage_v,
            "current_type": self.current_type,
            "utilization_category": self.utilization_category,
            "is_inductive": self.is_inductive,
            "is_motor_duty": self.is_motor_duty,
            "arc_energy_limit_mj": self.arc_energy_limit_mj,
            "inductive_tau_ms": self.inductive_tau_ms,
            "diagnostics": list(self.diagnostics),
        }
