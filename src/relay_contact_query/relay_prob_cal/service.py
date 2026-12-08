"""Service for extreme-logit LogSumExp/Softmax, Decimal parity, ECE calibration, and OOD gating."""

from decimal import Decimal, localcontext
import math

from .contracts import (
    CalibratedPrediction,
    CalibrationError,
    DecimalParityReport,
    TemperatureFitResult,
)

_HARDWARE_OOD_TERMS = (
    "门锁",
    "合页",
    "水龙头",
    "硅胶垫圈",
    "自攻螺丝",
    "木工",
    "橱柜",
    "地漏",
    "花洒",
    "膨胀螺栓",
)


def _validate_logits(logits: list[float] | tuple[float, ...]) -> list[float]:
    if not logits:
        raise CalibrationError("logits sequence cannot be empty")
    values: list[float] = []
    for idx, val in enumerate(logits):
        fval = float(val)
        if not math.isfinite(fval):
            raise CalibrationError(f"logit at index {idx} is non-finite: {val}")
        values.append(fval)
    return values


class RelayProbCalService:
    """Numerically stable probability calibration and Helmholtz free-energy OOD gate."""

    def stable_logsumexp(self, logits: list[float] | tuple[float, ...]) -> float:
        vals = _validate_logits(logits)
        max_val = max(vals)
        shifted_sum = sum(math.exp(v - max_val) for v in vals)
        return max_val + math.log(shifted_sum)

    def temperature_softmax(
        self,
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
    ) -> list[float]:
        if temperature <= 0.0 or not math.isfinite(temperature):
            raise CalibrationError(f"temperature must be positive and finite, got {temperature}")
        vals = _validate_logits(logits)
        scaled = [v / temperature for v in vals]
        max_val = max(scaled)
        exps = [math.exp(v - max_val) for v in scaled]
        denom = sum(exps)
        return [e / denom for e in exps]

    def decimal_softmax_reference(
        self,
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
        precision: int = 60,
    ) -> tuple[list[float], float]:
        if temperature <= 0.0 or not math.isfinite(temperature):
            raise CalibrationError(f"temperature must be positive and finite, got {temperature}")
        vals = _validate_logits(logits)
        with localcontext() as ctx:
            ctx.prec = precision
            dec_temp = Decimal(str(temperature))
            dec_scaled = [Decimal(str(v)) / dec_temp for v in vals]
            dec_max = max(dec_scaled)
            dec_exps = [(x - dec_max).exp() for x in dec_scaled]
            dec_sum = sum(dec_exps)
            dec_lse = dec_max + dec_sum.ln()
            dec_probs = [float(e / dec_sum) for e in dec_exps]
            return dec_probs, float(dec_lse)

    def verify_decimal_parity(
        self,
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
        tolerance: float = 1e-6,
    ) -> DecimalParityReport:
        vals = _validate_logits(logits)
        scaled = [v / temperature for v in vals]
        lse_float = self.stable_logsumexp(scaled)
        probs_float = self.temperature_softmax(vals, temperature=temperature)
        probs_dec, lse_dec = self.decimal_softmax_reference(vals, temperature=temperature)

        abs_errs = [abs(a - b) for a, b in zip(probs_float, probs_dec)]
        rel_errs = [
            abs(a - b) / max(abs(b), 1e-15)
            for a, b in zip(probs_float, probs_dec)
            if abs(b) > 1e-15
        ]
        max_abs = max(abs_errs) if abs_errs else 0.0
        max_rel = max(rel_errs) if rel_errs else 0.0
        lse_err = abs(lse_float - lse_dec)
        within = max_abs < tolerance and max_rel < tolerance and lse_err < tolerance
        return DecimalParityReport(
            max_abs_error=max_abs,
            max_rel_error=max_rel,
            logsumexp_abs_error=lse_err,
            within_tolerance=within,
            tolerance=tolerance,
        )

    def helmholtz_free_energy(
        self,
        logits: list[float] | tuple[float, ...],
        temperature: float = 1.0,
    ) -> float:
        if temperature <= 0.0 or not math.isfinite(temperature):
            raise CalibrationError(f"temperature must be positive and finite, got {temperature}")
        vals = _validate_logits(logits)
        scaled = [v / temperature for v in vals]
        return -temperature * self.stable_logsumexp(scaled)

    def compute_ece(
        self,
        probs_batch: list[list[float]],
        labels: list[int],
        num_bins: int = 10,
    ) -> float:
        if len(probs_batch) != len(labels) or not probs_batch:
            raise CalibrationError("probs_batch and labels must be non-empty and equal length")
        total = len(labels)
        ece = 0.0
        for b in range(num_bins):
            low = b / num_bins
            high = (b + 1) / num_bins
            indices = []
            for idx, probs in enumerate(probs_batch):
                conf = max(probs)
                if (conf >= low and conf < high) or (b == num_bins - 1 and conf == 1.0):
                    indices.append(idx)
            if not indices:
                continue
            avg_conf = sum(max(probs_batch[i]) for i in indices) / len(indices)
            acc = sum(
                1.0 for i in indices if probs_batch[i].index(max(probs_batch[i])) == labels[i]
            ) / len(indices)
            ece += (len(indices) / total) * abs(acc - avg_conf)
        return round(ece, 6)

    def fit_temperature(
        self,
        logits_batch: list[list[float]],
        labels: list[int],
    ) -> TemperatureFitResult:
        if len(logits_batch) != len(labels) or not logits_batch:
            raise CalibrationError("logits_batch and labels must be non-empty and equal length")

        def _nll(temp: float) -> float:
            loss = 0.0
            for logits, label in zip(logits_batch, labels):
                if not (0 <= label < len(logits)):
                    raise CalibrationError(f"label {label} out of bounds for {len(logits)} classes")
                probs = self.temperature_softmax(logits, temperature=temp)
                loss -= math.log(max(probs[label], 1e-15))
            return loss / len(labels)

        probs_before = [self.temperature_softmax(l, temperature=1.0) for l in logits_batch]
        nll_before = _nll(1.0)
        ece_before = self.compute_ece(probs_before, labels)

        # Coarse grid + golden-section refinement on [0.2, 5.0]
        grid = [0.2 + 0.1 * i for i in range(49)]
        best_t = min(grid, key=_nll)
        low = max(0.15, best_t - 0.15)
        high = min(5.5, best_t + 0.15)
        phi = (math.sqrt(5.0) - 1.0) / 2.0
        for _ in range(30):
            c = high - phi * (high - low)
            d = low + phi * (high - low)
            if _nll(c) < _nll(d):
                high = d
            else:
                low = c
        opt_t = round((low + high) / 2.0, 4)
        probs_after = [self.temperature_softmax(l, temperature=opt_t) for l in logits_batch]
        nll_after = _nll(opt_t)
        ece_after = self.compute_ece(probs_after, labels)

        return TemperatureFitResult(
            optimal_temperature=opt_t,
            nll_before=round(nll_before, 6),
            nll_after=round(nll_after, 6),
            ece_before=ece_before,
            ece_after=ece_after,
        )

    def calibrate_and_gate(
        self,
        logits: list[float] | tuple[float, ...],
        candidates: list[str] | tuple[str, ...],
        temperature: float = 1.35,
        free_energy_threshold: float = -3.0,
        min_confidence: float = 0.42,
        query_text: str = "",
    ) -> CalibratedPrediction:
        if len(logits) != len(candidates):
            raise CalibrationError("logits and candidates must have equal length")
        vals = _validate_logits(logits)
        probs = self.temperature_softmax(vals, temperature=temperature)
        scaled = [v / temperature for v in vals]
        lse = self.stable_logsumexp(scaled)
        free_energy = -temperature * lse

        best_idx = max(range(len(probs)), key=lambda idx: probs[idx])
        top_cand = str(candidates[best_idx])
        top_conf = float(probs[best_idx])

        diagnostics: list[str] = []
        if any(abs(v) >= 100.0 for v in vals):
            diagnostics.append("EXTREME_LOGIT_SHIFTED")

        ood_keyword_hit = any(term in query_text for term in _HARDWARE_OOD_TERMS)
        if ood_keyword_hit:
            diagnostics.append("EVERYDAY_HARDWARE_TERM_DETECTED")

        is_ood = False
        rejection_reason = ""
        if free_energy > free_energy_threshold:
            is_ood = True
            rejection_reason = "OOD_HIGH_FREE_ENERGY"
        elif top_conf < min_confidence:
            is_ood = True
            rejection_reason = "LOW_CALIBRATED_CONFIDENCE"
        elif ood_keyword_hit and free_energy > (free_energy_threshold - 1.0):
            is_ood = True
            rejection_reason = "OOD_DOMAIN_MISMATCH"

        return CalibratedPrediction(
            candidates=tuple(str(c) for c in candidates),
            probabilities=tuple(round(p, 8) for p in probs),
            top_candidate=top_cand,
            top_confidence=round(top_conf, 8),
            logsumexp=round(lse, 8),
            free_energy=round(free_energy, 8),
            temperature=temperature,
            is_ood=is_ood,
            rejection_reason=rejection_reason,
            diagnostics=tuple(diagnostics),
        )
