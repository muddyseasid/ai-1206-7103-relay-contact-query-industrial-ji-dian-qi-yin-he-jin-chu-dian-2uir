"""Guard service blocking unsafe Ag/AgNi substitution and validating half-open UTC windows."""

from datetime import datetime, timezone

from relay_contact_query.arc_current_norm.contracts import NormalizedRelaySpec
from .contracts import (
    GuardVerdict,
    InductiveGuardError,
    PolicyWindow,
    WindowConflict,
    WindowConflictReport,
)


def parse_utc_timestamp(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp string (Z or explicit offset) and normalize to UTC."""
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        raise InductiveGuardError("timestamp must be a non-empty ISO-8601 string")
    text = raw_ts.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InductiveGuardError(f"invalid ISO-8601 timestamp: {raw_ts}") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class InductiveLoadGuardService:
    """Enforces inductive arc safety guardrails and strict half-open UTC policy windows."""

    def __init__(self, initial_config_hash: str = "seed-v0") -> None:
        self._active_config_hash: str = initial_config_hash
        self._window_cache: dict[str, tuple[PolicyWindow, ...]] = {}
        self._verdict_cache: dict[tuple[object, ...], GuardVerdict] = {}
        self._invalidation_count: int = 0

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self._active_config_hash,
            "window_cache_size": len(self._window_cache),
            "verdict_cache_size": len(self._verdict_cache),
            "invalidation_count": self._invalidation_count,
        }

    def invalidate_cache(self, new_config_hash: str | None = None) -> dict[str, object]:
        cleared_windows = len(self._window_cache)
        cleared_verdicts = len(self._verdict_cache)
        self._window_cache.clear()
        self._verdict_cache.clear()
        if new_config_hash:
            self._active_config_hash = new_config_hash
        self._invalidation_count += 1
        return {
            "module": "inductive_load_guard",
            "cleared_windows": cleared_windows,
            "cleared_verdicts": cleared_verdicts,
            "active_config_hash": self._active_config_hash,
            "invalidation_count": self._invalidation_count,
        }

    def compile_windows(
        self,
        raw_windows: list[dict[str, object]],
        config_hash: str | None = None,
    ) -> tuple[PolicyWindow, ...]:
        cfg_hash = config_hash or self._active_config_hash
        cached = self._window_cache.get(cfg_hash)
        if cached is not None:
            return cached

        compiled: list[PolicyWindow] = []
        for idx, item in enumerate(raw_windows):
            if not isinstance(item, dict):
                raise InductiveGuardError(f"policy window at index {idx} must be a dict")
            policy_id = str(item.get("policy_id", "")).strip()
            if not policy_id:
                raise InductiveGuardError(f"policy_id missing at index {idx}")
            scope = str(item.get("scope", "ALL")).strip().upper() or "ALL"
            start_dt = parse_utc_timestamp(str(item.get("start_utc", "")))
            end_dt = parse_utc_timestamp(str(item.get("end_utc", "")))
            if start_dt >= end_dt:
                raise InductiveGuardError(
                    f"policy window {policy_id} must satisfy start_utc < end_utc for half-open [start, end)"
                )
            blocked = tuple(str(a).strip() for a in (item.get("blocked_alloys") or []) if str(a).strip())
            min_current = float(item.get("min_current_a", 0.0))
            recommended = str(item.get("recommended_alloy", "AgSnO2")).strip() or "AgSnO2"
            reason = str(item.get("reason", "")).strip()
            compiled.append(
                PolicyWindow(
                    policy_id=policy_id,
                    scope=scope,
                    start_utc=start_dt,
                    end_utc=end_dt,
                    blocked_alloys=blocked,
                    min_current_a=min_current,
                    recommended_alloy=recommended,
                    reason=reason,
                )
            )

        compiled.sort(key=lambda w: (w.scope, w.start_utc, w.end_utc, w.policy_id))
        result = tuple(compiled)
        self._window_cache[cfg_hash] = result
        return result

    def detect_window_conflicts(
        self,
        raw_windows: list[dict[str, object]] | tuple[PolicyWindow, ...],
        config_hash: str | None = None,
    ) -> WindowConflictReport:
        if raw_windows and isinstance(raw_windows[0], PolicyWindow):
            windows = tuple(raw_windows)  # type: ignore[arg-type]
        else:
            windows = self.compile_windows(raw_windows, config_hash=config_hash)  # type: ignore[arg-type]

        conflicts: list[WindowConflict] = []
        n = len(windows)
        for i in range(n):
            for j in range(i + 1, n):
                a, b = windows[i], windows[j]
                if a.scope != b.scope and "ALL" not in {a.scope, b.scope}:
                    continue
                overlap_start = max(a.start_utc, b.start_utc)
                overlap_end = min(a.end_utc, b.end_utc)
                if overlap_start < overlap_end:
                    conflicts.append(
                        WindowConflict(
                            scope=a.scope if a.scope == b.scope else f"{a.scope}/{b.scope}",
                            policy_a=a.policy_id,
                            policy_b=b.policy_id,
                            overlap_start_utc=overlap_start.isoformat(),
                            overlap_end_utc=overlap_end.isoformat(),
                        )
                    )
        return WindowConflictReport(
            valid=len(conflicts) == 0,
            window_count=n,
            conflicts=tuple(conflicts),
        )

    def evaluate(
        self,
        spec: NormalizedRelaySpec,
        policy_config: dict[str, object],
        eval_time_utc: str | None = None,
        config_hash: str | None = None,
    ) -> GuardVerdict:
        cfg_hash = config_hash or self._active_config_hash
        eval_dt = parse_utc_timestamp(eval_time_utc) if eval_time_utc else datetime(2026, 8, 1, tzinfo=timezone.utc)
        cache_key = (
            cfg_hash,
            spec.alloy_grade,
            spec.utilization_category,
            spec.rated_current_a,
            spec.is_inductive,
            spec.is_motor_duty,
            spec.arc_energy_limit_mj,
            eval_dt.isoformat(),
        )
        cached = self._verdict_cache.get(cache_key)
        if cached is not None:
            return GuardVerdict(
                allowed=cached.allowed,
                status_code=cached.status_code,
                evaluated_alloy=cached.evaluated_alloy,
                recommended_alloy=cached.recommended_alloy,
                utilization_category=cached.utilization_category,
                rated_current_a=cached.rated_current_a,
                matched_policy_ids=cached.matched_policy_ids,
                reason_codes=cached.reason_codes,
                config_hash=cached.config_hash,
                cache_hit=True,
            )

        raw_windows = list(policy_config.get("policy_windows") or [])  # type: ignore[arg-type]
        windows = self.compile_windows(raw_windows, config_hash=cfg_hash)
        conflict_report = self.detect_window_conflicts(windows, config_hash=cfg_hash)

        alloy_profiles: dict[str, dict[str, object]] = dict(policy_config.get("alloy_profiles") or {})  # type: ignore[arg-type]
        rohs_strict = bool(policy_config.get("rohs_cadmium_strict", False))

        active_matches = [
            w for w in windows
            if w.contains(eval_dt) and (w.scope == spec.utilization_category or w.scope == "ALL")
        ]
        matched_ids = tuple(w.policy_id for w in active_matches)
        reason_codes: list[str] = []
        allowed = True
        status_code = "ALLOWED"
        recommended = spec.alloy_grade

        active_conflicts = [
            c for c in conflict_report.conflicts
            if parse_utc_timestamp(c.overlap_start_utc) <= eval_dt < parse_utc_timestamp(c.overlap_end_utc)
            and (spec.utilization_category in c.scope or "ALL" in c.scope)
        ]
        if active_conflicts:
            allowed = False
            status_code = "BLOCKED_POLICY_WINDOW_CONFLICT"
            reason_codes.append("OVERLAPPING_POLICY_WINDOW")
            recommended = "AgSnO2"

        current_val = spec.rated_current_a if spec.rated_current_a is not None else 0.0
        eff_recommend = "AgW" if current_val > 40.0 else "AgSnO2"

        if spec.alloy_grade == "Ag":
            if spec.utilization_category in {"DC-13", "AC-3"} or spec.is_motor_duty or (
                spec.is_inductive and current_val > 2.0
            ):
                allowed = False
                status_code = "BLOCKED_SOFT_SILVER_INDUCTIVE"
                reason_codes.append("SOFT_SILVER_WELD_RISK")
                recommended = eff_recommend

        elif spec.alloy_grade == "AgNi":
            profile = alloy_profiles.get("AgNi", {})
            max_dc = float(profile.get("max_dc_inductive_a", 8.0))
            max_ac = float(profile.get("max_ac_motor_a", 12.0))
            max_mj = float(profile.get("max_arc_energy_mj", 45.0))
            if (
                (spec.utilization_category == "DC-13" and current_val > max_dc)
                or (spec.is_motor_duty and current_val >= max_ac)
                or (spec.is_inductive and spec.arc_energy_limit_mj > max_mj)
            ):
                allowed = False
                status_code = "BLOCKED_AGNI_WELD_RISK"
                reason_codes.append("AGNI_LOW_ARC_RESISTANCE")
                recommended = eff_recommend

        elif spec.alloy_grade == "AgCdO" and rohs_strict:
            allowed = False
            status_code = "BLOCKED_ROHS_CADMIUM"
            reason_codes.append("ROHS_CADMIUM_PROHIBITED")
            recommended = eff_recommend

        for win in active_matches:
            if spec.alloy_grade in win.blocked_alloys and current_val >= win.min_current_a:
                allowed = False
                if status_code == "ALLOWED":
                    status_code = "BLOCKED_BY_POLICY_WINDOW"
                reason_codes.append(f"POLICY_WINDOW:{win.policy_id}")
                recommended = win.recommended_alloy

        if spec.alloy_grade == "UNKNOWN":
            allowed = False
            status_code = "BLOCKED_UNKNOWN_ALLOY"
            reason_codes.append("UNIDENTIFIED_CONTACT_ALLOY")
            recommended = eff_recommend

        verdict = GuardVerdict(
            allowed=allowed,
            status_code=status_code,
            evaluated_alloy=spec.alloy_grade,
            recommended_alloy=recommended,
            utilization_category=spec.utilization_category,
            rated_current_a=spec.rated_current_a,
            matched_policy_ids=matched_ids,
            reason_codes=tuple(dict.fromkeys(reason_codes)),
            config_hash=cfg_hash,
            cache_hit=False,
        )
        self._verdict_cache[cache_key] = verdict
        return verdict
