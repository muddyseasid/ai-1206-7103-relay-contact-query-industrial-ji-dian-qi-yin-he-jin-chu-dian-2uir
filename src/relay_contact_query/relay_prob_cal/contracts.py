"""Data contracts for numerically stable logit calibration and Helmholtz free-energy OOD gating."""

from dataclasses import dataclass, field


class CalibrationError(ValueError):
    """Raised when logits, temperatures, or labels fail numerical validation."""


@dataclass(frozen=True)
class DecimalParityReport:
    """Comparison of float64 shifted softmax/logsumexp against 60-digit Decimal reference."""

    max_abs_error: float
    max_rel_error: float
    logsumexp_abs_error: float
    within_tolerance: bool
    tolerance: float

    def to_dict(self) -> dict[str, object]:
        return {
            "max_abs_error": self.max_abs_error,
            "max_rel_error": self.max_rel_error,
            "logsumexp_abs_error": self.logsumexp_abs_error,
            "within_tolerance": self.within_tolerance,
            "tolerance": self.tolerance,
        }


@dataclass(frozen=True)
class TemperatureFitResult:
    """Result of temperature scaling calibration showing NLL and ECE reduction."""

    optimal_temperature: float
    nll_before: float
    nll_after: float
    ece_before: float
    ece_after: float

    def to_dict(self) -> dict[str, object]:
        return {
            "optimal_temperature": self.optimal_temperature,
            "nll_before": self.nll_before,
            "nll_after": self.nll_after,
            "ece_before": self.ece_before,
            "ece_after": self.ece_after,
        }


@dataclass(frozen=True)
class CalibratedPrediction:
    """Calibrated candidate distribution with Helmholtz free-energy OOD rejection."""

    candidates: tuple[str, ...]
    probabilities: tuple[float, ...]
    top_candidate: str
    top_confidence: float
    logsumexp: float
    free_energy: float
    temperature: float
    is_ood: bool
    rejection_reason: str
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "candidates": list(self.candidates),
            "probabilities": list(self.probabilities),
            "top_candidate": self.top_candidate,
            "top_confidence": self.top_confidence,
            "logsumexp": self.logsumexp,
            "free_energy": self.free_energy,
            "temperature": self.temperature,
            "is_ood": self.is_ood,
            "rejection_reason": self.rejection_reason,
            "diagnostics": list(self.diagnostics),
        }
