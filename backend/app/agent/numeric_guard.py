"""Deterministic Numeric Grounding Guardrail for AnFlow AI Copilot.

Ensures 0% hallucinated financial figures in LLM-synthesized responses:
- Recursively extracts every numeric `Decimal` returned by deterministic tools,
  precomputed Python deltas, Safe SQL rows, and Action Proposal previews.
- Scans the LLM answer for currency-prefixed, currency-suffixed, man/triệu multiplier,
  comma-grouped, and percentage numbers.
- Allows exact matches plus rounded display equivalents (integer JPY/VND, 1-2 decimal
  USD/EUR/percentages, and `man` / `triệu` / `k` shorthand).
- Flags any ungrounded figure so the orchestrator falls back safely to a clean
  deterministic localized summary and logs `numeric_guard_triggered=True`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

_NUMERIC_STR_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_EMBEDDED_NUM_RE = re.compile(r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?")

# Patterns extracting monetary / formatted / percentage claims from LLM prose
_PREFIX_CURRENCY_RE = re.compile(
    r"(?:¥|￥|₫|\$|€|£)\s*([+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_SUFFIX_CURRENCY_RE = re.compile(
    r"([+-]?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?|[+-]?\d+(?:[.,]\d+)?)\s*"
    r"(?:円|yên|yen|jpy|vnđ|vnd|₫|đ|usd|eur)\b",
    re.IGNORECASE,
)
_MULTIPLIER_RE = re.compile(
    r"([+-]?\d+(?:[.,]\d+)?)\s*(man|vạn|万|triệu|tr)(?![a-zA-Z\u00C0-\u024F])",
    re.IGNORECASE,
)
_COMMA_NUMBER_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+(?:\.\d+)?)\b")
_PERCENT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")


@dataclass(slots=True)
class NumericGuardResult:
    passed: bool
    checked_numbers: list[str] = field(default_factory=list)
    ungrounded_numbers: list[str] = field(default_factory=list)


def _to_decimal_safe(raw: str, *, is_vnd_dot: bool = False) -> Decimal | None:
    cleaned = raw.strip().lstrip("+")
    if not cleaned:
        return None
    if is_vnd_dot or re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "").replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", cleaned):
        cleaned = cleaned.replace(",", "")
    elif re.fullmatch(r"-?\d+,\d{1,2}", cleaned):
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        dec = Decimal(cleaned)
        return dec if dec.is_finite() else None
    except InvalidOperation:
        return None


_NON_GROUNDING_KEYS: frozenset[str] = frozenset(
    {
        "error",
        "warning",
        "rejected_operations",
        "ungrounded_operands",
        "diagnostic_hint",
        "sql",
        "validation_log",
    }
)


def _collect_grounded_decimals(obj: Any, acc: set[Decimal]) -> None:
    if obj is None or isinstance(obj, bool):
        return
    if isinstance(obj, Decimal):
        if obj.is_finite():
            acc.add(abs(obj))
        return
    if isinstance(obj, (int, float)):
        try:
            d = Decimal(str(obj))
            if d.is_finite():
                acc.add(abs(d))
        except InvalidOperation:
            pass
        return
    if isinstance(obj, str):
        stripped = obj.strip()
        if _NUMERIC_STR_RE.match(stripped):
            try:
                d = Decimal(stripped)
                if d.is_finite():
                    acc.add(abs(d))
            except InvalidOperation:
                pass
        else:
            # Also collect numeric values embedded inside SQL row strings or formatted fields
            for m in _EMBEDDED_NUM_RE.finditer(stripped):
                parsed = _to_decimal_safe(m.group(0))
                if parsed is not None:
                    acc.add(abs(parsed))
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            if str(key) in _NON_GROUNDING_KEYS:
                continue
            _collect_grounded_decimals(val, acc)
        return
    if isinstance(obj, (list, tuple, set)):
        for item in obj:
            _collect_grounded_decimals(item, acc)


def _expand_allowed_equivalents(base_values: set[Decimal]) -> set[Decimal]:
    """Expand grounded Decimals to allow integer, 1dp, 2dp, and shorthand rounding."""
    expanded: set[Decimal] = set()
    for val in base_values:
        if not val.is_finite():
            continue
        av = abs(val)
        expanded.add(av)
        try:
            expanded.add(av.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            expanded.add(av.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            expanded.add(av.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        except InvalidOperation:
            pass
    return expanded


def _is_grounded_value(
    candidate: Decimal,
    base_values: set[Decimal],
    expanded_values: set[Decimal],
    *,
    multiplier: Decimal = Decimal("1"),
    is_percentage: bool = False,
) -> bool:
    av = abs(candidate)
    if av in expanded_values:
        return True

    # Allow exact/rounded display match against base grounded values
    # For man (10,000) or triệu (1,000,000), LLM may round e.g. 148,500 -> 14.9 man (149,000)
    if multiplier > Decimal("1"):
        tol = multiplier * Decimal("0.05")  # 0.05 man = 500 yen; 0.05 triệu = 50k VND
    elif is_percentage:
        tol = Decimal("0.15")
    elif av >= Decimal("10"):
        tol = Decimal("1.0")
    else:
        tol = Decimal("0.02")

    return any(abs(av - bv) <= tol for bv in base_values)


def verify_grounded_numbers(
    answer_text: str,
    grounded_payload: Any,
    *,
    extra_allowed_numbers: list[Decimal] | None = None,
) -> NumericGuardResult:
    """Verify every monetary/formatted/percentage number in `answer_text` is grounded."""
    if not answer_text or not answer_text.strip():
        return NumericGuardResult(passed=True)

    base_values: set[Decimal] = set()
    _collect_grounded_decimals(grounded_payload, base_values)
    if extra_allowed_numbers:
        for num in extra_allowed_numbers:
            if num.is_finite():
                base_values.add(abs(num))

    expanded = _expand_allowed_equivalents(base_values)

    checked: list[str] = []
    ungrounded: list[str] = []
    seen_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in seen_spans)

    def _check_match(
        raw_match: str,
        num_str: str,
        span: tuple[int, int],
        *,
        multiplier: Decimal = Decimal("1"),
        is_vnd_dot: bool = False,
        is_percentage: bool = False,
    ) -> None:
        if _overlaps(span[0], span[1]):
            return
        seen_spans.append(span)
        dec = _to_decimal_safe(num_str, is_vnd_dot=is_vnd_dot)
        if dec is None:
            return
        scaled = dec * multiplier
        checked.append(raw_match.strip())
        if not _is_grounded_value(
            scaled,
            base_values,
            expanded,
            multiplier=multiplier,
            is_percentage=is_percentage,
        ):
            ungrounded.append(raw_match.strip())

    # 1. Multiplier shorthand first (`28 man`, `5 triệu`, `1.5tr`)
    for m in _MULTIPLIER_RE.finditer(answer_text):
        unit = m.group(2).lower()
        mult = Decimal("10000") if unit in ("man", "vạn", "万") else Decimal("1000000")
        _check_match(m.group(0), m.group(1), m.span(), multiplier=mult)

    # 2. Prefix currency (`¥1,200`, `₫500,000`, `$20.00`)
    for m in _PREFIX_CURRENCY_RE.finditer(answer_text):
        _check_match(m.group(0), m.group(1), m.span())

    # 3. Suffix currency (`1.200 yên`, `1,200円`, `500.000 đ`, `500,000 VND`)
    for m in _SUFFIX_CURRENCY_RE.finditer(answer_text):
        full = m.group(0).lower()
        is_vnd = any(tok in full for tok in ("vnd", "vnđ", "₫", "đ"))
        _check_match(m.group(0), m.group(1), m.span(), is_vnd_dot=is_vnd)

    # 4. Percentages (`15.2%`, `20%`)
    for m in _PERCENT_RE.finditer(answer_text):
        _check_match(m.group(0), m.group(1), m.span(), is_percentage=True)

    # 5. Remaining comma-grouped numbers (`12,500`, `1,000,000`)
    for m in _COMMA_NUMBER_RE.finditer(answer_text):
        _check_match(m.group(0), m.group(1), m.span())

    return NumericGuardResult(
        passed=len(ungrounded) == 0,
        checked_numbers=checked,
        ungrounded_numbers=ungrounded,
    )
