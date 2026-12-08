"""Service for normalizing silver contact nicknames, contact forms, and arc energy limits."""

import re

from relay_contact_query.contact_query_parser.contracts import ParsedQuery
from .contracts import AlloyProfileSpec, ArcNormalizationError, NormalizedRelaySpec

_ALLOY_ALIAS_RULES: tuple[tuple[str, str, bool, float, tuple[str, ...]], ...] = (
    (
        "AgSnO2",
        "Silver Tin Oxide",
        False,
        0.96,
        (
            "agsno2in2o3",
            "agsno2",
            "agsno",
            "无镉银氧化锡",
            "氧化锡铟银",
            "银氧化锡",
            "氧化锡银",
            "银锡",
        ),
    ),
    (
        "AgCdO",
        "Silver Cadmium Oxide",
        True,
        0.92,
        (
            "agcdo15",
            "agcdo12",
            "agcdo10",
            "agcdo",
            "银氧化镉",
            "氧化镉银",
            "镉银",
            "银镉",
        ),
    ),
    (
        "AgW",
        "Silver Tungsten",
        False,
        0.98,
        (
            "agwc",
            "agw70",
            "agw50",
            "agw",
            "耐弧钨银",
            "银钨",
            "钨银",
        ),
    ),
    (
        "AgNi",
        "Silver Nickel",
        False,
        0.54,
        (
            "agni20",
            "agni15",
            "agni10",
            "agni0.15",
            "agni",
            "细晶银镍",
            "镍银合金",
            "银镍",
        ),
    ),
    (
        "Ag",
        "Fine Pure Silver",
        False,
        0.22,
        (
            "finesilver",
            "ag999",
            "纯银",
            "软银",
            "细银",
            "足银",
        ),
    ),
)

_CURRENT_RE = re.compile(r"(?<![A-Za-z0-9])(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(kA|mA|A)(?![A-Za-z0-9])", re.IGNORECASE)
_VOLTAGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(kV|VDC|VAC|V)(?:\s*(DC|AC))?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_FORM_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d+NO\d+NC|\d+NO|\d+NC|[1-4]C|[1-4]A|[1-4]B|SPDT|DPDT|3PDT|4PDT)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_CAT_RE = re.compile(r"\b(DC-?13|DC-?12|DC-?1|AC-?15|AC-?3|AC-?1)\b", re.IGNORECASE)
_SUBSPEC_RE = re.compile(r"\b(Ag(?:SnO2In2O3|SnO2|CdO\d*|Ni\d*(?:\.\d+)?|W\d*|WC|999))\b", re.IGNORECASE)

_CATEGORY_ARC_FACTOR: dict[str, tuple[float, float]] = {
    "DC-13": (2.20, 18.0),
    "DC-12": (1.55, 7.5),
    "DC-1": (1.15, 2.0),
    "AC-3": (1.45, 11.0),
    "AC-15": (1.15, 6.5),
    "AC-1": (0.85, 1.5),
    "UNKNOWN": (1.30, 5.0),
}


def _parse_numeric(raw: str) -> float:
    return float(raw.replace(",", ""))


class ArcCurrentNormService:
    """Normalizes electrical specs and contact alloy aliases from parsed relay queries."""

    def resolve_alloy(self, text: str) -> AlloyProfileSpec | None:
        compact = re.sub(r"\s+", "", text).lower()
        for grade, family, cadmium, weld_idx, aliases in _ALLOY_ALIAS_RULES:
            for alias in aliases:
                if alias in compact:
                    return AlloyProfileSpec(
                        alloy_grade=grade,
                        family_name=family,
                        matched_alias=alias,
                        is_cadmium_bearing=cadmium,
                        weld_resistance_index=weld_idx,
                    )
        # Standalone "Ag" token (e.g. "Ag 30A")
        if re.search(r"(?<![A-Za-z])Ag(?![A-Za-z])", text):
            return AlloyProfileSpec(
                alloy_grade="Ag",
                family_name="Fine Pure Silver",
                matched_alias="Ag",
                is_cadmium_bearing=False,
                weld_resistance_index=0.22,
            )
        return None

    def _extract_current_a(self, text: str, diagnostics: list[str]) -> float | None:
        matches = list(_CURRENT_RE.finditer(text))
        if not matches:
            return None
        val = _parse_numeric(matches[0].group(1))
        unit = matches[0].group(2).lower()
        if unit == "ka":
            val *= 1000.0
        elif unit == "ma":
            val /= 1000.0
        if val <= 0.0 or val > 5000.0:
            diagnostics.append("OUT_OF_RANGE_CURRENT")
            return None
        return round(val, 4)

    def _extract_voltage(self, text: str, diagnostics: list[str]) -> tuple[float | None, str]:
        matches = list(_VOLTAGE_RE.finditer(text))
        if not matches:
            if "直流" in text or "DC" in text.upper():
                return None, "DC"
            if "交流" in text or "AC" in text.upper():
                return None, "AC"
            return None, "UNKNOWN"

        val = _parse_numeric(matches[0].group(1))
        unit = matches[0].group(2).upper()
        trailing = (matches[0].group(3) or "").upper()
        if unit == "KV":
            val *= 1000.0
        if val <= 0.0 or val > 35000.0:
            diagnostics.append("OUT_OF_RANGE_VOLTAGE")
            val_out = None
        else:
            val_out = round(val, 4)

        if "DC" in unit or trailing == "DC" or "直流" in text:
            polarity = "DC"
        elif "AC" in unit or trailing == "AC" or "交流" in text:
            polarity = "AC"
        else:
            polarity = "UNKNOWN"
        return val_out, polarity

    def _extract_contact_form(self, text: str) -> tuple[str, bool]:
        double_break = any(kw in text for kw in ("双断点", "桥式", "double-break", "bridge"))
        match = _FORM_RE.search(text)
        if not match:
            return ("BRIDGE-UNSPECIFIED" if double_break else "UNSPECIFIED"), double_break
        form = match.group(1).upper()
        return form, double_break

    def _classify_category(
        self,
        text: str,
        polarity: str,
        current_a: float | None,
        load_hint: str | None,
    ) -> tuple[str, bool, bool, str]:
        combined = f"{text} {load_hint or ''}".strip()
        upper = combined.upper()
        explicit = _CAT_RE.search(upper)
        is_motor = any(kw in combined for kw in ("电机", "启停", "马达", "motor", "inrush"))
        is_inductive = is_motor or any(
            kw in combined for kw in ("感性", "电磁阀", "线圈", "继电器负载", "接触器", "inductive", "solenoid")
        )
        is_resistive = any(kw in combined for kw in ("阻性", "纯阻", "加热丝", "resistive"))

        if explicit:
            raw_cat = explicit.group(1).upper()
            if "-" not in raw_cat:
                raw_cat = raw_cat[:2] + "-" + raw_cat[2:]
            eff_pol = "DC" if raw_cat.startswith("DC") else "AC"
            return raw_cat, raw_cat in {"DC-13", "AC-15", "AC-3"}, raw_cat == "AC-3", eff_pol

        eff_pol = polarity
        if eff_pol == "UNKNOWN":
            if "DC" in upper or "直流" in combined:
                eff_pol = "DC"
            elif "AC" in upper or "交流" in combined:
                eff_pol = "AC"

        if eff_pol == "DC":
            if is_inductive or (current_a is not None and current_a >= 10.0 and not is_resistive):
                return "DC-13", True, is_motor, "DC"
            if is_resistive:
                return "DC-1", False, False, "DC"
            return "DC-12", False, False, "DC"

        if eff_pol == "AC":
            if is_motor:
                return "AC-3", True, True, "AC"
            if is_inductive:
                return "AC-15", True, False, "AC"
            if is_resistive:
                return "AC-1", False, False, "AC"
            return "AC-15", True, False, "AC"

        if is_motor:
            return "AC-3", True, True, "AC"
        if is_inductive:
            return "DC-13" if "直流" in combined else "AC-15", True, False, eff_pol
        return "UNKNOWN", False, False, "UNKNOWN"

    def normalize(
        self,
        query: str | ParsedQuery,
        load_hint: str | None = None,
    ) -> NormalizedRelaySpec:
        if isinstance(query, ParsedQuery):
            text = query.normalized_text
        elif isinstance(query, str):
            text = " ".join(query.strip().split())
        else:
            raise ArcNormalizationError("query must be str or ParsedQuery")

        if not text:
            raise ArcNormalizationError("normalized query cannot be empty")

        diagnostics: list[str] = []
        alloy_profile = self.resolve_alloy(text)
        if alloy_profile is None:
            alloy_grade = "UNKNOWN"
            matched_alias = ""
            diagnostics.append("MISSING_ALLOY")
        else:
            alloy_grade = alloy_profile.alloy_grade
            matched_alias = alloy_profile.matched_alias
            if alloy_profile.is_cadmium_bearing:
                diagnostics.append("CADMIUM_RESTRICTION_NOTE")

        subspec_match = _SUBSPEC_RE.search(text)
        alloy_subspec = subspec_match.group(1) if subspec_match else alloy_grade

        current_a = self._extract_current_a(text, diagnostics)
        if current_a is None and "OUT_OF_RANGE_CURRENT" not in diagnostics:
            diagnostics.append("MISSING_CURRENT")

        voltage_v, polarity = self._extract_voltage(text, diagnostics)
        if polarity == "UNKNOWN":
            diagnostics.append("AMBIGUOUS_POLARITY")

        contact_form, is_double_break = self._extract_contact_form(text)
        category, is_inductive, is_motor, eff_polarity = self._classify_category(
            text, polarity, current_a, load_hint
        )

        v_eff = voltage_v if voltage_v is not None else (24.0 if eff_polarity == "DC" else 220.0)
        i_eff = current_a if current_a is not None else 5.0
        k_cat, base_tau_ms = _CATEGORY_ARC_FACTOR.get(category, (1.30, 5.0))
        k_break = 0.68 if is_double_break else 1.0
        arc_time_s = 0.0085 if eff_polarity == "DC" else 0.0042
        arc_energy_mj = round(0.5 * v_eff * i_eff * arc_time_s * k_cat * k_break * 1.15, 3)
        tau_ms = round(base_tau_ms * (1.25 if is_motor else 1.0), 3)

        return NormalizedRelaySpec(
            normalized_query=text,
            alloy_grade=alloy_grade,
            alloy_subspec=alloy_subspec,
            matched_alias=matched_alias,
            contact_form=contact_form,
            is_double_break=is_double_break,
            rated_current_a=current_a,
            rated_voltage_v=voltage_v,
            current_type=eff_polarity,
            utilization_category=category,
            is_inductive=is_inductive,
            is_motor_duty=is_motor,
            arc_energy_limit_mj=arc_energy_mj,
            inductive_tau_ms=tau_ms,
            diagnostics=tuple(diagnostics),
        )
