"""Deterministic offline ($0) mock provider for unit tests, CI, and offline local dev.

Produces schema-valid structured extractions for realistic VN / JP / EN emails,
multi-currency code-switched quick-text/voice inputs, batch screenshot fixtures,
real DOM-derived declarative `TemplateSpec` JSONs, and deterministic 768-dim vectors.
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import json
import math
import re
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from app.llm.types import EmbeddingResult, LLMCompletionResult, LLMUsage, ModelTier

CustomHandler = Callable[[list[dict[str, Any]], dict[str, Any] | None], str | None]


class MockLLMProvider:
    """Offline deterministic test double implementing `LLMProviderProtocol`."""

    def __init__(self) -> None:
        self._queued_responses: deque[str | Exception] = deque()
        self._handlers: list[CustomHandler] = []
        self.call_count: int = 0
        self.call_history: list[dict[str, Any]] = []

    def enqueue_response(self, response: str | dict[str, Any] | Exception) -> None:
        """Queue a scripted response (or exception to test failover/retry)."""
        if isinstance(response, dict):
            self._queued_responses.append(json.dumps(response, ensure_ascii=False))
        else:
            self._queued_responses.append(response)

    def register_handler(self, handler: CustomHandler) -> None:
        """Register an optional dynamic handler checked before default deterministic rules."""
        self._handlers.append(handler)

    def reset(self) -> None:
        self._queued_responses.clear()
        self._handlers.clear()
        self.call_count = 0
        self.call_history.clear()

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tier: ModelTier,
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> LLMCompletionResult:
        self.call_count += 1
        meta = dict(metadata or {})
        self.call_history.append(
            {
                "model": model,
                "tier": tier.value,
                "metadata": meta,
                "message_count": len(messages),
            }
        )

        if self._queued_responses:
            queued = self._queued_responses.popleft()
            if isinstance(queued, Exception):
                raise queued
            return _build_result(queued, model=model, tier=tier)

        for handler in self._handlers:
            handled = handler(messages, meta)
            if handled is not None:
                return _build_result(handled, model=model, tier=tier)

        task_kind = str(meta.get("task", ""))
        user_text = _extract_text_from_messages(messages)
        embedded_payload = _extract_embedded_json_from_media(messages)

        if task_kind == "synthesize_template":
            content = json.dumps(_mock_synthesize_template(user_text, meta), ensure_ascii=False)
        elif task_kind == "infer_csv_schema":
            content = json.dumps(_mock_infer_csv_schema(user_text, meta), ensure_ascii=False)
        elif task_kind == "entity_resolution_tie_breaker":
            content = json.dumps(_mock_entity_resolution(user_text, meta), ensure_ascii=False)
        elif task_kind == "categorize_transaction":
            content = json.dumps(_mock_categorize_transaction(user_text, meta), ensure_ascii=False)
        elif task_kind == "categorize_transactions_batch":
            content = json.dumps(
                _mock_categorize_transactions_batch(user_text, meta), ensure_ascii=False
            )
        elif task_kind == "agent_router":
            content = json.dumps(_mock_agent_router(user_text, meta), ensure_ascii=False)
        elif task_kind == "agent_synthesizer":
            content = _mock_agent_synthesizer(user_text, meta)
        elif task_kind == "transcribe_agent_voice":
            content = _mock_transcribe_agent_voice(user_text, meta, embedded_payload)
        elif task_kind in ("generate_safe_sql", "repair_safe_sql"):
            content = json.dumps(_mock_generate_safe_sql(user_text, meta), ensure_ascii=False)
        elif embedded_payload is not None:
            content = json.dumps(embedded_payload, ensure_ascii=False)
        elif task_kind.startswith("extract_") or (
            response_schema and "items" in response_schema.get("properties", {})
        ):
            source_channel = str(meta.get("source_channel", "quick_text"))
            batch = _mock_extract_transactions(user_text, source_channel=source_channel)
            content = json.dumps(batch, ensure_ascii=False)
        else:
            content = json.dumps({"status": "ok", "echo": user_text[:200]}, ensure_ascii=False)

        return _build_result(content, model=model, tier=tier)

    async def embed(
        self,
        *,
        model: str,
        texts: list[str],
        dimensions: int = 768,
        request_timeout_seconds: int = 45,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> EmbeddingResult:
        vectors = [_deterministic_embedding(t, dimensions=dimensions) for t in texts]
        return EmbeddingResult(
            embeddings=vectors,
            model=f"mock/{model}",
            dimensions=dimensions,
            latency_ms=1,
            estimated_cost_usd=Decimal("0.000000"),
            trace_id=uuid.uuid4().hex,
        )


def _build_result(content: str, *, model: str, tier: ModelTier) -> LLMCompletionResult:
    approx_tokens = max(1, len(content) // 4)
    return LLMCompletionResult(
        content=content,
        model=f"mock/{model}",
        tier=tier,
        latency_ms=4,
        usage=LLMUsage(
            prompt_tokens=approx_tokens,
            completion_tokens=approx_tokens,
            total_tokens=approx_tokens * 2,
            estimated_cost_usd=Decimal("0.000120"),
        ),
        trace_id=uuid.uuid4().hex,
        used_fallback=False,
    )


def _extract_text_from_messages(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for msg in messages:
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
    return "\n".join(parts)


def _extract_embedded_json_from_media(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """In offline mock mode, allow synthetic media fixtures to embed a JSON payload marker.

    Real PNG/JPEG/WAV files won't contain this marker and will fall back to text heuristics.
    """
    marker = b"ANFLOW_MOCK_JSON:"
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            raw_b64: str | None = None
            if block.get("type") == "image_url":
                url = str(block.get("image_url", {}).get("url", ""))
                if ";base64," in url:
                    raw_b64 = url.split(";base64,", 1)[1]
            elif block.get("type") == "input_audio":
                raw_b64 = str(block.get("input_audio", {}).get("data", ""))
            if raw_b64:
                try:
                    decoded = base64.b64decode(raw_b64)
                except ValueError:
                    continue
                idx = decoded.find(marker)
                if idx != -1:
                    payload_bytes = decoded[idx + len(marker) :]
                    try:
                        parsed = json.loads(payload_bytes.decode("utf-8"))
                        if isinstance(parsed, dict):
                            return parsed
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
    return None


def _deterministic_embedding(text: str, *, dimensions: int = 768) -> list[float]:
    """Generate a stable, L2-normalized 768-dim vector based on multilingual token/char n-grams."""
    vec = [0.0] * dimensions
    normalized = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not normalized:
        vec[0] = 1.0
        return vec

    tokens = normalized.split(" ")
    features: list[str] = list(tokens)
    # Add character 3-grams for Japanese/Vietnamese morphological similarity
    compact = normalized.replace(" ", "")
    for i in range(max(0, len(compact) - 2)):
        features.append(compact[i : i + 3])

    for feat in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % dimensions
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        vec[0] = 1.0
        return vec
    return [round(v / norm, 6) for v in vec]


# ---------------------------------------------------------------------------
# Deterministic mock extraction rules for VN / JP / EN emails & quick-text
# ---------------------------------------------------------------------------

_UNTRUSTED_STRIP_RE = re.compile(
    r"<<<UNTRUSTED_EXTERNAL_DATA_(?:START|END)>>>",
    re.IGNORECASE,
)

# Multi-clause amount patterns (covers VN/JP/US currencies & spoken Vietnamese multipliers)
_AMOUNT_PATTERNS: tuple[tuple[str, re.Pattern[str], Decimal], ...] = (
    # Vietnamese spoken "5 triệu" / "1.5 triệu" / "5tr"
    (
        "VND",
        re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:triệu|tr)(?!\w)", re.IGNORECASE),
        Decimal("1000000"),
    ),
    # Vietnamese spoken "50 nghìn" / "50 ngàn" / "50k"
    (
        "VND",
        re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:nghìn|ngàn|k)(?!\w)", re.IGNORECASE),
        Decimal("1000"),
    ),
    # Explicit VND: 1,250,000 VND / 1.250.000 đ / 500,000 VNĐ / ₫150,000
    (
        "VND",
        re.compile(
            r"(?:₫\s*)?([+-]?\d{1,3}(?:[.,]\d{3})+|\d{4,})\s*(?:vnđ|vnd|₫|đ)(?!\w)", re.IGNORECASE
        ),
        Decimal("1"),
    ),
    # Explicit JPY: labeled yen header (e.g. real MUFG `ご利用金額（円）　  : 1,280`)
    (
        "JPY",
        re.compile(
            r"(?:ご利用金額|お引落金額|利用金額|お支払金額|ご請求金額|決済金額|振込金額|お振込金額|金額)"
            r"\s*[（(]\s*円\s*[）)]\s*[:：]\s*([+-]?\d{1,3}(?:,\d{3})+|\d+)",
            re.IGNORECASE,
        ),
        Decimal("1"),
    ),
    # Explicit JPY: ¥11,500 / 11,500円 / 1100 yên / JPY 11,500
    (
        "JPY",
        re.compile(r"(?:¥|￥|jpy\s*)([+-]?\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", re.IGNORECASE),
        Decimal("1"),
    ),
    (
        "JPY",
        re.compile(
            r"([+-]?\d{1,3}(?:,\d{3})+|\d+)\s*(?:円|yên|yen|jpy|y)(?!\w)", re.IGNORECASE
        ),
        Decimal("1"),
    ),
    # Explicit USD: $42.50 / USD 42.50 / 42.50 USD
    (
        "USD",
        re.compile(
            r"(?:\$|usd\s*)([+-]?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)", re.IGNORECASE
        ),
        Decimal("1"),
    ),
    (
        "USD",
        re.compile(
            r"([+-]?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)\s*usd\b", re.IGNORECASE
        ),
        Decimal("1"),
    ),
)

_DATE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}(?::\d{2})?)\b"), "%Y/%m/%d %H:%M"),
    (re.compile(r"\b(\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?)\b"), "%Y-%m-%d %H:%M"),
    (re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日"), "JP_YMD"),
    (re.compile(r"\b(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}(?::\d{2})?)\b"), "%d/%m/%Y %H:%M"),
    (re.compile(r"\b(\d{4}/\d{2}/\d{2})\b"), "%Y/%m/%d"),
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), "%Y-%m-%d"),
    (re.compile(r"\b(\d{2}/\d{2}/\d{4})\b"), "%d/%m/%Y"),
)

_MERCHANT_LABEL_RE = re.compile(
    r"(?:ご利用先|利用店名|利用店舗(?:名)?|加盟店(?:名)?|店舗名|振込先|お受取人|摘要|"
    r"merchant|store|payee|beneficiary|đơn\s+vị\s+chấp\s+nhận|nội\s+dung(?:\s+giao\s+dịch)?|người\s+nhận)"
    r"\s*[:：]\s*([^\n\r<]{2,100})",
    re.IGNORECASE,
)

_EMAIL_DATE_HEADER_RE = re.compile(
    r"Email Date header[^:]*:\s*([0-9T:\-\+Z\.]+)",
    re.IGNORECASE,
)

_CARD_TOKEN_RE = re.compile(r"\[CARD_\d{4}\]")


def _extract_untrusted_payload(prompt_text: str) -> str:
    """Focus parsing strictly on the untrusted payload block if present."""
    start_tag = "<<<UNTRUSTED_EXTERNAL_DATA_START>>>"
    end_tag = "<<<UNTRUSTED_EXTERNAL_DATA_END>>>"
    if start_tag in prompt_text and end_tag in prompt_text:
        start = prompt_text.index(start_tag) + len(start_tag)
        end = prompt_text.index(end_tag, start)
        return prompt_text[start:end].strip()
    return _UNTRUSTED_STRIP_RE.sub("", prompt_text).strip()


def _strip_html_tags(text: str) -> str:
    if "<" in text and ">" in text:
        no_tags = re.sub(r"<[^>]+>", "\n", text)
        return re.sub(r"\n{2,}", "\n", no_tags).strip()
    return text


def _parse_date_from_text(
    text: str,
    *,
    tz_name: str = "UTC",
    fallback_dt: datetime | None = None,
) -> datetime:
    tz = ZoneInfo(tz_name)
    for pattern, fmt in _DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        if fmt == "JP_YMD":
            return datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=tz
            ).astimezone(UTC)
        raw = m.group(1).replace("T", " ")
        for candidate_fmt in (fmt, f"{fmt}:%S"):
            try:
                return datetime.strptime(raw, candidate_fmt).replace(tzinfo=tz).astimezone(UTC)
            except ValueError:
                continue
    if fallback_dt is not None:
        return (
            fallback_dt.replace(tzinfo=UTC)
            if fallback_dt.tzinfo is None
            else fallback_dt.astimezone(UTC)
        )
    return datetime(2026, 3, 15, 12, 0, tzinfo=UTC)


def _normalize_amount(raw_num: str, currency: str, multiplier: Decimal) -> Decimal:
    cleaned = raw_num.lstrip("+-").strip()
    if currency == "VND" and multiplier == Decimal("1"):
        # VND has no decimals; dots and commas are thousand separators
        cleaned = cleaned.replace(".", "").replace(",", "")
    elif multiplier > Decimal("1"):
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    return (
        (Decimal(cleaned) * multiplier).quantize(Decimal("0.01"))
        if "." in cleaned
        else Decimal(cleaned) * multiplier
    )


def _infer_tx_type(clause: str) -> str:
    # Strip explanatory bank disclaimers (e.g. MUFG's "マイナス金額の場合はご入金となります")
    cleaned = re.sub(r"マイナス金額の場合はご入金[^\n]*", "", clause)
    lower = cleaned.lower()
    if any(k in lower for k in ("refund", "hoàn tiền", "返金", "cashback")):
        return "refund"
    if any(k in lower for k in ("chuyển khoản nội bộ", "internal transfer", "口座間振替")):
        return "transfer"
    if any(
        k in lower for k in ("salary", "lương", "給与", "給料", "tiền vào", "credited", "入金")
    ) and not any(k in lower for k in ("ご利用金額", "ご利用先", "お引落金額")):
        return "income"
    return "expense"


def _infer_category_hint(clause: str) -> str:
    lower = clause.lower()
    if any(
        k in lower
        for k in (
            "ramen",
            "phở",
            "cơm",
            "ăn",
            "coffee",
            "cafe",
            "starbucks",
            "lunch",
            "dinner",
            "trưa",
            "sáng",
            "tối",
            "ラーメン",
            "カフェ",
            "飲食",
        )
    ):
        return "food_dining"
    if any(
        k in lower
        for k in ("7-eleven", "seven-eleven", "lawson", "familymart", "コンビニ", "circle k")
    ):
        return "convenience_store"
    if any(k in lower for k in ("mẹ", "bố", "ba mẹ", "gia đình", "family", "仕送り", "chuyển mẹ")):
        return "family_support"
    if any(
        k in lower
        for k in ("suica", "pasmo", "grab", "jr east", "metro", "train", "taxi", "電車", "交通")
    ):
        return "transport"
    if any(k in lower for k in ("amazon", "shopee", "rakuten ichiba", "uniqlo", "mua")):
        return "shopping"
    if any(k in lower for k in ("netflix", "spotify", "icloud", "chatgpt", "claude", "github")):
        return "subscriptions"
    return "other_expense"


def _clean_merchant_from_clause(clause: str, amount_span: str) -> str:
    m = _MERCHANT_LABEL_RE.search(clause)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" -:|")[:120]

    # Remove the matched amount expression and tidy up
    residual = clause.replace(amount_span, " ")
    residual = re.sub(r"\b(?:hôm nay|today|trưa nay)\b", "", residual, flags=re.IGNORECASE)
    residual = re.sub(r"\s+", " ", residual).strip(" ,.;:-")
    if residual:
        return residual[:120]
    return "Unknown Merchant"


def _mock_extract_transactions(prompt_text: str, *, source_channel: str) -> dict[str, Any]:
    raw_payload = _extract_untrusted_payload(prompt_text)
    plain = _strip_html_tags(raw_payload)
    card_match = _CARD_TOKEN_RE.search(plain)
    account_hint = card_match.group(0) if card_match else None

    header_dt: datetime | None = None
    hdr_m = _EMAIL_DATE_HEADER_RE.search(prompt_text)
    if hdr_m:
        try:
            header_dt = datetime.fromisoformat(hdr_m.group(1).replace("Z", "+00:00"))
        except ValueError:
            header_dt = None

    # For quick-text & voice, split multi-currency / multi-transaction utterances into clauses
    if source_channel in ("quick_text", "voice"):
        clauses = [
            c.strip() for c in re.split(r"[,;\n]+|\s+(?:và|rồi|and|then)\s+", plain) if c.strip()
        ]
    else:
        clauses = [plain]

    items: list[dict[str, Any]] = []
    for clause in clauses:
        matched_entry: tuple[str, Decimal, str] | None = None
        for currency, pattern, multiplier in _AMOUNT_PATTERNS:
            m = pattern.search(clause)
            if m:
                amt = _normalize_amount(m.group(1), currency, multiplier)
                if amt > 0:
                    matched_entry = (currency, amt, m.group(0))
                    break
        if matched_entry is None:
            continue

        currency, amount, matched_span = matched_entry
        tz_name = (
            "Asia/Tokyo"
            if currency == "JPY"
            else ("Asia/Ho_Chi_Minh" if currency == "VND" else "UTC")
        )
        occurred_at = _parse_date_from_text(
            clause if len(clauses) > 1 else plain,
            tz_name=tz_name,
            fallback_dt=header_dt,
        )
        merchant = _clean_merchant_from_clause(clause, matched_span)
        items.append(
            {
                "tx_type": _infer_tx_type(clause),
                "amount": str(amount),
                "currency": currency,
                "occurred_at": occurred_at.isoformat(),
                "merchant": merchant,
                "merchant_normalized": merchant,
                "account_hint": account_hint,
                "category_hint": _infer_category_hint(clause),
                "confidence": 0.92,
                "note": None,
                "external_ref": None,
            }
        )

    return {
        "items": items,
        "source_channel": source_channel,
        "extraction_notes": "mock_deterministic_extractor",
        "is_financial_document": bool(items),
    }


def _mock_infer_csv_schema(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic 1-shot CsvSchemaSpec inference from 3 sample rows for cryptic headers."""
    sample_rows: list[list[str]] = []
    for line in prompt_text.splitlines():
        if line.strip().startswith("SAMPLE ROW"):
            cells = re.findall(r"\[\d+\]='([^']*)'|\[\d+\]=\"([^\"]*)\"", line)
            row = [a or b for a, b in cells]
            if row:
                sample_rows.append(row)

    n_cols = int(meta.get("num_columns") or (len(sample_rows[0]) if sample_rows else 4))
    date_col = 0
    amount_col: int | None = None
    currency_col: int | None = None
    merchant_cols: list[int] = []

    date_re = re.compile(r"^\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}")
    num_re = re.compile(r"^[+-]?\d{1,3}(?:[,.]\d{3})*(?:\.\d+)?$|^[+-]?\d+(?:\.\d+)?$")
    ccy_re = re.compile(r"^[A-Z]{3}$")

    for col in range(n_cols):
        vals = [r[col].strip() for r in sample_rows if col < len(r) and r[col].strip()]
        if not vals:
            continue
        if all(date_re.match(v) for v in vals):
            date_col = col
        elif all(ccy_re.match(v) for v in vals):
            currency_col = col
        elif all(num_re.match(v) for v in vals) and amount_col is None:
            amount_col = col
        elif not merchant_cols:
            merchant_cols.append(col)

    if not merchant_cols:
        merchant_cols = [min(1, max(0, n_cols - 1))]
    if amount_col is None:
        amount_col = min(2, max(0, n_cols - 1))

    ccy_hint_m = re.search(r"Currency hint:\s*([A-Z]{3})", prompt_text)
    fallback_ccy = ccy_hint_m.group(1) if ccy_hint_m else "JPY"
    settlement = None if currency_col is not None else fallback_ccy
    return {
        "header_hash": str(meta.get("header_hash", "")),
        "profile_name": "llm_1shot_schema",
        "date_col": date_col,
        "merchant_cols": merchant_cols,
        "amount_col": amount_col,
        "currency_col": currency_col,
        "settlement_currency": settlement,
        "date_dayfirst": False,
        "signed_positive_is_expense": False,
    }


def _mock_synthesize_template(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Fallback payload when synthesizer asks MockLLMProvider directly.

    Note: `TemplateSynthesizer` also performs direct DOM-guided synthesis; this
    returns a minimal valid `TemplateSpec` skeleton when called directly.
    """
    return {
        "sender_domain": str(meta.get("sender_domain", "unknown.example")),
        "subject_regex": re.escape(str(meta.get("subject", "Transaction")))[:80],
        "dom_structure_hash": str(meta.get("dom_structure_hash", "0" * 64)),
        "fields": {
            "amount": {"regex": r"(?P<value>\d[\d,\.]*)", "required": True},
            "merchant": {"regex": r"(?P<value>.+)", "required": True},
            "occurred_at": {"regex": r"(?P<value>\d{4}[/-]\d{2}[/-]\d{2})", "required": True},
        },
        "currency_hint": str(meta.get("currency_hint", "JPY")),
        "tx_type_default": "expense",
        "date_formats": ["%Y/%m/%d %H:%M", "%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y"],
        "timezone_hint": "Asia/Tokyo",
        "decimal_separator": ".",
        "thousands_separator": ",",
    }


def _mock_entity_resolution(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic offline tie-breaker for ambiguous Pillar 2 entity resolution pairs."""
    lower = prompt_text.lower()
    context_kind = str(meta.get("context_kind", ""))

    if context_kind in ("cross_currency_transfer", "domestic_transfer"):
        if any(
            k in lower
            for k in (
                "wise",
                "transfer",
                "remit",
                "vcb",
                "mufg",
                "paypay",
                "pasmo",
                "suica",
                "card",
                "self",
            )
        ):
            return {
                "relation": "internal_transfer",
                "confidence": 0.88,
                "reason": "Cross-account matching transfer legs within FX/amount tolerance",
            }
        return {
            "relation": "distinct",
            "confidence": 0.72,
            "reason": "Insufficient transfer evidence across unrelated accounts",
        }

    # Receipt + bank/card or cross-channel dedup tie-breaker
    if any(
        k in lower for k in ("grab", "amazon", "shopee", "uber", "receipt_photo", "paypay", "aeon")
    ):
        return {
            "relation": "duplicate_merge",
            "confidence": 0.87,
            "reason": "Same underlying purchase across receipt and payment rail",
        }
    return {
        "relation": "distinct",
        "confidence": 0.78,
        "reason": "Distinct merchants with insufficient overlap",
    }


def _mock_categorize_transaction(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic offline Tier 1 categorizer with realistic confidence calibration."""
    merch_match = re.search(r"Merchant:\s*(.+)", prompt_text)
    merchant = merch_match.group(1).strip() if merch_match else prompt_text
    tx_type = str(meta.get("tx_type", "expense"))

    if tx_type == "income":
        lower = merchant.lower()
        if any(k in lower for k in ("salary", "payroll", "lương", "給与")):
            return {
                "category_slug": "salary",
                "confidence": 0.92,
                "reasoning": "Matched salary keyword",
            }
        return {
            "category_slug": "other_income",
            "confidence": 0.60,
            "reasoning": "Unfamiliar income source; route to HITL",
        }

    inferred = _infer_category_hint(merchant)
    if inferred != "other_expense":
        return {
            "category_slug": inferred,
            "confidence": 0.88,
            "reasoning": f"Recognized merchant domain -> {inferred}",
        }

    # Unfamiliar / personal / local merchants get calibrated low confidence (< 0.80 -> HITL!)
    return {
        "category_slug": "other_expense",
        "confidence": 0.55,
        "reasoning": "Unfamiliar merchant without personal memory; routing to HITL inbox",
    }


def _mock_categorize_transactions_batch(
    prompt_text: str, _meta: dict[str, Any]
) -> dict[str, Any]:
    """Deterministic offline batched Tier 1 categorizer handling 15-20 unique groups/call."""
    preds: list[dict[str, Any]] = []
    line_re = re.compile(
        r"group_id=(?P<gid>\S+)\s*\|\s*merchant=(?P<merch>'[^']*'|\"[^\"]*\")\s*\|\s*type=(?P<tt>\S+)"
    )
    for m in line_re.finditer(prompt_text):
        gid = m.group("gid")
        merch = m.group("merch")[1:-1]
        tt = m.group("tt")
        single = _mock_categorize_transaction(f"Merchant: {merch}", {"tx_type": tt})
        preds.append(
            {
                "group_id": gid,
                "category_slug": single["category_slug"],
                "confidence": single["confidence"],
                "reasoning": single["reasoning"],
            }
        )
    return {"predictions": preds}


_MONTH_NAME_MAP: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_CAT_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("food_dining", ("ăn uống", "food_dining", "food", "dining", "bữa ăn", "nhà hàng")),
    ("groceries", ("đi chợ", "siêu thị", "groceries", "grocery", "supermarket")),
    ("convenience_store", ("tiện lợi", "konbini", "convenience_store", "convenience")),
    ("transport", ("di chuyển", "tàu xe", "transport", "transit", "đi lại")),
    ("housing_rent", ("nhà ở", "tiền nhà", "housing_rent", "rent")),
    ("utilities", ("điện nước", "internet", "viễn thông", "utilities")),
    ("shopping", ("mua sắm", "shopping")),
    ("health_medical", ("sức khỏe", "y tế", "health_medical", "medical")),
    ("entertainment", ("giải trí", "entertainment")),
    ("subscriptions", ("gói đăng ký", "subscription", "subscriptions", "định kỳ")),
    ("education", ("giáo dục", "học tập", "education")),
    ("family_support", ("gửi gia đình", "gia đình", "family_support", "remittance")),
    ("travel", ("du lịch", "travel")),
    ("investment_savings", ("đầu tư", "tiết kiệm", "investment_savings", "nisa")),
    ("ewallet_topup", ("nạp ví", "ewallet_topup")),
    ("p2p_settlement", ("bạn bè", "chia tiền", "p2p_settlement")),
    ("other_expense", ("khác", "other_expense")),
)


def _extract_copilot_router_context(prompt_text: str) -> tuple[dict[str, Any], str]:
    ctx: dict[str, Any] = {}
    ctx_marker = "CONTEXT_JSON:\n"
    msg_marker = "\n\nCURRENT_USER_MESSAGE:\n"
    if ctx_marker in prompt_text and msg_marker in prompt_text:
        start = prompt_text.index(ctx_marker) + len(ctx_marker)
        end = prompt_text.index(msg_marker, start)
        try:
            parsed = json.loads(prompt_text[start:end].strip())
            if isinstance(parsed, dict):
                ctx = parsed
        except json.JSONDecodeError:
            ctx = {}
        msg_raw = prompt_text[end + len(msg_marker) :]
        question = _extract_untrusted_payload(msg_raw)
    else:
        question = _extract_untrusted_payload(prompt_text)
    return ctx, question


def _parse_copilot_amount_currency(
    text: str,
    *,
    default_currency: str = "JPY",
) -> tuple[Decimal | None, str, str]:
    """Parse JPY/VND/USD/man/triệu/k amounts cleanly (including VN dot-grouped `1.200 yên`)."""
    # 1. Japanese/Vietnamese `man` / `vạn` / `万` -> x 10,000 JPY
    m_man = re.search(
        r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:man|vạn|万)(?![a-zA-Z\u00C0-\u024F])",
        text,
        re.IGNORECASE,
    )
    if m_man:
        val = Decimal(m_man.group(1).replace(",", ".")) * Decimal("10000")
        return val.quantize(Decimal("1")), "JPY", m_man.group(0)

    # 2. Vietnamese `triệu` / `tr` -> x 1,000,000 VND
    m_tr = re.search(
        r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:triệu|tr)(?![a-zA-Z\u00C0-\u024F])",
        text,
        re.IGNORECASE,
    )
    if m_tr:
        val = Decimal(m_tr.group(1).replace(",", ".")) * Decimal("1000000")
        return val.quantize(Decimal("1")), "VND", m_tr.group(0)

    # 3. Vietnamese `nghìn` / `ngàn` / `k` -> x 1,000 VND
    m_k = re.search(
        r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:nghìn|ngàn|k)(?![a-zA-Z\u00C0-\u024F])",
        text,
        re.IGNORECASE,
    )
    if m_k:
        val = Decimal(m_k.group(1).replace(",", ".")) * Decimal("1000")
        return val.quantize(Decimal("1")), "VND", m_k.group(0)

    # 4. Explicit JPY with dot or comma thousands: `1.200 yên`, `1,200 yen`, `¥1,200`, `1200円`
    m_jpy_pre = re.search(
        r"(?:¥|￥|jpy\s*)(\d{1,3}(?:[.,]\d{3})+|\d+)",
        text,
        re.IGNORECASE,
    )
    if m_jpy_pre:
        cleaned = m_jpy_pre.group(1).replace(".", "").replace(",", "")
        return Decimal(cleaned), "JPY", m_jpy_pre.group(0)

    m_jpy_suf = re.search(
        r"(\d{1,3}(?:[.,]\d{3})+|\d+)\s*(?:円|yên|yen|jpy)(?![a-zA-Z\u00C0-\u024F])",
        text,
        re.IGNORECASE,
    )
    if m_jpy_suf:
        cleaned = m_jpy_suf.group(1).replace(".", "").replace(",", "")
        return Decimal(cleaned), "JPY", m_jpy_suf.group(0)

    # 5. Explicit VND
    m_vnd = re.search(
        r"(?:₫\s*)?(\d{1,3}(?:[.,]\d{3})+|\d{4,})\s*(?:vnđ|vnd|₫|đ)(?![a-zA-Z\u00C0-\u024F])",
        text,
        re.IGNORECASE,
    )
    if m_vnd:
        cleaned = m_vnd.group(1).replace(".", "").replace(",", "")
        return Decimal(cleaned), "VND", m_vnd.group(0)

    # 6. Explicit USD
    m_usd = re.search(
        r"(?:\$|usd\s*)(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if m_usd:
        return Decimal(m_usd.group(1).replace(",", "")), "USD", m_usd.group(0)

    # 7. Fallback standalone large integer (>= 100, excluding years 2020..2035 & day numbers)
    for m_num in re.finditer(r"(?<!\d)(\d{1,3}(?:[.,]\d{3})+|\d{3,})(?!\d)", text):
        raw = m_num.group(1)
        cleaned = raw.replace(".", "").replace(",", "")
        try:
            d = Decimal(cleaned)
        except InvalidOperation:
            continue
        if Decimal("2020") <= d <= Decimal("2035"):
            continue
        return d, default_currency, m_num.group(0)

    return None, default_currency, ""


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last_day).isoformat()


def _detect_category_in_text(text: str) -> str | None:
    low = text.lower()
    for slug, keywords in _CAT_SYNONYMS:
        if any(kw in low for kw in keywords):
            return slug
    return None


def _extract_due_day(text: str) -> int | None:
    m = re.search(r"(?:ngày|day|mùng|on\s+day)\s*(\d{1,2})\b", text, re.IGNORECASE)
    if m:
        day_val = int(m.group(1))
        if 1 <= day_val <= 31:
            return min(28, day_val)
    return None


def _extract_account_hint(text: str, accounts: list[dict[str, Any]]) -> str | None:
    low = text.lower()
    for acct in accounts:
        name = str(acct.get("name") or "")
        if name and name.lower() in low:
            return name
    for kw in ("paypay", "mufg", "smbc", "rakuten", "suica", "pasmo", "tpbank", "vcb", "cash"):
        if kw in low:
            return kw
    return None


def _mock_agent_router(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic multi-turn, multi-tool CopilotRouterPlan for offline $0 tests."""
    ctx, question = _extract_copilot_router_context(prompt_text)
    anchor = ctx.get("temporal_anchor") or {}
    accounts = ctx.get("accounts") or []
    history = ctx.get("recent_history") or []
    recent_tx_ids = ctx.get("recent_context_tx_ids") or []
    locale = str(ctx.get("locale") or meta.get("locale") or "vi")
    base_ccy = str(anchor.get("base_currency") or "JPY").upper()

    today_str = str(anchor.get("today") or date.today().isoformat())
    today_d = date.fromisoformat(today_str)
    cur_start = str(anchor.get("current_month_start") or date(today_d.year, today_d.month, 1).isoformat())
    cur_end = str(anchor.get("current_month_end") or today_str)
    prev_start = str(anchor.get("previous_month_start") or cur_start)
    prev_end = str(anchor.get("previous_month_end") or cur_end)

    lower = question.lower().strip()
    include_trip = any(
        k in lower
        for k in ("trip", "du lịch", "về vn", "việt nam", "vietnam", "tpbank", "vnd", "occasional")
    )

    # ------------------------------------------------------------------
    # 1. WRITE INTENTS (Strict Propose-then-Confirm)
    # ------------------------------------------------------------------
    # 1a. update_budget_profile (income / payday / savings goal)
    is_budget_update = any(
        k in lower
        for k in (
            "mục tiêu tiết kiệm",
            "savings target",
            "savings goal",
            "ngày nhận lương",
            "payday",
            "cập nhật lương",
            "thu nhập hàng tháng",
            "monthly income",
            "set monthly income",
            "update my budget",
            "đổi ngày lương",
        )
    ) and any(
        v in lower
        for v in (
            "đặt",
            "cập nhật",
            "đổi",
            "sửa",
            "thay đổi",
            "chỉnh",
            "set",
            "update",
            "change",
            "tăng",
            "giảm",
        )
    )
    if is_budget_update:
        intent_payload: dict[str, Any] = {"action_type": "update_budget_profile"}
        # Extract payday if mentioned
        pday = _extract_due_day(question)
        if pday is not None and any(k in lower for k in ("lương", "payday", "chu kỳ")):
            intent_payload["payday_day"] = pday
        # Extract income and/or savings separately if both mentioned
        inc_m = re.search(
            r"(?:lương|thu nhập|income)[^0-9]{0,20}(\d+(?:[.,]\d+)?(?:\s*(?:man|vạn|万|triệu|tr|yên|yen|jpy|vnd|đ))?)",
            question,
            re.IGNORECASE,
        )
        if inc_m:
            amt, _, _ = _parse_copilot_amount_currency(inc_m.group(1), default_currency=base_ccy)
            if amt is not None:
                intent_payload["monthly_income_base"] = str(amt)
        sav_m = re.search(
            r"(?:tiết kiệm|savings(?:\s+target|\s+goal)?)[^0-9]{0,20}(\d+(?:[.,]\d+)?(?:\s*(?:man|vạn|万|triệu|tr|yên|yen|jpy|vnd|đ))?)",
            question,
            re.IGNORECASE,
        )
        if sav_m:
            amt, _, _ = _parse_copilot_amount_currency(sav_m.group(1), default_currency=base_ccy)
            if amt is not None:
                intent_payload["savings_goal_base"] = str(amt)
        if (
            "monthly_income_base" not in intent_payload
            and "savings_goal_base" not in intent_payload
            and "payday_day" not in intent_payload
        ):
            amt, _, _ = _parse_copilot_amount_currency(question, default_currency=base_ccy)
            if amt is not None:
                if "tiết kiệm" in lower or "saving" in lower:
                    intent_payload["savings_goal_base"] = str(amt)
                elif "lương" in lower or "income" in lower:
                    intent_payload["monthly_income_base"] = str(amt)
        return {
            "mode": "propose_action",
            "tool_calls": [],
            "action_intent": intent_payload,
            "reasoning": "mock_update_budget_profile",
        }

    # 1b. upsert_fixed_obligation (fixed bills / rent / internet / utilities)
    is_obligation_action = any(
        k in lower
        for k in (
            "chi cố định",
            "khoản cố định",
            "fixed bill",
            "fixed obligation",
            "recurring bill",
            "tiền nhà",
            "tiền thuê nhà",
            "tiền điện",
            "tiền mạng",
            "internet",
            "rent",
        )
    ) and any(
        v in lower
        for v in ("thêm", "tạo", "cập nhật", "đổi", "sửa", "add", "set", "update", "create", "ghi")
    )
    if is_obligation_action and not any(k in lower for k in ("giao dịch", "transaction")):
        amt, ccy, span = _parse_copilot_amount_currency(question, default_currency=base_ccy)
        due_day = _extract_due_day(question) or 25
        cadence = "monthly"
        if any(k in lower for k in ("mỗi tuần", "hàng tuần", "weekly")):
            cadence = "weekly"
        elif any(k in lower for k in ("mỗi năm", "hàng năm", "yearly", "annual")):
            cadence = "yearly"
        ob_name = "Fixed Bill"
        for label_kw, clean_lbl in (
            ("tiền nhà", "Tiền nhà"),
            ("tiền thuê nhà", "Tiền nhà"),
            ("rent", "Rent"),
            ("tiền điện", "Tiền điện"),
            ("internet", "Internet"),
            ("tiền mạng", "Internet"),
            ("tiền nước", "Tiền nước"),
            ("bảo hiểm", "Bảo hiểm"),
            ("gym", "Gym"),
        ):
            if label_kw in lower:
                ob_name = clean_lbl
                break
        return {
            "mode": "propose_action",
            "tool_calls": [],
            "action_intent": {
                "action_type": "upsert_fixed_obligation",
                "obligation_name": ob_name,
                "amount": str(amt) if amt is not None else None,
                "currency": ccy,
                "cadence": cadence,
                "due_day": due_day,
            },
            "reasoning": "mock_upsert_fixed_obligation",
        }

    # 1c. update_transaction
    is_update_tx = any(
        k in lower for k in ("giao dịch", "transaction", "khoản chi", "khoản ")
    ) and any(
        v in lower for v in ("sửa", "đổi", "chuyển", "cập nhật", "update", "change", "edit", "rename")
    )
    if is_update_tx:
        new_cat: str | None = None
        # Look for category after `sang` / `thành` / `to`
        after_split = re.split(r"\b(?:sang|thành|to|into)\b", question, maxsplit=1, flags=re.IGNORECASE)
        target_clause = after_split[1] if len(after_split) > 1 else question
        new_cat = _detect_category_in_text(target_clause)

        new_amt: Decimal | None = None
        if len(after_split) > 1:
            parsed_amt, _, _ = _parse_copilot_amount_currency(after_split[1], default_currency=base_ccy)
            if parsed_amt is not None:
                new_amt = parsed_amt

        new_tx_type: str | None = None
        if any(k in target_clause.lower() for k in ("chuyển khoản nội bộ", "internal transfer", "transfer")):
            new_tx_type = "transfer"
        elif any(k in target_clause.lower() for k in ("hoàn tiền", "refund")):
            new_tx_type = "refund"
        elif any(k in target_clause.lower() for k in ("thu nhập", "income")):
            new_tx_type = "income"

        # Extract search query from the left side of `sang`/`thành`/`to`
        left_clause = after_split[0]
        sq = re.sub(
            r"\b(?:sửa|đổi|chuyển|cập nhật|update|change|edit|giao dịch|transaction|danh mục|category|giúp mình|cho mình|của|ở|tại|the|last|latest|gần nhất|mới nhất|đó|này)\b",
            " ",
            left_clause,
            flags=re.IGNORECASE,
        )
        sq = re.sub(r"\s+", " ", sq).strip(" .,:-?!")
        pick_latest = any(k in lower for k in ("gần nhất", "mới nhất", "latest", "last one"))
        return {
            "mode": "propose_action",
            "tool_calls": [],
            "action_intent": {
                "action_type": "update_transaction",
                "target_transaction_id": (
                    recent_tx_ids[0] if (not sq and len(recent_tx_ids) == 1) else None
                ),
                "search_query": sq or None,
                "pick_latest": pick_latest,
                "new_category_slug": new_cat,
                "new_tx_type": new_tx_type,
                "new_amount": str(new_amt) if new_amt is not None else None,
                "learn_merchant_memory": True,
            },
            "reasoning": "mock_update_transaction",
        }

    # 1d. log_transaction
    is_log_tx = any(
        k in lower
        for k in (
            "ghi giúp",
            "ghi nhận",
            "ghi chi",
            "ghi lại",
            "ghi giao dịch",
            "thêm giao dịch",
            "log ",
            "record ",
            "add expense",
            "add transaction",
            "vừa chi",
            "vừa ăn",
            "vừa mua",
            "vừa trả",
            "gửi về nhà",
            "chuyển về nhà",
        )
    )
    if is_log_tx:
        amt, ccy, span = _parse_copilot_amount_currency(question, default_currency=base_ccy)
        if amt is None:
            return {
                "mode": "clarify",
                "tool_calls": [],
                "clarifying_question": (
                    "Khoản giao dịch này số tiền là bao nhiêu (Yên hay VND) để mình tạo thẻ xác nhận nhé?"
                    if locale == "vi"
                    else "What is the exact amount (JPY or VND) for this transaction?"
                ),
                "reasoning": "mock_log_missing_amount",
            }
        # Extract merchant cleanly after `ở` / `tại` / `at` / `from` or fallback cleaned text
        merch_m = re.search(
            r"\b(?:ở|tại|at|from)\s+([^\n,.;!?]+)",
            question,
            re.IGNORECASE,
        )
        if merch_m:
            merchant = merch_m.group(1).strip()
            merchant = re.sub(
                r"\b(?:bằng|qua|via|using|with)\s+(?:paypay|mufg|smbc|rakuten|cash|tiền mặt|thẻ).*$",
                "",
                merchant,
                flags=re.IGNORECASE,
            ).strip(" .,:-")
        else:
            cleaned = question.replace(span, " ")
            cleaned = re.sub(
                r"\b(?:ghi giúp mình|ghi giúp|ghi nhận|ghi chi|ghi lại|ghi giao dịch|thêm giao dịch|log|record|add expense|add transaction|vừa chi|hôm nay|today|bằng|via)\b",
                " ",
                cleaned,
                flags=re.IGNORECASE,
            )
            merchant = re.sub(r"\s+", " ", cleaned).strip(" .,:-") or "Manual Entry"
        tx_type = "income" if any(k in lower for k in ("nhận lương", "thu nhập", "salary", "received")) else "expense"
        cat_hint = _detect_category_in_text(question) or _infer_category_hint(question)
        acct_hint = _extract_account_hint(question, accounts)
        return {
            "mode": "propose_action",
            "tool_calls": [],
            "action_intent": {
                "action_type": "log_transaction",
                "amount": str(amt),
                "currency": ccy,
                "merchant": merchant[:120],
                "tx_type": tx_type,
                "category_slug": cat_hint,
                "account_name": acct_hint,
            },
            "reasoning": "mock_log_transaction",
        }

    # ------------------------------------------------------------------
    # 2. MULTI-PERIOD COMPARISON (2 parallel get_spending_breakdown calls)
    # ------------------------------------------------------------------
    is_compare = any(
        k in lower for k in ("so sánh", "compare", " vs ", "với tháng trước", "versus")
    )
    if is_compare:
        # Check explicit numeric months e.g. "tháng 11 và tháng 12" / "tháng 11 vs tháng 12"
        vn_months = [int(m) for m in re.findall(r"tháng\s*(\d{1,2})\b", lower) if 1 <= int(m) <= 12]
        if len(vn_months) >= 2:
            m1, m2 = vn_months[0], vn_months[1]
            y1 = today_d.year - 1 if m1 > today_d.month and m2 <= today_d.month else today_d.year
            y2 = today_d.year
            s1, e1 = _month_bounds(y1, m1)
            s2, e2 = _month_bounds(y2, m2)
            return {
                "mode": "read_tools",
                "tool_calls": [
                    {
                        "tool_name": "get_spending_breakdown",
                        "label": f"{y1:04d}-{m1:02d}",
                        "args": {
                            "start_date": s1,
                            "end_date": e1,
                            "group_by": "category",
                            "include_trip_accounts": include_trip,
                        },
                    },
                    {
                        "tool_name": "get_spending_breakdown",
                        "label": f"{y2:04d}-{m2:02d}",
                        "args": {
                            "start_date": s2,
                            "end_date": e2,
                            "group_by": "category",
                            "include_trip_accounts": include_trip,
                        },
                    },
                ],
                "reasoning": "mock_compare_two_explicit_months",
            }
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "get_spending_breakdown",
                    "label": str(anchor.get("previous_month") or "previous_month"),
                    "args": {
                        "start_date": prev_start,
                        "end_date": prev_end,
                        "group_by": "category",
                        "include_trip_accounts": include_trip,
                    },
                },
                {
                    "tool_name": "get_spending_breakdown",
                    "label": str(anchor.get("current_month") or "current_month"),
                    "args": {
                        "start_date": cur_start,
                        "end_date": cur_end,
                        "group_by": "category",
                        "include_trip_accounts": include_trip,
                    },
                },
            ],
            "reasoning": "mock_compare_current_vs_previous_month",
        }

    # ------------------------------------------------------------------
    # 3. MULTI-TURN FOLLOW-UP (inspect recent_history)
    # ------------------------------------------------------------------
    is_followup_prev_month = any(
        k in lower
        for k in (
            "còn tháng trước",
            "tháng trước thì sao",
            "what about last month",
            "and last month",
            "how about last month",
        )
    )
    if is_followup_prev_month:
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "get_spending_breakdown",
                    "label": str(anchor.get("previous_month") or "previous_month"),
                    "args": {
                        "start_date": prev_start,
                        "end_date": prev_end,
                        "group_by": "category",
                        "include_trip_accounts": include_trip,
                    },
                }
            ],
            "reasoning": "mock_multi_turn_previous_month_followup",
        }

    if history and any(
        k in lower for k in ("còn theo cửa hàng", "còn theo merchant", "what about by merchant")
    ):
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "get_spending_breakdown",
                    "label": "current_month_by_merchant",
                    "args": {
                        "start_date": cur_start,
                        "end_date": cur_end,
                        "group_by": "merchant",
                        "include_trip_accounts": include_trip,
                    },
                }
            ],
            "reasoning": "mock_multi_turn_merchant_followup",
        }

    # ------------------------------------------------------------------
    # 4. READ TOOLS
    # ------------------------------------------------------------------
    # 4a. Safe-to-Spend
    if any(
        k in lower
        for k in (
            "safe to spend",
            "safe-to-spend",
            "left to spend",
            "spend today",
            "daily budget",
            "chi tiêu an toàn",
            "tiêu an toàn",
            "an toàn",
            "使えるお金",
        )
    ):
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "calculate_safe_to_spend",
                    "label": "safe_to_spend",
                    "args": {"as_of_date": today_str},
                }
            ],
            "reasoning": "mock_safe_to_spend",
        }

    # 4b. Reconcile balance
    if any(
        k in lower
        for k in ("reconcile", "actual balance", "cash drift", "unlogged cash", "đối chiếu số dư", "残高調整")
    ):
        r_args: dict[str, Any] = {}
        u_m = re.search(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
            question,
            re.IGNORECASE,
        )
        if u_m:
            r_args["account_id"] = u_m.group(0)
        amt_m = re.search(r"(?:balance|to|is|=)\s*([0-9][0-9,\.]*)", lower)
        if amt_m:
            r_args["actual_balance"] = amt_m.group(1).replace(",", "")
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "reconcile_account_balance",
                    "label": "reconcile",
                    "args": r_args,
                }
            ],
            "reasoning": "mock_reconcile_balance",
        }

    # 4c. Recurring Subscriptions
    if any(
        k in lower
        for k in (
            "subscription",
            "recurring",
            "ghost",
            "renewal",
            "định kỳ",
            "gói đăng ký",
            "tự trừ tiền",
            "gia hạn",
            "サブスク",
            "固定費",
        )
    ):
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "detect_recurring_subscriptions",
                    "label": "subscriptions",
                    "args": {"lookback_days": 120},
                }
            ],
            "reasoning": "mock_recurring_subscriptions",
        }

    # 4d. Spending Anomalies
    if any(k in lower for k in ("anomal", "unusual", "spike", "outlier", "bất thường", "異常")):
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "detect_spending_anomalies",
                    "label": "anomalies",
                    "args": {
                        "period_days": 30,
                        "baseline_days": 90,
                        "include_trip_accounts": include_trip,
                    },
                }
            ],
            "reasoning": "mock_spending_anomalies",
        }

    # 4e. Transaction Search
    if any(
        k in lower
        for k in (
            "tìm giao dịch",
            "search transaction",
            "find transaction",
            "liệt kê giao dịch",
            "các giao dịch ở",
            "giao dịch ở",
            "giao dịch tại",
            "giao dịch gần đây",
            "recent transactions",
        )
    ):
        q_match = re.search(r"\b(?:ở|tại|at|for|merchant)\s+([^\n,.;!?]+)", question, re.IGNORECASE)
        query_val = q_match.group(1).strip() if q_match else None
        cat_val = _detect_category_in_text(question)
        s_args: dict[str, Any] = {"limit": 15}
        if query_val:
            s_args["query"] = query_val
        if cat_val and not query_val:
            s_args["category_slug"] = cat_val
        if "vnd" in lower:
            s_args["currency"] = "VND"
        elif "jpy" in lower or "yên" in lower:
            s_args["currency"] = "JPY"
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "search_transactions",
                    "label": "search",
                    "args": s_args,
                }
            ],
            "reasoning": "mock_search_transactions",
        }

    # 4f. Ad-hoc SQL
    if any(
        k in lower
        for k in (
            "sql",
            "query",
            "top merchant",
            "top 5",
            "top 10",
            "most expensive",
            "largest transaction",
            "average transaction",
            "list my accounts",
            "compare by currency",
            "how many transactions",
        )
    ):
        return {
            "mode": "ad_hoc_sql",
            "tool_calls": [],
            "reasoning": "mock_ad_hoc_sql",
        }

    # 4g. Spending Breakdown
    if any(
        k in lower
        for k in (
            "spending",
            "spent",
            "spend",
            "breakdown",
            "expense",
            "how much did i",
            "total cost",
            "chi tiêu",
            "đã tiêu",
            "tiêu bao nhiêu",
            "hết bao nhiêu",
            "支出",
            "いくら使った",
        )
    ):
        dates = re.findall(r"(\d{4}-\d{2}-\d{2})", question)
        if len(dates) >= 2:
            start_s, end_s = dates[0], dates[1]
        elif "tháng trước" in lower or "last month" in lower:
            start_s, end_s = prev_start, prev_end
        elif "last 7" in lower or "this week" in lower or "tuần" in lower:
            start_s = str(anchor.get("last_7_days_start") or (today_d - timedelta(days=6)).isoformat())
            end_s = today_str
        elif "last 90" in lower or "3 months" in lower:
            start_s = (today_d - timedelta(days=89)).isoformat()
            end_s = today_str
        else:
            # Check explicit single month name or `tháng N`
            start_s, end_s = cur_start, cur_end
            m_vn = re.search(r"tháng\s*(\d{1,2})\b", lower)
            if m_vn and 1 <= int(m_vn.group(1)) <= 12:
                mon = int(m_vn.group(1))
                yr = today_d.year - 1 if mon > today_d.month else today_d.year
                start_s, end_s = _month_bounds(yr, mon)
                if yr == today_d.year and mon == today_d.month:
                    end_s = today_str
            else:
                for m_name, mon in _MONTH_NAME_MAP.items():
                    if re.search(rf"\b{m_name}\b", lower):
                        yr = today_d.year - 1 if mon > today_d.month else today_d.year
                        start_s, end_s = _month_bounds(yr, mon)
                        if yr == today_d.year and mon == today_d.month:
                            end_s = today_str
                        break

        group_by = "category"
        if "merchant" in lower or "store" in lower or "shop" in lower or "cửa hàng" in lower:
            group_by = "merchant"
        elif "currency" in lower or "theo tiền" in lower:
            group_by = "currency"
        elif "day" in lower or "daily" in lower or "theo ngày" in lower:
            group_by = "day"

        currency_mode = "original" if "original currency" in lower else "base"
        return {
            "mode": "read_tools",
            "tool_calls": [
                {
                    "tool_name": "get_spending_breakdown",
                    "label": f"{start_s}..{end_s}",
                    "args": {
                        "start_date": start_s,
                        "end_date": end_s,
                        "group_by": group_by,
                        "currency_mode": currency_mode,
                        "include_trip_accounts": include_trip,
                    },
                }
            ],
            "reasoning": "mock_spending_breakdown",
        }

    # 5. Coaching / general personal finance advice (always backed by live snapshots!)
    return {
        "mode": "coaching",
        "tool_calls": [],
        "reasoning": "mock_coaching",
    }


def _mock_agent_synthesizer(prompt_text: str, meta: dict[str, Any]) -> str:
    """Grounded deterministic Tier 1 synthesizer response for offline $0 mode."""
    marker = "GROUNDED_DATA_JSON:\n"
    payload: dict[str, Any] = {}
    if marker in prompt_text:
        try:
            payload = json.loads(prompt_text.split(marker, 1)[1].strip())
        except json.JSONDecodeError:
            payload = {}

    locale = str(payload.get("locale") or meta.get("locale") or "vi")
    tool_name = str(payload.get("selected_tool") or meta.get("selected_tool") or "")
    intent = str(payload.get("intent") or meta.get("intent") or "")
    tool_result = payload.get("tool_result") or {}
    action_proposal = payload.get("action_proposal")
    sql_rows = payload.get("sql_rows") or []
    hints = payload.get("formatted_hints") or {}

    if action_proposal:
        title = str(action_proposal.get("title") or "")
        before_tot = hints.get("safe_to_spend_before_total_fmt", "")
        after_tot = hints.get("safe_to_spend_after_total_fmt", "")
        before_day = hints.get("safe_to_spend_before_daily_fmt", "")
        after_day = hints.get("safe_to_spend_after_daily_fmt", "")
        if locale == "vi":
            return (
                f"Mình đã chuẩn bị thẻ xác nhận cho **{title}**.\n"
                f"- Tác động Safe-to-Spend: {before_tot} → {after_tot} "
                f"({before_day}/ngày → {after_day}/ngày).\n"
                "Dữ liệu chưa thay đổi — bạn kiểm tra và bấm **Xác nhận** bên dưới nhé."
            )
        if locale == "ja":
            return (
                f"**{title}**の確認カードを作成しました。\n"
                f"- Safe-to-Spend：{before_tot} → {after_tot}（{before_day}/日 → {after_day}/日）。\n"
                "下の**確認**ボタンを押すまで保存されません。"
            )
        return (
            f"I prepared an action card for **{title}**.\n"
            f"- Safe-to-Spend impact: {before_tot} → {after_tot} "
            f"({before_day}/day → {after_day}/day).\n"
            "No changes have been saved yet — tap **Confirm** below to apply."
        )

    if tool_name == "calculate_safe_to_spend" and tool_result:
        daily_fmt = hints.get("safe_to_spend_daily_fmt", "")
        total_fmt = hints.get("safe_to_spend_total_fmt", "")
        weekly_fmt = hints.get("safe_to_spend_weekly_fmt", "")
        liquid_fmt = hints.get("liquid_balance_base_fmt", "")
        ob_fmt = hints.get("upcoming_obligations_base_fmt", "")
        sav_fmt = hints.get("monthly_savings_target_base_fmt", "")
        days_rem = tool_result.get("days_remaining", 0)
        b_mode = str(tool_result.get("budget_mode") or "liquid_balance")
        inc_fmt = hints.get("monthly_income_base_fmt", "")
        var_fmt = hints.get("cycle_variable_spent_base_fmt", "")
        if b_mode == "paycheck_cycle":
            if locale == "vi":
                return (
                    f"Hôm nay bạn có thể tiêu an toàn {daily_fmt}/ngày "
                    f"(tổng còn {total_fmt} cho {days_rem} ngày còn lại, khoảng {weekly_fmt}/tuần). "
                    f"Dựa trên thu nhập {inc_fmt}, trừ {ob_fmt} chi cố định, {sav_fmt} tiết kiệm và {var_fmt} đã chi."
                )
            if locale == "ja":
                return (
                    f"残り{days_rem}日間で使える金額は合計{total_fmt}"
                    f"（1日あたり{daily_fmt}、週あたり{weekly_fmt}）です。"
                )
            return (
                f"You can safely spend {daily_fmt}/day ({total_fmt} left for the remaining "
                f"{days_rem} days, or {weekly_fmt}/week) from {inc_fmt} income minus {ob_fmt} "
                f"bills, {sav_fmt} savings, and {var_fmt} variable spend."
            )
        if locale == "vi":
            return (
                f"Hôm nay bạn có thể tiêu an toàn {daily_fmt}/ngày "
                f"(tổng còn {total_fmt} cho {days_rem} ngày còn lại, khoảng {weekly_fmt}/tuần). "
                f"Tính từ {liquid_fmt} khả dụng, trừ {ob_fmt} hóa đơn sắp tới và {sav_fmt} mục tiêu tiết kiệm."
            )
        if locale == "ja":
            return (
                f"残り{days_rem}日間で安心して使える金額は合計{total_fmt}"
                f"（1日あたり{daily_fmt}、週あたり{weekly_fmt}）です。"
            )
        return (
            f"You can safely spend {daily_fmt}/day ({total_fmt} left for the remaining "
            f"{days_rem} days, or {weekly_fmt}/week), based on {liquid_fmt} available minus "
            f"{ob_fmt} in upcoming bills and {sav_fmt} for your savings goal."
        )

    if tool_name == "get_spending_breakdown" and tool_result:
        net_fmt = hints.get("total_net_spending_fmt", "")
        tx_cnt = tool_result.get("transaction_count", 0)
        top_b = hints.get("top_buckets") or []
        lines = [f"- {b['label']}: {b['amount_fmt']} ({b['share_pct_fmt']})" for b in top_b]
        if locale == "vi":
            if lines:
                return (
                    f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                    f"bạn đã chi tổng cộng {net_fmt} qua {tx_cnt} giao dịch:\n" + "\n".join(lines)
                )
            return (
                f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                f"chưa có khoản chi nào ({net_fmt})."
            )
        if locale == "ja":
            if lines:
                return (
                    f"{tool_result['start_date']}〜{tool_result['end_date']}の支出合計は"
                    f"{net_fmt}（{tx_cnt}件）です：\n" + "\n".join(lines)
                )
            return f"{tool_result['start_date']}〜{tool_result['end_date']}の支出はありません（{net_fmt}）。"
        if lines:
            return (
                f"You spent {net_fmt} across {tx_cnt} transactions from "
                f"{tool_result['start_date']} to {tool_result['end_date']}:\n" + "\n".join(lines)
            )
        return (
            f"No spending was recorded from {tool_result['start_date']} to "
            f"{tool_result['end_date']} ({net_fmt})."
        )

    if tool_name == "compare_spending_periods" and "comparison_delta" in tool_result:
        delta = tool_result["comparison_delta"]
        cur_p = delta["current_period"]
        base_p = delta["baseline_period"]
        cur_fmt = hints.get("current_total_fmt", "")
        base_fmt = hints.get("baseline_total_fmt", "")
        diff_fmt = hints.get("diff_amount_fmt", "")
        pct_fmt = hints.get("diff_pct_fmt")
        pct_part = f" ({pct_fmt})" if pct_fmt else ""
        cat_lines = [
            f"- {c['label']}: {c['baseline_fmt']} → {c['current_fmt']} ({c['diff_fmt']})"
            for c in (hints.get("top_category_deltas") or [])[:3]
        ]
        if locale == "vi":
            dir_vi = (
                "tăng"
                if delta["direction"] == "higher"
                else ("giảm" if delta["direction"] == "lower" else "không đổi")
            )
            head = (
                f"So sánh kỳ {cur_p['start_date']}–{cur_p['end_date']} ({cur_fmt}) "
                f"với kỳ {base_p['start_date']}–{base_p['end_date']} ({base_fmt}): "
                f"tổng chi {dir_vi} {diff_fmt}{pct_part}."
            )
            return f"{head}\n" + "\n".join(cat_lines) if cat_lines else head
        dir_en = (
            "up"
            if delta["direction"] == "higher"
            else ("down" if delta["direction"] == "lower" else "flat at")
        )
        head = (
            f"Comparing {cur_p['start_date']}–{cur_p['end_date']} ({cur_fmt}) vs "
            f"{base_p['start_date']}–{base_p['end_date']} ({base_fmt}): "
            f"spending is {dir_en} {diff_fmt}{pct_part}."
        )
        return f"{head}\n" + "\n".join(cat_lines) if cat_lines else head

    if tool_name == "search_transactions":
        items = hints.get("items_fmt") or []
        if not items:
            return (
                "Không tìm thấy giao dịch nào khớp."
                if locale == "vi"
                else "No matching transactions were found."
            )
        lines = [
            f"- {it['date']} · {it['merchant']} · {it['amount_fmt']} ({it['category']})"
            for it in items[:8]
        ]
        if locale == "vi":
            return f"Tìm thấy {tool_result.get('total_matched', len(items))} giao dịch:\n" + "\n".join(lines)
        return f"Found {tool_result.get('total_matched', len(items))} transaction(s):\n" + "\n".join(lines)

    if tool_name == "detect_recurring_subscriptions":
        subs = hints.get("subscriptions_fmt") or []
        monthly_fmt = hints.get("total_monthly_fmt", "")
        upcoming_cnt = len(tool_result.get("upcoming_within_3_days") or [])
        if not subs:
            return (
                "Chưa phát hiện gói đăng ký định kỳ nào gần đây."
                if locale == "vi"
                else "No recurring subscriptions were detected recently."
            )
        lines = [f"- {s['merchant']}: {s['amount_fmt']}/{s['cadence']}" for s in subs[:5]]
        if locale == "vi":
            return (
                f"Phát hiện {len(subs)} khoản định kỳ (~{monthly_fmt}/tháng):\n"
                + "\n".join(lines)
                + f"\nCó {upcoming_cnt} khoản sắp đến hạn trong 3 ngày tới."
            )
        return (
            f"Detected {len(subs)} recurring subscription(s) (~{monthly_fmt}/month):\n"
            + "\n".join(lines)
            + f"\n{upcoming_cnt} renewal(s) due within 3 days."
        )

    if tool_name == "detect_spending_anomalies":
        anoms = hints.get("anomalies_fmt") or []
        if not anoms:
            return (
                "Chi tiêu gần đây của bạn ổn định, chưa có khoản nào bất thường."
                if locale == "vi"
                else "Your recent spending is steady with no unusual spikes."
            )
        lines = [
            f"- {a['label']}: {a['current_fmt']} ({a['ratio']}× mức thường {a['baseline_fmt']})"
            if locale == "vi"
            else f"- {a['label']}: {a['current_fmt']} ({a['ratio']}× usual {a['baseline_fmt']})"
            for a in anoms[:4]
        ]
        if locale == "vi":
            return f"Phát hiện {len(anoms)} khoản tăng bất thường:\n" + "\n".join(lines)
        return f"Spotted {len(anoms)} spending spike(s):\n" + "\n".join(lines)

    if tool_name == "reconcile_account_balance" and tool_result:
        acct = tool_result.get("account_name", "")
        actual_fmt = hints.get("actual_fmt", "")
        drift_fmt = hints.get("drift_fmt", "")
        if locale == "vi":
            return f"Đã đối chiếu số dư {acct} thành {actual_fmt} (chênh lệch {drift_fmt})."
        return f"Updated {acct} balance to {actual_fmt} (difference {drift_fmt})."

    if intent == "coaching" or tool_name == "coaching_snapshot":
        multi = hints.get("multi_tool_hints") or []
        sts_h = next((m["hints"] for m in multi if m.get("tool_name") == "calculate_safe_to_spend"), {})
        brk_h = next((m["hints"] for m in multi if m.get("tool_name") == "get_spending_breakdown"), {})
        parts: list[str] = []
        if sts_h.get("safe_to_spend_daily_fmt"):
            if locale == "vi":
                parts.append(
                    f"Hiện bạn còn {sts_h.get('safe_to_spend_total_fmt')} tiêu an toàn "
                    f"(~{sts_h.get('safe_to_spend_daily_fmt')}/ngày) sau khi giữ lại "
                    f"{sts_h.get('monthly_savings_target_base_fmt')} tiết kiệm."
                )
            else:
                parts.append(
                    f"You currently have {sts_h.get('safe_to_spend_total_fmt')} safe to spend "
                    f"(~{sts_h.get('safe_to_spend_daily_fmt')}/day) after setting aside "
                    f"{sts_h.get('monthly_savings_target_base_fmt')} for savings."
                )
        top_b = brk_h.get("top_buckets") or []
        if top_b:
            b0 = top_b[0]
            if locale == "vi":
                parts.append(
                    f"- Nhóm chi lớn nhất tháng này là {b0['label']} ({b0['amount_fmt']}, {b0['share_pct_fmt']}). "
                    "Bạn có thể giữ nhịp chi ở nhóm này nhẹ hơn một chút để tăng dư địa cuối tháng."
                )
            else:
                parts.append(
                    f"- Your top spending category this month is {b0['label']} ({b0['amount_fmt']}, {b0['share_pct_fmt']}). "
                    "Moderating this category is the fastest lever to boost your monthly savings."
                )
        if parts:
            return "\n".join(parts)

    if sql_rows:
        previews = hints.get("sql_previews") or []
        lines = [f"- {p}" for p in previews[:5]]
        if locale == "vi":
            return f"Mình tìm thấy {len(sql_rows)} kết quả từ sổ chi tiêu:\n" + "\n".join(lines)
        return f"Here are the {len(sql_rows)} matching result(s):\n" + "\n".join(lines)

    return ""


def _mock_transcribe_agent_voice(
    user_text: str,
    _meta: dict[str, Any],
    embedded_payload: dict[str, Any] | None,
) -> str:
    if isinstance(embedded_payload, dict) and embedded_payload.get("transcript"):
        return str(embedded_payload["transcript"])
    cleaned = _extract_untrusted_payload(user_text).strip()
    if cleaned and "transcribe" not in cleaned.lower():
        return cleaned
    return "Hôm nay tiêu an toàn được bao nhiêu?"


def _mock_generate_safe_sql(prompt_text: str, _meta: dict[str, Any]) -> dict[str, Any]:
    """Generate clean read-only Postgres SQL over whitelisted analytical tables."""
    lower = prompt_text.lower()
    if "merchant" in lower or "top" in lower or "most expensive" in lower or "largest" in lower:
        sql = (
            "SELECT merchant_raw_sanitized, currency_original, "
            "SUM(amount_base) AS total_amount_base, COUNT(*) AS tx_count "
            "FROM v_spending_transactions "
            "WHERE tx_type = 'expense' "
            "GROUP BY merchant_raw_sanitized, currency_original "
            "ORDER BY total_amount_base DESC LIMIT 20"
        )
    elif "account" in lower or "balance" in lower:
        sql = (
            "SELECT name, account_type, currency, current_balance "
            "FROM accounts ORDER BY current_balance DESC LIMIT 50"
        )
    elif "currency" in lower or "jpy" in lower or "vnd" in lower:
        sql = (
            "SELECT currency_original, COUNT(*) AS tx_count, "
            "SUM(amount_original) AS total_original, SUM(amount_base) AS total_base "
            "FROM v_spending_transactions "
            "WHERE tx_type = 'expense' "
            "GROUP BY currency_original ORDER BY total_base DESC LIMIT 20"
        )
    else:
        sql = (
            "SELECT category_slug, COUNT(*) AS tx_count, SUM(amount_base) AS total_base "
            "FROM v_spending_transactions "
            "WHERE tx_type = 'expense' "
            "GROUP BY category_slug ORDER BY total_base DESC LIMIT 50"
        )
    return {
        "sql": sql,
        "explanation": "Read-only analytical query over RLS-protected spending transactions",
    }
