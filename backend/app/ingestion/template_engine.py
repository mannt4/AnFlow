"""Declarative JSON Template Engine (`$0` LLM cost, `<20ms` latency, ZERO `eval`/`exec`).

Evaluates `TemplateSpec` using `lxml.html` CSS selectors (`cssselect`), safe XPath paths,
compiled regexes with named capture groups, and deterministic currency/amount/date normalizers.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from lxml import cssselect
from lxml import html as lxml_html

from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    FieldSelectorSpec,
    TemplateSpec,
    TxType,
)


class TemplateExecutionError(RuntimeError):
    """Raised when a template fails selector matching, parsing, or Pydantic validation."""

    def __init__(self, message: str, *, field_name: str | None = None) -> None:
        super().__init__(message)
        self.field_name = field_name


_CURRENCY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("JPY", re.compile(r"(?:¥|￥|円|\bjpy\b|\byen\b|\byên\b)", re.IGNORECASE)),
    ("VND", re.compile(r"(?:₫|\bvnđ\b|\bvnd\b|\d\s*đ\b)", re.IGNORECASE)),
    ("USD", re.compile(r"(?:US\$|\$|\busd\b)", re.IGNORECASE)),
    ("EUR", re.compile(r"(?:€|\beur\b)", re.IGNORECASE)),
    ("GBP", re.compile(r"(?:£|\bgbp\b)", re.IGNORECASE)),
)

_JP_DATE_RE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    r"(?:\s*(\d{1,2})[:：時](\d{1,2})(?:[:：分](\d{1,2}))?)?"
)


EMAIL_DATE_SENTINEL = "__EMAIL_DATE__"


def normalize_plain_text_lines(raw_text: str) -> str:
    """Normalize horizontal whitespace while preserving line breaks for text/plain regex specs."""
    normalized_lines = [
        re.sub(r"[ \t\u3000]+", " ", line).strip()
        for line in (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    return "\n".join(normalized_lines).strip()


def execute_template(
    spec: TemplateSpec,
    *,
    subject: str,
    body_html: str | None,
    body_text: str = "",
    received_at: datetime | None = None,
) -> ExtractedTransactionBatch:
    """Execute a declarative `TemplateSpec` strictly without `eval`/`exec`."""
    if not re.search(spec.subject_regex, subject or "", flags=re.IGNORECASE):
        raise TemplateExecutionError(
            f"Subject did not match template regex {spec.subject_regex!r}",
            field_name="subject",
        )

    doc: lxml_html.HtmlElement | None = None
    if body_html and body_html.strip():
        parser = lxml_html.HTMLParser(remove_comments=True, remove_pis=True)
        try:
            doc = lxml_html.fromstring(body_html, parser=parser)
        except Exception as exc:
            raise TemplateExecutionError(f"Malformed HTML document: {exc}") from exc

    containers: list[lxml_html.HtmlElement | None]
    if doc is not None and (spec.item_container_css or spec.item_container_xpath):
        matched_nodes = _select_nodes(
            doc,
            css=spec.item_container_css,
            xpath=spec.item_container_xpath,
        )
        if not matched_nodes:
            raise TemplateExecutionError(
                "Item container selector matched 0 elements (possible HTML drift)",
                field_name="item_container",
            )
        containers = list(matched_nodes)
    else:
        containers = [doc]

    extracted_items: list[ExtractedTransactionItem] = []
    fallback_text = body_text or (doc.text_content() if doc is not None else "")

    for container in containers:
        raw_values: dict[str, str] = {}
        container_text = container.text_content() if container is not None else fallback_text

        for field_name, field_spec in spec.fields.items():
            val = _extract_field_value(
                field_name=field_name,
                field_spec=field_spec,
                root=container,
                fallback_text=container_text,
            )
            if val is not None:
                raw_values[field_name] = val

        item = _build_transaction_item(
            raw_values=raw_values,
            spec=spec,
            context_text=container_text,
            received_at=received_at,
        )
        extracted_items.append(item)

    if not extracted_items:
        raise TemplateExecutionError("Template produced 0 transactions")

    return ExtractedTransactionBatch(
        items=extracted_items,
        source_channel="email",
        extraction_notes="declarative_template_engine",
        is_financial_document=True,
    )


def _select_nodes(
    root: lxml_html.HtmlElement,
    *,
    css: str | None = None,
    xpath: str | None = None,
) -> list[lxml_html.HtmlElement]:
    if css:
        try:
            selector = cssselect.CSSSelector(css, translator="html")
            nodes: Any = selector(root)
            if isinstance(nodes, list):
                return [n for n in nodes if isinstance(n, lxml_html.HtmlElement)]
            return []
        except Exception as exc:
            raise TemplateExecutionError(f"CSS selector error ({css!r}): {exc}") from exc
    if xpath:
        try:
            result: Any = root.xpath(xpath)
            if isinstance(result, list):
                return [n for n in result if isinstance(n, lxml_html.HtmlElement)]
            return []
        except Exception as exc:
            raise TemplateExecutionError(f"XPath error ({xpath!r}): {exc}") from exc
    return []


def _extract_field_value(
    *,
    field_name: str,
    field_spec: FieldSelectorSpec,
    root: lxml_html.HtmlElement | None,
    fallback_text: str,
) -> str | None:
    raw_text: str | None = None

    uses_dom_selector = bool(field_spec.css or field_spec.xpath)
    if uses_dom_selector:
        if root is None:
            if field_spec.default is not None:
                return field_spec.default
            if field_spec.required:
                raise TemplateExecutionError(
                    f"HTML document missing for selector on field '{field_name}'",
                    field_name=field_name,
                )
            return None

        nodes = _select_nodes(root, css=field_spec.css, xpath=field_spec.xpath)
        if not nodes:
            if field_spec.default is not None:
                return field_spec.default
            if field_spec.required:
                raise TemplateExecutionError(
                    f"Selector matched 0 nodes for required field '{field_name}'",
                    field_name=field_name,
                )
            return None

        node = nodes[0]
        if field_spec.attribute:
            raw_text = node.attrib.get(field_spec.attribute)
        else:
            raw_text = node.text_content()
    elif field_spec.regex is None and field_spec.default is not None:
        # Pure default-value field (e.g. `__EMAIL_DATE__` for MUFG Debit emails without body date)
        return field_spec.default
    else:
        raw_text = fallback_text

    if raw_text is None:
        if field_spec.default is not None:
            return field_spec.default
        if field_spec.required:
            raise TemplateExecutionError(
                f"Empty text for required field '{field_name}'",
                field_name=field_name,
            )
        return None

    # Preserve line boundaries for plain-text regex specs; collapse whitespace for HTML DOM nodes.
    if uses_dom_selector:
        normalized = re.sub(r"\s+", " ", raw_text).strip()
    else:
        normalized = normalize_plain_text_lines(raw_text)

    if field_spec.regex:
        regex_flags = re.IGNORECASE if uses_dom_selector else (re.IGNORECASE | re.MULTILINE)
        match = re.search(field_spec.regex, normalized, flags=regex_flags)
        if not match:
            if field_spec.default is not None:
                return field_spec.default
            if field_spec.required:
                raise TemplateExecutionError(
                    f"Regex {field_spec.regex!r} failed on field '{field_name}' "
                    f"(text={normalized[:80]!r})",
                    field_name=field_name,
                )
            return None
        groupdict = match.groupdict()
        if "value" in groupdict and groupdict["value"] is not None:
            normalized = re.sub(r"\s+", " ", groupdict["value"]).strip()
        elif match.groups():
            normalized = re.sub(r"\s+", " ", (match.group(1) or "")).strip()
        else:
            normalized = re.sub(r"\s+", " ", match.group(0)).strip()

    if not normalized:
        if field_spec.default is not None:
            return field_spec.default
        if field_spec.required:
            raise TemplateExecutionError(
                f"Extracted empty value for required field '{field_name}'",
                field_name=field_name,
            )
        return None

    return normalized


def _normalize_amount(raw_amount: str, spec: TemplateSpec, currency: str) -> Decimal:
    # Keep digits, separators, and optional sign
    match = re.search(r"[+-]?\d[\d,\.\s]*\d|[+-]?\d", raw_amount)
    if not match:
        raise TemplateExecutionError(
            f"Could not parse numeric amount from {raw_amount!r}", field_name="amount"
        )
    token = match.group(0).lstrip("+-").replace(" ", "")

    if currency in ("JPY", "VND"):
        # Zero-decimal currencies: commas and dots in 3-digit groups are thousand separators
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
            token = token.replace(".", "").replace(",", "")
        else:
            token = token.replace(",", "")
    else:
        if spec.thousands_separator and spec.thousands_separator != spec.decimal_separator:
            token = token.replace(spec.thousands_separator, "")
        if spec.decimal_separator == ",":
            token = token.replace(",", ".")

    try:
        dec = Decimal(token)
    except InvalidOperation as exc:
        raise TemplateExecutionError(
            f"Invalid Decimal amount {token!r}", field_name="amount"
        ) from exc

    if not dec.is_finite() or dec <= Decimal("0"):
        raise TemplateExecutionError(f"Amount must be > 0, got {dec}", field_name="amount")
    return dec


def _normalize_currency(
    raw_currency: str | None, raw_amount: str, spec: TemplateSpec, context_text: str
) -> str:
    for candidate in (raw_currency or "", raw_amount, context_text):
        if not candidate:
            continue
        stripped = candidate.strip().upper()
        if len(stripped) == 3 and stripped.isalpha():
            return stripped
        for code, pattern in _CURRENCY_PATTERNS:
            if pattern.search(candidate):
                return code
    if spec.currency_hint:
        return spec.currency_hint.upper()
    raise TemplateExecutionError(
        "Unable to determine 3-letter currency code", field_name="currency"
    )


def _normalize_datetime(
    raw_date: str,
    spec: TemplateSpec,
    *,
    received_at: datetime | None = None,
) -> datetime:
    cleaned = re.sub(r"\s+", " ", raw_date).strip()
    if cleaned == EMAIL_DATE_SENTINEL:
        if received_at is not None:
            return (
                received_at.replace(tzinfo=UTC)
                if received_at.tzinfo is None
                else received_at.astimezone(UTC)
            )
        return datetime.now(UTC)

    tz = ZoneInfo(spec.timezone_hint)

    # Handle Japanese kanji date format (e.g. 2026年3月15日 14:30)
    jp_match = _JP_DATE_RE.search(cleaned)
    if jp_match:
        year = int(jp_match.group(1))
        month = int(jp_match.group(2))
        day = int(jp_match.group(3))
        hour = int(jp_match.group(4) or 0)
        minute = int(jp_match.group(5) or 0)
        second = int(jp_match.group(6) or 0)
        return datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(UTC)

    # ISO-8601 fast path
    try:
        iso_dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if iso_dt.tzinfo is None:
            iso_dt = iso_dt.replace(tzinfo=tz)
        return iso_dt.astimezone(UTC)
    except ValueError:
        pass

    for fmt in spec.date_formats:
        try:
            parsed = datetime.strptime(cleaned, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=tz)
            return parsed.astimezone(UTC)
        except ValueError:
            continue

    raise TemplateExecutionError(
        f"Unable to parse date {raw_date!r} with formats {spec.date_formats}",
        field_name="occurred_at",
    )


def _normalize_tx_type(raw_tx_type: str | None, default_type: TxType) -> TxType:
    if not raw_tx_type:
        return default_type
    lower = raw_tx_type.lower()
    if any(k in lower for k in ("refund", "返金", "hoàn")):
        return "refund"
    if any(k in lower for k in ("income", "credit", "入金", "tiền vào", "+")):
        return "income"
    if any(k in lower for k in ("transfer", "振替", "chuyển khoản nội bộ")):
        return "transfer"
    return default_type


def _build_transaction_item(
    *,
    raw_values: dict[str, str],
    spec: TemplateSpec,
    context_text: str,
    received_at: datetime | None = None,
) -> ExtractedTransactionItem:
    raw_amount = raw_values.get("amount", "")
    raw_merchant = raw_values.get("merchant", "")
    raw_date = raw_values.get("occurred_at", "")
    raw_currency = raw_values.get("currency")

    currency = _normalize_currency(raw_currency, raw_amount, spec, context_text)
    amount = _normalize_amount(raw_amount, spec, currency)
    occurred_at = _normalize_datetime(raw_date, spec, received_at=received_at)
    tx_type = _normalize_tx_type(raw_values.get("tx_type"), spec.tx_type_default)

    try:
        return ExtractedTransactionItem(
            tx_type=tx_type,
            amount=amount,
            currency=currency,
            occurred_at=occurred_at,
            merchant=raw_merchant,
            merchant_normalized=raw_merchant,
            account_hint=raw_values.get("account_hint"),
            external_ref=raw_values.get("external_ref"),
            confidence=0.98,
        )
    except Exception as exc:
        raise TemplateExecutionError(f"Pydantic validation failed: {exc}") from exc
