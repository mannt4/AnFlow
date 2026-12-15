"""Copilot v2.1 Deterministic Derived Computation Layer (`compute_metrics`).

Design Guarantees (ADR-002 v2.1):
- 0% LLM Arithmetic: every sum, diff, percentage ratio, period-over-period change,
  daily average, multiply, and divide runs strictly in Python `Decimal` (`$0`, `<1ms`,
  0 DB calls).
- Batched Sequential Evaluation: supports multiple named metrics in ONE tool call,
  allowing later steps to reference earlier verified outputs via `$step_name`
  (e.g. `sav_inv = sum(DCOM, Rakuten)` -> `sav_rate = ratio_pct($sav_inv, salary)`).
- Grounded-Operand Verification Gate (Anti-Number-Laundering): every literal numeric
  operand MUST exist in prior `grounded_observations`, `working_memory`, `temporal_anchor`,
  explicit user-stated numbers in `sanitized_question`, or allowed scale/calendar divisors.
  Any operation with an ungrounded operand is rejected with diagnostic feedback and its
  numbers are NEVER injected into `grounded_observations`.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.numeric_guard import (
    _collect_grounded_decimals,
    _expand_allowed_equivalents,
    _to_decimal_safe,
)

MetricOp = Literal[
    "sum",
    "diff",
    "ratio_pct",
    "pct_change",
    "avg_per_day",
    "divide",
    "multiply",
    "apply_pct",
]

_ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"JPY", "VND", "KRW"})
_UNIVERSAL_SAFE_CONSTANTS: frozenset[Decimal] = frozenset(
    {Decimal("0"), Decimal("1"), Decimal("100")}
)
_PERIOD_DIVISOR_CONSTANTS: frozenset[Decimal] = frozenset(
    {
        Decimal("7"),
        Decimal("12"),
        Decimal("14"),
        Decimal("28"),
        Decimal("29"),
        Decimal("30"),
        Decimal("31"),
        Decimal("52"),
        Decimal("365"),
        Decimal("366"),
    }
)

_QUESTION_MULTIPLIER_RE = re.compile(
    r"(?<!\d)([+-]?\d+(?:[.,]\d+)?)\s*(man|vạn|万|triệu|tr|nghìn|ngàn|k)(?![a-zA-Z\u00C0-\u024F])",
    re.IGNORECASE,
)
_QUESTION_NUMBER_RE = re.compile(
    r"(?<!\d)[+-]?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?|(?<!\d)[+-]?\d+(?:[.,]\d+)?"
)
_QUESTION_PERCENT_RE = re.compile(
    r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:%|(?:phần\s*trăm|percent)\b)",
    re.IGNORECASE,
)
_CURRENCY_SYMBOL_MAP: dict[str, str] = {
    "¥": "JPY",
    "￥": "JPY",
    "₫": "VND",
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₩": "KRW",
}
_CURRENCY_CODE_RE = re.compile(r"\b(JPY|VND|USD|EUR|GBP|KRW|SGD)\b", re.IGNORECASE)


def _fmt_metric_value(value: Decimal, unit: str | None, op: MetricOp, base_currency: str) -> str:
    """Format a computed Decimal cleanly for human prose & numeric_guard hints."""
    u = (unit or "").strip()
    u_upper = u.upper()
    if op in ("ratio_pct", "pct_change") or u == "%":
        rounded = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        sign = "+" if op == "pct_change" and rounded > 0 else ""
        txt = f"{rounded:.1f}"
        if txt.endswith(".0"):
            txt = txt[:-2]
        return f"{sign}{txt}%"

    per_day = op == "avg_per_day" or u_upper.endswith("/DAY") or u.lower().endswith("/ngày")
    ccy = u_upper.split("/")[0] if u_upper else base_currency.upper()
    if ccy in ("COUNT", "TX", "DAYS", "RATIO", "X"):
        if value == value.to_integral_value():
            return f"{int(value):,}"
        return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"

    if ccy not in ("JPY", "VND", "USD", "EUR", "KRW", "GBP", "SGD"):
        ccy = base_currency.upper()

    sign = "-" if value < 0 else ""
    av = abs(value)
    if ccy in _ZERO_DECIMAL_CURRENCIES:
        rounded_m = av.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded_m:,.0f}"
    else:
        rounded_m = av.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded_m:,.2f}"

    sym = {"JPY": "¥", "VND": "₫", "USD": "$", "EUR": "€", "KRW": "₩", "GBP": "£"}.get(ccy)
    formatted = f"{sign}{sym}{num_str}" if sym else f"{sign}{num_str} {ccy}"
    return f"{formatted}/day" if per_day else formatted


def _extract_question_numbers(question: str | None) -> set[Decimal]:
    """Extract explicit user-stated numbers (incl. man/triệu/k shorthand) for hypotheticals."""
    found: set[Decimal] = set()
    if not question:
        return found

    for m in _QUESTION_MULTIPLIER_RE.finditer(question):
        raw_num = m.group(1).replace(",", ".")
        unit = m.group(2).lower()
        try:
            base = Decimal(raw_num)
        except InvalidOperation:
            continue
        if unit in ("man", "vạn", "万"):
            mult = Decimal("10000")
        elif unit in ("triệu", "tr"):
            mult = Decimal("1000000")
        else:
            mult = Decimal("1000")
        val = abs(base * mult)
        if val.is_finite():
            found.add(val)
            found.add(abs(base))

    for m in _QUESTION_NUMBER_RE.finditer(question):
        parsed = _to_decimal_safe(m.group(0))
        if parsed is not None and parsed.is_finite():
            found.add(abs(parsed))
    return found


def _extract_question_pct_factors(question: str | None) -> set[Decimal]:
    """Derive safe What-if % factors (N/100, (100-N)/100, (100+N)/100) for compute_metrics."""
    factors: set[Decimal] = set()
    if not question:
        return factors
    for m in _QUESTION_PERCENT_RE.finditer(question):
        parsed = _to_decimal_safe(m.group(1))
        if parsed is None or not parsed.is_finite():
            continue
        pct = abs(parsed)
        if pct <= Decimal("0") or pct > Decimal("1000"):
            continue
        factors.add(pct)
        factors.add((pct / Decimal("100")).normalize())
        if pct <= Decimal("100"):
            rem = Decimal("100") - pct
            factors.add(rem)
            factors.add((rem / Decimal("100")).normalize())
        inc = Decimal("100") + pct
        factors.add(inc)
        factors.add((inc / Decimal("100")).normalize())
    return factors


def _is_operand_grounded(
    value: Decimal,
    *,
    base_values: set[Decimal],
    expanded_values: set[Decimal],
    allow_period_constants: bool = False,
) -> bool:
    """Strictly verify a literal operand exists in grounded sources (anti-laundering)."""
    av = abs(value)
    if av in _UNIVERSAL_SAFE_CONSTANTS:
        return True
    if allow_period_constants and av in _PERIOD_DIVISOR_CONSTANTS:
        return True
    if av in expanded_values:
        return True

    # Allow only tight display-rounding equivalence (never loose percentages or arbitrary drift)
    tol = Decimal("0.5") if av >= Decimal("100") else Decimal("0.05")
    return any(abs(av - bv) <= tol for bv in base_values)


class MetricOperationSpec(BaseModel):
    """One deterministic Python Decimal operation inside a `compute_metrics` batch."""

    name: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=120)
    op: MetricOp
    values: list[str | int | float | Decimal] = Field(default_factory=list)
    a: str | int | float | Decimal | None = None
    b: str | int | float | Decimal | None = None
    numerator: str | int | float | Decimal | None = None
    denominator: str | int | float | Decimal | None = None
    old_value: str | int | float | Decimal | None = None
    new_value: str | int | float | Decimal | None = None
    days: str | int | float | Decimal | None = None
    pct: str | int | float | Decimal | None = None
    currencies: list[str] = Field(default_factory=list)
    unit: str | None = Field(default=None, max_length=32)


class ComputedMetricItem(BaseModel):
    """Single verified deterministic metric result safe to cite in prose."""

    name: str
    label: str
    op: MetricOp
    value: str
    formatted: str
    unit: str
    formula: str


class RejectedMetricItem(BaseModel):
    """Rejected operation diagnostic (NEVER inserted into `grounded_observations`)."""

    name: str
    op: MetricOp
    error: str
    ungrounded_operands: list[str] = Field(default_factory=list)


class ComputeMetricsOutcome(BaseModel):
    """Structured outcome separating verified grounded metrics from rejected diagnostics."""

    all_ok: bool
    verified_metrics: list[ComputedMetricItem] = Field(default_factory=list)
    rejected_operations: list[RejectedMetricItem] = Field(default_factory=list)
    formatted_hints: dict[str, str] = Field(default_factory=dict)

    def to_grounded_payload(self) -> dict[str, Any]:
        """Payload safe to store in `grounded_observations` (strictly verified values only)."""
        return {
            "verified_metrics": [m.model_dump(mode="json") for m in self.verified_metrics],
            "formatted_hints": dict(self.formatted_hints),
        }

    def to_tool_observation(self) -> dict[str, Any]:
        """Payload returned to the ReAct LLM (includes rejected diagnostics for self-repair)."""
        payload: dict[str, Any] = {
            "all_ok": self.all_ok,
            "verified_metrics": [m.model_dump(mode="json") for m in self.verified_metrics],
            "formatted_hints": dict(self.formatted_hints),
        }
        if self.rejected_operations:
            payload["rejected_operations"] = [
                r.model_dump(mode="json") for r in self.rejected_operations
            ]
            payload["diagnostic_hint"] = (
                "Some operations were rejected because one or more literal operands did not match "
                "any number from prior tool outputs or the user's question. Re-call "
                "compute_metrics "
                "using EXACT numbers from previous tool observations (or $step_name references)."
            )
        return payload


def _detect_currency_tag(raw: str) -> str | None:
    for sym, ccy in _CURRENCY_SYMBOL_MAP.items():
        if sym in raw:
            return ccy
    m = _CURRENCY_CODE_RE.search(raw)
    if m:
        return m.group(1).upper()
    return None


def _parse_operand(
    raw: Any,
    *,
    computed_vars: dict[str, Decimal],
    base_values: set[Decimal],
    expanded_values: set[Decimal],
    allow_period_constants: bool = False,
) -> tuple[Decimal | None, str | None, str | None, str | None]:
    """Resolve an operand (`$var` or literal number) and enforce operand grounding.

    Returns `(decimal_value, display_token, error_ungrounded_str, detected_currency)`.
    """
    if raw is None or isinstance(raw, bool):
        return None, None, "missing_operand", None

    detected_ccy: str | None = None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None, None, "empty_operand", None
        # Reference to an earlier verified step (`$step_name` or exact `step_name`)
        if s.startswith("$"):
            ref_key = s[1:].strip()
            if ref_key in computed_vars:
                return computed_vars[ref_key], f"${ref_key}", None, None
            return None, s, f"unknown_reference:{s}", None
        if s in computed_vars:
            return computed_vars[s], f"${s}", None, None
        detected_ccy = _detect_currency_tag(s)
        # Strip optional currency symbols/ISO codes/percent suffix if model passed e.g. "¥50,000" or
        # "500000 VND"
        cleaned = _CURRENCY_CODE_RE.sub("", s)
        cleaned = re.sub(r"[¥￥₫$€£₩%]", "", cleaned).strip()
        dec = _to_decimal_safe(cleaned)
        if dec is None or not dec.is_finite():
            return None, s, f"invalid_number:{s}", detected_ccy
    elif isinstance(raw, Decimal):
        dec = raw
        if not dec.is_finite():
            return None, str(raw), f"non_finite:{raw}", None
    elif isinstance(raw, (int, float)):
        try:
            dec = Decimal(str(raw))
            if not dec.is_finite():
                return None, str(raw), f"non_finite:{raw}", None
        except InvalidOperation:
            return None, str(raw), f"invalid_number:{raw}", None
    else:
        return None, str(raw), f"unsupported_operand:{raw}", None

    if not _is_operand_grounded(
        dec,
        base_values=base_values,
        expanded_values=expanded_values,
        allow_period_constants=allow_period_constants,
    ):
        return None, str(dec), str(dec), detected_ccy
    return dec, str(dec), None, detected_ccy


def execute_compute_metrics(
    *,
    operations: list[dict[str, Any] | MetricOperationSpec],
    grounded_sources: Any,
    sanitized_question: str | None = None,
    base_currency: str = "JPY",
) -> ComputeMetricsOutcome:
    """Execute a batch of Python `Decimal` operations with Grounded-Operand Verification."""
    base_values: set[Decimal] = set()
    _collect_grounded_decimals(grounded_sources, base_values)
    base_values.update(_extract_question_numbers(sanitized_question))
    base_values.update(_extract_question_pct_factors(sanitized_question))
    expanded_values = _expand_allowed_equivalents(base_values)

    verified: list[ComputedMetricItem] = []
    rejected: list[RejectedMetricItem] = []
    formatted_hints: dict[str, str] = {}
    computed_vars: dict[str, Decimal] = {}
    computed_currencies: dict[str, str] = {}

    for idx, raw_spec in enumerate(operations[:12]):
        try:
            spec = (
                raw_spec
                if isinstance(raw_spec, MetricOperationSpec)
                else MetricOperationSpec.model_validate(raw_spec)
            )
        except Exception as exc:
            rejected.append(
                RejectedMetricItem(
                    name=f"op_{idx + 1}",
                    op="sum",
                    error=f"Invalid operation schema: {exc}",
                )
            )
            continue

        op = spec.op
        label = (spec.label or spec.name).strip()
        bad_ops: list[str] = []
        seen_currencies: set[str] = {
            c.strip().upper()
            for c in (spec.currencies or [])
            if isinstance(c, str) and len(c.strip()) == 3 and c.strip().isalpha()
        }

        def _res(
            raw_val: Any,
            *,
            allow_period: bool = False,
            _bad_ops: list[str] = bad_ops,
            _seen_currencies: set[str] = seen_currencies,
        ) -> tuple[Decimal | None, str | None]:
            val, tok, err, det_ccy = _parse_operand(
                raw_val,
                computed_vars=computed_vars,
                base_values=base_values,
                expanded_values=expanded_values,
                allow_period_constants=allow_period,
            )
            if err is not None:
                _bad_ops.append(err)
            if det_ccy:
                _seen_currencies.add(det_ccy)
            elif tok and tok.startswith("$"):
                ref_ccy = computed_currencies.get(tok[1:])
                if ref_ccy:
                    _seen_currencies.add(ref_ccy)
            return val, tok

        def _has_mixed_currencies(_seen_currencies: set[str] = seen_currencies) -> bool:
            return len(_seen_currencies) > 1

        result_val: Decimal | None = None
        formula = ""
        eff_unit = spec.unit

        if op == "sum":
            raw_vals = list(spec.values)
            if not raw_vals and spec.a is not None and spec.b is not None:
                raw_vals = [spec.a, spec.b]
            if len(raw_vals) < 1:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name, op=op, error="sum requires at least 1 value in `values`"
                    )
                )
                continue
            resolved_nums: list[Decimal] = []
            toks: list[str] = []
            for rv in raw_vals:
                v, t = _res(rv)
                if v is not None and t is not None:
                    resolved_nums.append(v)
                    toks.append(t)
            if bad_ops:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded operand(s) in sum: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if _has_mixed_currencies():
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=(
                            f"Cannot sum mixed currencies ({', '.join(sorted(seen_currencies))}); "
                            f"use amounts converted to {base_currency.upper()}."
                        ),
                    )
                )
                continue
            result_val = sum(resolved_nums, Decimal("0"))
            formula = " + ".join(toks)
            eff_unit = eff_unit or (
                next(iter(seen_currencies)) if len(seen_currencies) == 1 else base_currency.upper()
            )

        elif op == "diff":
            raw_a = (
                spec.a
                if spec.a is not None
                else (
                    spec.new_value
                    if spec.new_value is not None
                    else (spec.values[0] if len(spec.values) >= 1 else None)
                )
            )
            raw_b = (
                spec.b
                if spec.b is not None
                else (
                    spec.old_value
                    if spec.old_value is not None
                    else (spec.values[1] if len(spec.values) >= 2 else None)
                )
            )
            va, ta = _res(raw_a)
            vb, tb = _res(raw_b)
            if bad_ops or va is None or vb is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in diff: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if _has_mixed_currencies():
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=(
                            "Cannot subtract mixed currencies "
                            f"({', '.join(sorted(seen_currencies))}); "
                            f"use amounts converted to {base_currency.upper()}."
                        ),
                    )
                )
                continue
            result_val = va - vb
            formula = f"{ta} - {tb}"
            eff_unit = eff_unit or (
                next(iter(seen_currencies)) if len(seen_currencies) == 1 else base_currency.upper()
            )

        elif op == "ratio_pct":
            raw_num = (
                spec.numerator
                if spec.numerator is not None
                else (
                    spec.a
                    if spec.a is not None
                    else (spec.values[0] if len(spec.values) >= 1 else None)
                )
            )
            raw_den = (
                spec.denominator
                if spec.denominator is not None
                else (
                    spec.b
                    if spec.b is not None
                    else (spec.values[1] if len(spec.values) >= 2 else None)
                )
            )
            vn, tn = _res(raw_num)
            vd, td = _res(raw_den, allow_period=True)
            if bad_ops or vn is None or vd is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in ratio_pct: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if vd == Decimal("0"):
                rejected.append(
                    RejectedMetricItem(name=spec.name, op=op, error="Division by zero in ratio_pct")
                )
                continue
            result_val = ((vn * Decimal("100")) / vd).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            formula = f"({tn} / {td}) * 100%"
            eff_unit = "%"

        elif op == "pct_change":
            raw_old = (
                spec.old_value
                if spec.old_value is not None
                else (
                    spec.b
                    if spec.b is not None
                    else (spec.values[0] if len(spec.values) >= 2 else None)
                )
            )
            raw_new = (
                spec.new_value
                if spec.new_value is not None
                else (
                    spec.a
                    if spec.a is not None
                    else (spec.values[1] if len(spec.values) >= 2 else None)
                )
            )
            v_old, t_old = _res(raw_old)
            v_new, t_new = _res(raw_new)
            if bad_ops or v_old is None or v_new is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in pct_change: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if _has_mixed_currencies():
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=(
                            f"Cannot compute pct_change across mixed currencies "
                            f"({', '.join(sorted(seen_currencies))})."
                        ),
                    )
                )
                continue
            if v_old == Decimal("0"):
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name, op=op, error="Baseline old_value is zero in pct_change"
                    )
                )
                continue
            result_val = (((v_new - v_old) * Decimal("100")) / abs(v_old)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            formula = f"(({t_new} - {t_old}) / {t_old}) * 100%"
            eff_unit = "%"

        elif op == "avg_per_day":
            raw_tot = (
                spec.numerator
                if spec.numerator is not None
                else (
                    spec.a
                    if spec.a is not None
                    else (spec.values[0] if len(spec.values) >= 1 else None)
                )
            )
            raw_days = (
                spec.days
                if spec.days is not None
                else (
                    spec.denominator
                    if spec.denominator is not None
                    else (
                        spec.b
                        if spec.b is not None
                        else (spec.values[1] if len(spec.values) >= 2 else None)
                    )
                )
            )
            vt, tt = _res(raw_tot)
            vd, td = _res(raw_days, allow_period=True)
            if bad_ops or vt is None or vd is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in avg_per_day: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if vd <= Decimal("0"):
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name, op=op, error="days must be > 0 in avg_per_day"
                    )
                )
                continue
            result_val = (vt / vd).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            formula = f"{tt} / {td} days"
            eff_unit = eff_unit or f"{base_currency.upper()}/day"

        elif op == "divide":
            raw_num = (
                spec.numerator
                if spec.numerator is not None
                else (
                    spec.a
                    if spec.a is not None
                    else (spec.values[0] if len(spec.values) >= 1 else None)
                )
            )
            raw_den = (
                spec.denominator
                if spec.denominator is not None
                else (
                    spec.b
                    if spec.b is not None
                    else (spec.values[1] if len(spec.values) >= 2 else None)
                )
            )
            vn, tn = _res(raw_num)
            vd, td = _res(raw_den, allow_period=True)
            if bad_ops or vn is None or vd is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in divide: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            if vd == Decimal("0"):
                rejected.append(
                    RejectedMetricItem(name=spec.name, op=op, error="Division by zero in divide")
                )
                continue
            result_val = (vn / vd).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            formula = f"{tn} / {td}"
            eff_unit = eff_unit or "ratio"

        elif op == "multiply":
            raw_vals = list(spec.values)
            if not raw_vals and spec.a is not None and spec.b is not None:
                raw_vals = [spec.a, spec.b]
            if len(raw_vals) < 2:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name, op=op, error="multiply requires at least 2 values"
                    )
                )
                continue
            resolved_nums = []
            toks = []
            for pos, rv in enumerate(raw_vals):
                v, t = _res(rv, allow_period=(pos > 0))
                if v is not None and t is not None:
                    resolved_nums.append(v)
                    toks.append(t)
            if bad_ops:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded operand(s) in multiply: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            prod = Decimal("1")
            for n in resolved_nums:
                prod *= n
            result_val = prod.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            formula = " * ".join(toks)
            eff_unit = eff_unit or base_currency.upper()

        elif op == "apply_pct":
            raw_base = (
                spec.a
                if spec.a is not None
                else (
                    spec.old_value
                    if spec.old_value is not None
                    else (spec.values[0] if len(spec.values) >= 1 else None)
                )
            )
            raw_pct = (
                spec.pct
                if spec.pct is not None
                else (
                    spec.b
                    if spec.b is not None
                    else (spec.values[1] if len(spec.values) >= 2 else None)
                )
            )
            v_base, t_base = _res(raw_base)
            v_pct, t_pct = _res(raw_pct)
            if bad_ops or v_base is None or v_pct is None:
                rejected.append(
                    RejectedMetricItem(
                        name=spec.name,
                        op=op,
                        error=f"Ungrounded or missing operand(s) in apply_pct: {bad_ops}",
                        ungrounded_operands=bad_ops,
                    )
                )
                continue
            result_val = (v_base * (Decimal("100") + v_pct) / Decimal("100")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            sign = "+" if v_pct >= 0 else ""
            formula = f"{t_base} * (100 {sign}{t_pct}%) / 100"
            eff_unit = eff_unit or (
                next(iter(seen_currencies)) if len(seen_currencies) == 1 else base_currency.upper()
            )

        if result_val is not None:
            computed_vars[spec.name] = result_val
            if eff_unit and eff_unit.upper() in ("JPY", "VND", "USD", "EUR", "GBP", "KRW", "SGD"):
                computed_currencies[spec.name] = eff_unit.upper()
            fmt = _fmt_metric_value(result_val, eff_unit, op, base_currency)
            item = ComputedMetricItem(
                name=spec.name,
                label=label,
                op=op,
                value=str(result_val),
                formatted=fmt,
                unit=eff_unit or base_currency.upper(),
                formula=formula,
            )
            verified.append(item)
            formatted_hints[spec.name] = fmt

    return ComputeMetricsOutcome(
        all_ok=len(rejected) == 0 and len(verified) > 0,
        verified_metrics=verified,
        rejected_operations=rejected,
        formatted_hints=formatted_hints,
    )
