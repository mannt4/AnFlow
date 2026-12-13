"""Deterministic offline ($0) mock provider for unit tests, CI, and offline local dev.

Produces schema-valid structured extractions for realistic VN / JP / EN emails,
multi-currency code-switched quick-text/voice inputs, batch screenshot fixtures,
real DOM-derived declarative `TemplateSpec` JSONs, and deterministic 768-dim vectors.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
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
        elif task_kind == "entity_resolution_tie_breaker":
            content = json.dumps(_mock_entity_resolution(user_text, meta), ensure_ascii=False)
        elif task_kind == "categorize_transaction":
            content = json.dumps(_mock_categorize_transaction(user_text, meta), ensure_ascii=False)
        elif task_kind == "agent_router":
            content = json.dumps(_mock_agent_router(user_text, meta), ensure_ascii=False)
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
    lower = clause.lower()
    if any(k in lower for k in ("refund", "hoàn tiền", "返金", "cashback")):
        return "refund"
    if any(k in lower for k in ("salary", "lương", "給与", "tiền vào", "credited", "入金")):
        return "income"
    if any(k in lower for k in ("chuyển khoản nội bộ", "internal transfer", "口座間振替")):
        return "transfer"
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


def _mock_agent_router(prompt_text: str, _meta: dict[str, Any]) -> dict[str, Any]:
    lower = prompt_text.lower()
    if any(
        k in lower for k in ("safe to spend", "safe-to-spend", "left to spend", "chi tiêu an toàn")
    ):
        return {
            "intent": "safe_to_spend",
            "selected_tool": "calculate_safe_to_spend",
            "tool_args": {},
            "reasoning": "User asked for safe-to-spend balance",
        }
    if any(k in lower for k in ("reconcile", "actual balance", "cash drift", "đối chiếu")):
        return {
            "intent": "reconcile_balance",
            "selected_tool": "reconcile_account_balance",
            "tool_args": {},
            "reasoning": "User requested account balance reconciliation",
        }
    if any(k in lower for k in ("subscription", "recurring", "ghost", "định kỳ", "サブスク")):
        return {
            "intent": "standard_analytics",
            "selected_tool": "detect_recurring_subscriptions",
            "tool_args": {"lookback_days": 120},
            "reasoning": "User asked about recurring subscriptions",
        }
    if any(k in lower for k in ("anomal", "unusual", "spike", "bất thường")):
        return {
            "intent": "standard_analytics",
            "selected_tool": "detect_spending_anomalies",
            "tool_args": {"period_days": 30},
            "reasoning": "User asked for spending anomaly detection",
        }
    if any(
        k in lower
        for k in (
            "spending",
            "spent",
            "breakdown",
            "how much",
            "total",
            "expense",
            "chi tiêu",
            "支出",
        )
    ):
        return {
            "intent": "standard_analytics",
            "selected_tool": "get_spending_breakdown",
            "tool_args": {"group_by": "category", "currency_mode": "base"},
            "reasoning": "User asked for spending breakdown",
        }
    return {
        "intent": "ad_hoc_sql",
        "selected_tool": None,
        "tool_args": {},
        "reasoning": "Ad-hoc analytical query routed to sandboxed Safe SQL",
    }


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
