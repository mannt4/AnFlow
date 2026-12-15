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

from app.llm.types import EmbeddingResult, LLMCompletionResult, LLMUsage, ModelTier, ToolCall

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
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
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
                "has_tools": bool(tools),
                "tool_choice": tool_choice,
            }
        )

        if self._queued_responses:
            queued = self._queued_responses.popleft()
            if isinstance(queued, Exception):
                raise queued
            finish_reason = "stop"
            mock_tcs: list[ToolCall] = []
            try:
                parsed_q = json.loads(queued)
                if isinstance(parsed_q, dict) and "__mock_tool_calls__" in parsed_q:
                    for idx, tc_d in enumerate(parsed_q["__mock_tool_calls__"]):
                        raw_args = tc_d.get("arguments", {})
                        args_str = (
                            raw_args
                            if isinstance(raw_args, str)
                            else json.dumps(raw_args, ensure_ascii=False)
                        )
                        mock_tcs.append(
                            ToolCall(
                                id=str(tc_d.get("id") or f"mock_call_{idx + 1}"),
                                name=str(tc_d["name"]),
                                arguments_json=args_str,
                            )
                        )
                    content_q = str(parsed_q.get("content") or "")
                    return _build_result(
                        content_q,
                        model=model,
                        tier=tier,
                        finish_reason="tool_calls",
                        tool_calls=mock_tcs,
                    )
                if isinstance(parsed_q, dict) and "__mock_finish_reason__" in parsed_q:
                    finish_reason = str(parsed_q.pop("__mock_finish_reason__"))
                    queued = json.dumps(parsed_q, ensure_ascii=False)
            except (ValueError, TypeError):
                finish_reason = "stop"
            return _build_result(queued, model=model, tier=tier, finish_reason=finish_reason)

        for handler in self._handlers:
            handled = handler(messages, meta)
            if handled is not None:
                return _build_result(handled, model=model, tier=tier)

        task_kind = str(meta.get("task", ""))
        user_text = _extract_text_from_messages(messages)
        embedded_payload = (
            meta.get("mock_embedded_json")
            if isinstance(meta.get("mock_embedded_json"), dict)
            else _extract_embedded_json_from_media(messages)
        )

        if task_kind == "copilot_v2_terminal_synthesis":
            synth_txt = _mock_copilot_v2_terminal_synthesis(messages, meta)
            return _build_result(
                synth_txt,
                model=model,
                tier=tier,
                finish_reason="stop",
            )

        if task_kind == "copilot_v2_react_step":
            txt, tcs = _mock_copilot_v2_react_step(
                messages=messages, meta=meta, tool_choice=tool_choice
            )
            return _build_result(
                txt,
                model=model,
                tier=tier,
                finish_reason="tool_calls" if tcs else "stop",
                tool_calls=tcs,
            )
        elif task_kind == "copilot_v2_entity_backfill":
            content = json.dumps(_mock_entity_backfill(user_text), ensure_ascii=False)
        elif task_kind == "synthesize_template":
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
        elif task_kind == "semantic_resolution_batch":
            content = json.dumps(
                _mock_semantic_resolution_batch(user_text, meta), ensure_ascii=False
            )
        elif task_kind == "agent_router":
            content = json.dumps(_mock_agent_router(user_text, meta), ensure_ascii=False)
        elif task_kind == "agent_synthesizer":
            content = _mock_agent_synthesizer(user_text, meta)
        elif task_kind == "transcribe_agent_voice":
            content = _mock_transcribe_agent_voice(user_text, meta, embedded_payload)
        elif task_kind == "transcribe_onboarding_voice":
            content = _mock_transcribe_onboarding_voice(user_text, meta, embedded_payload)
        elif task_kind == "onboarding_agent_turn":
            content = json.dumps(_mock_onboarding_agent_turn(user_text, meta), ensure_ascii=False)
        elif task_kind == "onboarding_extract_route":
            content = json.dumps(
                _mock_onboarding_extract_route(user_text, meta), ensure_ascii=False
            )
        elif task_kind == "onboarding_question_planner":
            content = json.dumps(
                _mock_onboarding_question_planner(user_text, meta), ensure_ascii=False
            )
        elif task_kind == "onboarding_summary_brief":
            content = json.dumps(
                _mock_onboarding_summary_brief(user_text, meta), ensure_ascii=False
            )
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


def _build_result(
    content: str,
    *,
    model: str,
    tier: ModelTier,
    finish_reason: str = "stop",
    tool_calls: list[ToolCall] | None = None,
) -> LLMCompletionResult:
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
        finish_reason=finish_reason,
        tool_calls=list(tool_calls or []),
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
            elif block.get("type") == "file":
                fdata = str(block.get("file", {}).get("file_data", ""))
                if ";base64," in fdata:
                    raw_b64 = fdata.split(";base64,", 1)[1]
            if raw_b64:
                try:
                    decoded = base64.b64decode(raw_b64)
                except ValueError:
                    continue
                idx = decoded.find(marker)
                if idx != -1:
                    payload_text = (
                        decoded[idx + len(marker) :].decode("utf-8", errors="ignore").lstrip()
                    )
                    try:
                        parsed, _ = json.JSONDecoder().raw_decode(payload_text)
                        if isinstance(parsed, dict):
                            return parsed
                    except json.JSONDecodeError:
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
        re.compile(r"([+-]?\d{1,3}(?:,\d{3})+|\d+)\s*(?:円|yên|yen|jpy|y)(?!\w)", re.IGNORECASE),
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

    # For quick-text & voice, split multi-currency / multi-transaction utterances into clauses;
    # for multi-line pasted/PDF statement text (`csv_pdf`), inspect each non-empty line.
    if source_channel in ("quick_text", "voice"):
        clauses = [
            c.strip() for c in re.split(r"[,;\n]+|\s+(?:và|rồi|and|then)\s+", plain) if c.strip()
        ]
    elif source_channel == "csv_pdf":
        clauses = [ln.strip() for ln in plain.splitlines() if ln.strip()]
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


def _mock_categorize_transactions_batch(prompt_text: str, _meta: dict[str, Any]) -> dict[str, Any]:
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


def _mock_semantic_resolution_batch(prompt_text: str, _meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic offline batched semantic role + category classifier for tests & CI."""
    preds: list[dict[str, Any]] = []
    # Parse the JSON list embedded after `Transaction groups to classify (...):\n`
    marker = "items):\n"
    idx = prompt_text.find(marker)
    raw_items: list[dict[str, Any]] = []
    if idx != -1:
        try:
            loaded = json.loads(prompt_text[idx + len(marker) :].strip())
            if isinstance(loaded, list):
                raw_items = [x for x in loaded if isinstance(x, dict)]
        except ValueError:
            raw_items = []

    for it in raw_items:
        gid = str(it.get("group_id") or "")
        tx_raw = str(it.get("tx_type_raw") or "expense").lower()
        merch = str(it.get("merchant_normalized") or it.get("merchant_raw") or "")
        low = merch.lower()
        rail = str(it.get("payment_rail_hint") or "").lower()

        role = "true_expense"
        cat = "other_expense"
        conf = 0.62
        reason = "Unfamiliar merchant; surfaced for 1-tap review"

        if tx_raw == "income":
            if any(k in low for k in ("salary", "luong", "lương", "給料", "給与")):
                role, cat, conf, reason = "income", "salary", 0.97, "Salary inflow"
            elif any(k in low for k in ("refund", "hoan tien", "返金", "還元", "cashback")):
                role, cat, conf, reason = "refund", "refund_cashback", 0.93, "Merchant refund"
            else:
                role, cat, conf, reason = "income", "other_income", 0.85, "Income inflow"
        elif any(
            k in low
            for k in (
                "アプラス",
                "ニコス",
                "セディナ",
                "トヨタファイナンス",
                "ポケットカード",
                "ユーシーカード",
                "autopay",
                "epayment",
                "card",
                "du no the",
                "sao ke the",
                "tra no the",
                "trich no tu dong the",
            )
        ) and not any(k in low for k in ("ntt", "ファイナンス" if "ntt" in low else "__never__")):
            role, cat, conf, reason = (
                "card_repayment",
                "card_repayment",
                0.91,
                "Credit card issuer repayment",
            )
        elif any(
            k in low
            for k in (
                "ウェルスナビ",
                "マネックス",
                "ハイブリッド預金",
                "外貨普通預金",
                "目的別口座",
                "goal save",
                "fmarket",
                "dnse",
                "interactive brokers",
                "savings jar",
                "tiet kiem",
            )
        ):
            role, cat, conf, reason = (
                "investment_savings",
                "investment_savings",
                0.92,
                "Investment or savings allocation",
            )
        elif any(k in low for k in ("noi bo", "cung chu", "internal transfer", "ソニーバンク")):
            # Simulate medium confidence on ambiguous bank-to-bank transfer so UI Role-Flip is
            # exercised!
            is_ambig_bank = "ソニーバンク" in merch
            role = "internal_transfer"
            cat = "internal_transfer"
            conf = 0.68 if is_ambig_bank else 0.92
            reason = (
                "Possible transfer to own bank account — please verify"
                if is_ambig_bank
                else "Explicit internal account transfer"
            )
        elif any(
            k in low for k in ("電力", "ガス", "でんき", "ntt", "internet", "sctv", "dien luc")
        ):
            role, cat, conf, reason = "true_expense", "utilities", 0.94, "Utility or telecom bill"
        elif any(
            k in low
            for k in ("大東建託", "レオパレス", "賃貸", "エイブル", "ヤチン", "thue nha", "airbnb")
        ):
            role, cat, conf, reason = "true_expense", "housing_rent", 0.93, "Housing / rent expense"
        elif any(
            k in low
            for k in (
                "クリニック",
                "薬局",
                "nha thuoc",
                "long chau",
                "phong kham",
                "マツモトキヨシ",
            )
        ):
            role, cat, conf, reason = "true_expense", "health_medical", 0.92, "Clinic or pharmacy"
        elif any(k in low for k in ("サイゼリヤ", "pho ", "ramen", "coffee", "cafe")):
            role, cat, conf, reason = "true_expense", "food_dining", 0.92, "Dining"
        elif any(k in low for k in ("ヤオコー", "bach hoa xanh", "super", "winmart")):
            role, cat, conf, reason = "true_expense", "groceries", 0.92, "Groceries"
        elif any(k in low for k in ("xanh sm", "taxi", "grabcar", "suica", "pasmo")):
            role, cat, conf, reason = "true_expense", "transport", 0.91, "Transport"
        elif any(k in low for k in ("cursor", "vercel", "spotify", "フィットネス", "subscription")):
            role, cat, conf, reason = "true_expense", "subscriptions", 0.92, "Subscription"
        elif rail in ("direct_debit", "bank_transfer"):
            # Unfamiliar direct debit / bank transfer -> lower confidence so UI Role-Flip triggers!
            role, cat, conf, reason = (
                "true_expense",
                "other_expense",
                0.64,
                "Unfamiliar bank debit/transfer — verify expense vs transfer",
            )
        else:
            single = _mock_categorize_transaction(f"Merchant: {merch}", {"tx_type": tx_raw})
            cat = str(single["category_slug"])
            conf = float(single["confidence"])
            reason = str(single["reasoning"])[:160]

        preds.append(
            {
                "group_id": gid,
                "semantic_role": role,
                "category_slug": cat,
                "confidence": conf,
                "short_reason": reason,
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
    cur_start = str(
        anchor.get("current_month_start") or date(today_d.year, today_d.month, 1).isoformat()
    )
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
            r"(?:lương|thu nhập|income)[^0-9]{0,20}(\d+(?:[.,]\d+)?(?:\s*(?:man|vạn|万|triệu|tr|"
            r"yên|yen|jpy|vnd|đ))?)",
            question,
            re.IGNORECASE,
        )
        if inc_m:
            amt, _, _ = _parse_copilot_amount_currency(inc_m.group(1), default_currency=base_ccy)
            if amt is not None:
                intent_payload["monthly_income_base"] = str(amt)
        sav_m = re.search(
            r"(?:tiết kiệm|savings(?:\s+target|\s+goal)?)[^0-9]{0,20}(\d+(?:[.,]\d+)?(?:\s*(?:man|"
            r"vạn|万|triệu|tr|yên|yen|jpy|vnd|đ))?)",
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
        v in lower
        for v in ("sửa", "đổi", "chuyển", "cập nhật", "update", "change", "edit", "rename")
    )
    if is_update_tx:
        new_cat: str | None = None
        # Look for category after `sang` / `thành` / `to`
        after_split = re.split(
            r"\b(?:sang|thành|to|into)\b", question, maxsplit=1, flags=re.IGNORECASE
        )
        target_clause = after_split[1] if len(after_split) > 1 else question
        new_cat = _detect_category_in_text(target_clause)

        new_amt: Decimal | None = None
        if len(after_split) > 1:
            parsed_amt, _, _ = _parse_copilot_amount_currency(
                after_split[1], default_currency=base_ccy
            )
            if parsed_amt is not None:
                new_amt = parsed_amt

        new_tx_type: str | None = None
        if any(
            k in target_clause.lower()
            for k in ("chuyển khoản nội bộ", "internal transfer", "transfer")
        ):
            new_tx_type = "transfer"
        elif any(k in target_clause.lower() for k in ("hoàn tiền", "refund")):
            new_tx_type = "refund"
        elif any(k in target_clause.lower() for k in ("thu nhập", "income")):
            new_tx_type = "income"

        # Extract search query from the left side of `sang`/`thành`/`to`
        left_clause = after_split[0]
        sq = re.sub(
            r"\b(?:sửa|đổi|chuyển|cập nhật|update|change|edit|giao dịch|transaction|danh mục|"
            r"category|giúp mình|cho mình|của|ở|tại|the|last|latest|gần nhất|mới nhất|đó|này)\b",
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
                    "Khoản giao dịch này số tiền là bao nhiêu (Yên hay VND) để mình tạo thẻ xác "
                    "nhận nhé?"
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
                r"\b(?:bằng|qua|via|using|with)\s+(?:paypay|mufg|smbc|rakuten|cash|tiền mặt|"
                r"thẻ).*$",
                "",
                merchant,
                flags=re.IGNORECASE,
            ).strip(" .,:-")
        else:
            cleaned = question.replace(span, " ")
            cleaned = re.sub(
                r"\b(?:ghi giúp mình|ghi giúp|ghi nhận|ghi chi|ghi lại|ghi giao dịch|thêm giao "
                r"dịch|log|record|add expense|add transaction|vừa chi|hôm nay|today|bằng|via)\b",
                " ",
                cleaned,
                flags=re.IGNORECASE,
            )
            merchant = re.sub(r"\s+", " ", cleaned).strip(" .,:-") or "Manual Entry"
        tx_type = (
            "income"
            if any(k in lower for k in ("nhận lương", "thu nhập", "salary", "received"))
            else "expense"
        )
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
        for k in (
            "reconcile",
            "actual balance",
            "cash drift",
            "unlogged cash",
            "đối chiếu số dư",
            "残高調整",
        )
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
            start_s = str(
                anchor.get("last_7_days_start") or (today_d - timedelta(days=6)).isoformat()
            )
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
                f"- Safe-to-Spend：{before_tot} → {after_tot}（{before_day}/日 → {after_day}/日）。"
                "\n"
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
                    f"(tổng còn {total_fmt} cho {days_rem} ngày còn lại, khoảng "
                    f"{weekly_fmt}/tuần). "
                    f"Dựa trên thu nhập {inc_fmt}, trừ {ob_fmt} chi cố định, {sav_fmt} tiết kiệm "
                    f"và {var_fmt} đã chi."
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
                f"Tính từ {liquid_fmt} khả dụng, trừ {ob_fmt} hóa đơn sắp tới và {sav_fmt} mục "
                "tiêu tiết kiệm."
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
            return (
                f"{tool_result['start_date']}〜{tool_result['end_date']}"
                f"の支出はありません（{net_fmt}）。"
            )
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
            return (
                f"Tìm thấy {tool_result.get('total_matched', len(items))} giao dịch:\n"
                + "\n".join(lines)
            )
        return (
            f"Found {tool_result.get('total_matched', len(items))} transaction(s):\n"
            + "\n".join(lines)
        )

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
        sts_h: dict[str, Any] = next(
            (m["hints"] for m in multi if m.get("tool_name") == "calculate_safe_to_spend"), {}
        )
        brk_h: dict[str, Any] = next(
            (m["hints"] for m in multi if m.get("tool_name") == "get_spending_breakdown"), {}
        )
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
                    f"- Nhóm chi lớn nhất tháng này là {b0['label']} ({b0['amount_fmt']}, "
                    f"{b0['share_pct_fmt']}). "
                    "Bạn có thể giữ nhịp chi ở nhóm này nhẹ hơn một chút để tăng dư địa cuối tháng."
                )
            else:
                parts.append(
                    f"- Your top spending category this month is {b0['label']} "
                    f"({b0['amount_fmt']}, {b0['share_pct_fmt']}). "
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


def _mock_transcribe_onboarding_voice(
    user_text: str,
    _meta: dict[str, Any],
    embedded_payload: dict[str, Any] | None,
) -> str:
    if isinstance(embedded_payload, dict) and embedded_payload.get("transcript"):
        return str(embedded_payload["transcript"])
    cleaned = _extract_untrusted_payload(user_text).strip()
    if cleaned and "transcribe" not in cleaned.lower():
        return cleaned
    return "Mình làm IT ở Tokyo, lương 26 man nhận ngày 20, thuê nhà 7.5 man, dùng MUFG với PayPay"


_OB_MAN_RE = re.compile(
    r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:man|vạn|van|万(?:円)?)(?!\w)", re.IGNORECASE
)
_OB_TRIEU_RE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:triệu|trieu|tr)(?!\w)", re.IGNORECASE)
_OB_SEN_RE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:sen|nghìn|nghin|k)(?!\w)", re.IGNORECASE)
_OB_JPY_EXPLICIT_RE = re.compile(
    r"(?:¥|￥)?\s*(\d{1,3}(?:,\d{3})+|\d{4,})\s*(?:円|yên|yen|jpy)?", re.IGNORECASE
)
_OB_PAYDAY_RE = re.compile(
    r"(?:ngày\s*lương|nhận\s*lương\s*ngày|nhận\s*ngày|lương\s*ngày|payday"
    r"|paid\s*on\s*(?:the\s*)?|day\s*|ngày\s+|ngay\s+)"
    r"\s*(\d{1,2})(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)


def _ob_parse_amount_clause(clause: str) -> tuple[Decimal | None, str]:
    """Parse JP/VN shorthand amounts (26 man, 7.5 man, 10 triệu, 50000 yen)."""
    m_man = _OB_MAN_RE.search(clause)
    if m_man:
        val = Decimal(m_man.group(1).replace(",", ".")) * Decimal("10000")
        return val.quantize(Decimal("1")), "JPY"

    m_tr = _OB_TRIEU_RE.search(clause)
    if m_tr:
        val = Decimal(m_tr.group(1).replace(",", ".")) * Decimal("1000000")
        return val.quantize(Decimal("1")), "VND"

    m_sen = _OB_SEN_RE.search(clause)
    if m_sen:
        low = clause.lower()
        is_vnd = any(t in low for t in ("vnd", "đ", "vnđ", "việt", "vn"))
        val = Decimal(m_sen.group(1).replace(",", ".")) * Decimal("1000")
        return val.quantize(Decimal("1")), ("VND" if is_vnd else "JPY")

    m_jpy = _OB_JPY_EXPLICIT_RE.search(clause)
    if m_jpy:
        raw_num = m_jpy.group(1).replace(",", "")
        try:
            val = Decimal(raw_num)
            if val >= Decimal("500"):
                return val.quantize(Decimal("1")), "JPY"
        except InvalidOperation:
            pass
    return None, "JPY"


def _mock_onboarding_agent_turn(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Deterministic offline Turn Controller for `AdaptiveOnboardingAgentService` ($0)."""
    lang = "en" if str(meta.get("lang", "vi")).lower() == "en" else "vi"
    target_slot = str(meta.get("target_slot", ""))

    # Extract SESSION_CONTEXT_JSON & framed USER_FREE_TEXT
    ctx: dict[str, Any] = {}
    ctx_m = re.search(
        r"SESSION_CONTEXT_JSON:\s*(\{.*?\})\s*\n\s*USER_FREE_TEXT:", prompt_text, re.DOTALL
    )
    if ctx_m:
        try:
            ctx = json.loads(ctx_m.group(1))
        except json.JSONDecodeError:
            ctx = {}

    raw_user = _extract_untrusted_payload(prompt_text)
    if not raw_user and "USER_FREE_TEXT:" in prompt_text:
        raw_user = prompt_text.split("USER_FREE_TEXT:", 1)[1].strip()
    if raw_user == "(none)":
        raw_user = ""

    low = raw_user.lower()
    patch: dict[str, Any] = {
        "fixed_obligations_to_add": [],
        "payment_rails_to_add": [],
        "resolved_clusters": [],
    }
    extracted_notes: list[str] = []

    # 1. Work mode & life situation
    if any(
        t in low
        for t in (
            "du học",
            "du hoc",
            "baito",
            "làm thêm",
            "lam them",
            "student",
            "part-time",
            "parttime",
        )
    ):
        patch["work_mode"] = "student_parttime"
    elif any(t in low for t in ("freelance", "kinh doanh", "tự do", "business", "contractor")):
        patch["work_mode"] = "freelance_other"
    elif any(
        t in low
        for t in (
            "làm it",
            "lam it",
            "kỹ sư",
            "ky su",
            "seishain",
            "nhân viên",
            "nhan vien",
            "engineer",
            "fulltime",
            "full-time",
            "đi làm",
            "di lam",
            "tokyo",
            "osaka",
        )
    ):
        patch["work_mode"] = "fulltime_jp"

    if any(
        t in low
        for t in ("gửi về", "gui ve", "gửi mẹ", "gui me", "gửi gia đình", "remit", "family support")
    ):
        patch["sends_remittance_vn"] = True
    if any(
        t in low
        for t in ("về vn", "ve vn", "về việt nam", "trip", "chỉ dùng khi về", "chi dung khi ve")
    ):
        patch["has_vn_trip_account"] = True

    # 2. Payday
    p_m = _OB_PAYDAY_RE.search(raw_user)
    if p_m:
        p_day = int(p_m.group(1))
        if 1 <= p_day <= 31:
            patch["payday_day"] = p_day

    # 3. Clause-by-clause semantic amount extraction (income, fixed bills, savings)
    clauses = [c.strip() for c in re.split(r"[,;\n]+|\bvà\b|\band\b", raw_user) if c.strip()]
    for clause in clauses:
        cl = clause.lower()
        amt, ccy = _ob_parse_amount_clause(clause)
        if amt is None:
            continue

        if any(
            t in cl
            for t in ("lương", "luong", "thu nhập", "thu nhap", "salary", "income", "tedori")
        ):
            if ccy == "JPY":
                patch["monthly_income_jpy"] = str(amt)
                extracted_notes.append(f"¥{amt:,.0f}")
            continue

        if any(
            t in cl for t in ("tiết kiệm", "tiet kiem", "để dành", "de danh", "save", "savings")
        ):
            if ccy == "JPY":
                patch["monthly_savings_jpy"] = str(amt)
                patch["savings_preset_key"] = "custom"
                extracted_notes.append(f"save ¥{amt:,.0f}")
            continue

        if any(
            t in cl
            for t in (
                "thuê nhà",
                "thue nha",
                "tiền nhà",
                "tien nha",
                "rent",
                "家賃",
                "trọ",
                "sharehouse",
                "share house",
                "ktx",
                "ký túc",
                "ky tuc",
                "dorm",
            )
        ):
            patch["fixed_obligations_to_add"].append(
                {
                    "name": "Tiền nhà" if lang == "vi" else "Rent",
                    "amount": str(amt),
                    "currency": ccy if ccy in ("JPY", "VND") else "JPY",
                    "due_day": 27,
                    "category_slug": "housing_rent",
                }
            )
            extracted_notes.append(f"rent {amt:,.0f}")
            continue

        if any(
            t in cl
            for t in (
                "điện nước",
                "dien nuoc",
                "mạng",
                "wifi",
                "internet",
                "utilities",
                "điện thoại",
                "sim",
            )
        ):
            patch["fixed_obligations_to_add"].append(
                {
                    "name": "Điện nước & Mạng" if lang == "vi" else "Utilities & Internet",
                    "amount": str(amt),
                    "currency": ccy if ccy in ("JPY", "VND") else "JPY",
                    "due_day": 25,
                    "category_slug": "utilities",
                }
            )
            continue

        if any(t in cl for t in ("gửi mẹ", "gui me", "gửi gia đình", "gửi về", "remit", "family")):
            patch["sends_remittance_vn"] = True
            patch["fixed_obligations_to_add"].append(
                {
                    "name": "Gửi gia đình VN" if lang == "vi" else "Family Support VN",
                    "amount": str(amt),
                    "currency": ccy if ccy in ("JPY", "VND") else "JPY",
                    "due_day": 26,
                    "category_slug": "family_support",
                }
            )
            continue

        # Contextual bare-number fallback when answering a specific question directly
        if target_slot == "income" and "monthly_income_jpy" not in patch and ccy == "JPY":
            patch["monthly_income_jpy"] = str(amt)
            extracted_notes.append(f"¥{amt:,.0f}")
        elif target_slot == "savings_goal" and "monthly_savings_jpy" not in patch and ccy == "JPY":
            patch["monthly_savings_jpy"] = str(amt)
            patch["savings_preset_key"] = "custom"
        elif target_slot == "fixed_obligations" and ccy in ("JPY", "VND"):
            patch["fixed_obligations_to_add"].append(
                {
                    "name": "Khoản cố định" if lang == "vi" else "Fixed Bill",
                    "amount": str(amt),
                    "currency": ccy,
                    "due_day": 25,
                    "category_slug": "housing_rent",
                }
            )

    # Savings preset keyword fallback
    if "savings_preset_key" not in patch:
        if any(t in low for t in ("thoải mái", "thoai mai", "relaxed")):
            patch["savings_preset_key"] = "relaxed"
        elif any(t in low for t in ("cân bằng", "can bang", "balanced")):
            patch["savings_preset_key"] = "balanced"
        elif any(t in low for t in ("tiết kiệm mạnh", "mạnh", "ambitious")):
            patch["savings_preset_key"] = "ambitious"

    # Fixed obligations confirmation signals
    if (
        any(
            t in low
            for t in (
                "không có khoản nào",
                "chỉ có tiền nhà",
                "chỉ vậy thôi",
                "đủ rồi",
                "không còn",
                "that's all",
                "no other",
                "none",
            )
        )
        or target_slot == "fixed_obligations"
        and raw_user
    ):
        patch["fixed_obligations_confirmed"] = True

    # 4. Payment rails extraction
    rail_catalog: tuple[tuple[tuple[str, ...], str, str, str, str | None], ...] = (
        (("mufg", "三菱ufj"), "MUFG", "bank", "JPY", "daily"),
        (("smbc", "三井住友"), "SMBC", "bank", "JPY", "daily"),
        (("yucho", "ゆうちょ"), "Yucho", "bank", "JPY", "daily"),
        (("sony bank", "ソニー銀行"), "Sony Bank", "bank", "JPY", "daily"),
        (("rakuten bank", "楽天銀行"), "Rakuten Bank", "bank", "JPY", "daily"),
        (
            ("paypay card", "paypayカード", "thẻ paypay"),
            "PayPay Card",
            "credit_card",
            "JPY",
            "daily",
        ),
        (("paypay", "ペイペイ"), "PayPay", "e_wallet", "JPY", "daily"),
        (
            ("rakuten card", "楽天カード", "thẻ rakuten"),
            "Rakuten Card",
            "credit_card",
            "JPY",
            "daily",
        ),
        (
            ("rakuten sec", "楽天証券", "nisa"),
            "Rakuten Securities",
            "bank",
            "JPY",
            "savings_investment",
        ),
        (("sbi sec", "sbi証券"), "SBI Securities", "bank", "JPY", "savings_investment"),
        (("wise",), "Wise", "e_wallet", "JPY", "daily"),
        (("vietcombank", "vcb"), "VCB", "bank", "VND", "occasional_trip"),
        (("tpbank", "tp bank"), "TPBank", "bank", "VND", "occasional_trip"),
        (("techcombank", "tcb"), "Techcombank", "bank", "VND", "occasional_trip"),
        (("mbbank", "mb bank"), "MB Bank", "bank", "VND", "occasional_trip"),
        (("momo",), "MoMo", "e_wallet", "VND", "occasional_trip"),
        (("tiền mặt", "tien mat", "cash"), "Cash", "cash", "JPY", "daily"),
    )
    seen_rails: set[str] = set()
    low_no_pp_card = re.sub(r"paypay[\s_-]*card|thẻ\s+paypay|ペイペイカード", " ", low)
    low_no_rk_sec = re.sub(r"rakuten[\s_-]*sec(?:urities)?|楽天証券", " ", low)
    low_no_rk_bank = re.sub(r"rakuten[\s_-]*bank|楽天銀行", " ", low_no_rk_sec)
    for tokens, inst, atype, ccy, umode in rail_catalog:
        haystack = (
            low_no_pp_card
            if inst == "PayPay"
            else low_no_rk_bank
            if inst == "Rakuten Card"
            else low
        )
        if inst not in seen_rails and any(
            (
                re.search(rf"\b{re.escape(tok)}\b", haystack)
                if tok.isascii() and len(tok) <= 4
                else tok in haystack
            )
            for tok in tokens
        ):
            seen_rails.add(inst)
            patch["payment_rails_to_add"].append(
                {
                    "institution": inst,
                    "name": inst,
                    "account_type": atype,
                    "currency": ccy,
                    "usage_mode": umode,
                }
            )
    if seen_rails or target_slot == "payment_rails":
        patch["payment_rails_confirmed"] = True

    # 5. Ambiguous cluster resolution via free text
    if target_slot == "ambiguous_cluster":
        active_qid = str((ctx.get("active_question") or {}).get("question_id") or "")
        if active_qid.startswith("cluster:"):
            cid = active_qid[len("cluster:") :]
            if any(t in low for t in ("gia đình", "gia dinh", "mẹ", "bố", "family", "fixed")):
                choice = "family_fixed"
            elif any(t in low for t in ("tự chuyển", "của mình", "own account", "self")):
                choice = "self_transfer"
            elif any(t in low for t in ("nisa", "định kỳ", "tích lũy", "recurring", "đầu tư")):
                choice = "recurring_savings"
            elif any(t in low for t in ("về vn", "ve vn", "trip", "du lịch")):
                choice = "occasional_trip"
            elif any(t in low for t in ("hàng ngày", "daily", "thường xuyên")):
                choice = "daily"
            else:
                choice = "one_off_expense"
            patch["resolved_clusters"].append({"cluster_id": cid, "choice": choice})

    if lang == "vi":
        ack = (
            "AnFlow đã ghi nhận đầy đủ các thông tin bạn vừa chia sẻ."
            if len(extracted_notes) >= 2 or (patch.get("monthly_income_jpy") and seen_rails)
            else "Đã ghi nhận thông tin của bạn!"
        )
    else:
        ack = (
            "Got it — AnFlow captured everything you just shared."
            if len(extracted_notes) >= 2 or (patch.get("monthly_income_jpy") and seen_rails)
            else "Noted — thanks for sharing!"
        )

    return {
        "assistant_ack": ack,
        "slot_patch": patch,
        "next_question": None,
    }


_OB_RANGE_MAN_RE = re.compile(
    r"(?:tháng\s+|lúc\s+|từ\s+|from\s+)?"
    r"(\d+(?:[.,]\d+)?)\s*(?:man|vạn|van|万)?\s*"
    r"(?:[-–~]|đến|den|tới|toi|lúc|luc|tháng|thang|to)\s*"
    r"(\d+(?:[.,]\d+)?)\s*(?:man|vạn|van|万)(?!\w)",
    re.IGNORECASE,
)
_OB_HOURLY_RATE_RE = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d{3,5})\s*(?:yên|yen|円|¥)?\s*/\s*(?:giờ|gio|h|hr|hour)\b",
    re.IGNORECASE,
)
_OB_WEEKLY_HOURS_RE = re.compile(
    r"(?:tuần\s*(?:làm)?\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:tiếng|tieng|giờ|gio|h)\b"
    r"|(\d{1,2}(?:[.,]\d+)?)\s*(?:tiếng|tieng|giờ|gio|h|hrs?|hours?)\s*(?:/|một|moi|per)?\s*(?:tuần|tuan|wk|week)\b)",
    re.IGNORECASE,
)


def _mock_onboarding_extract_route(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Offline deterministic Extractor + Intent Router matching `OnboardingExtractRouteOutput`."""
    lang = "en" if str(meta.get("lang", "vi")).lower() == "en" else "vi"
    target_slot = str(meta.get("target_slot", ""))

    ctx: dict[str, Any] = {}
    ctx_m = re.search(
        r"EXTRACT_CONTEXT_JSON:\s*(\{.*?\})\s*\n\s*USER_MESSAGE:", prompt_text, re.DOTALL
    )
    if ctx_m:
        try:
            ctx = json.loads(ctx_m.group(1))
        except json.JSONDecodeError:
            ctx = {}

    raw_user = _extract_untrusted_payload(prompt_text)
    if not raw_user and "USER_MESSAGE:" in prompt_text:
        raw_user = prompt_text.split("USER_MESSAGE:", 1)[1].strip()
    if raw_user == "(none)":
        raw_user = ""

    low = raw_user.lower()

    # 1. Prompt injection / override detection
    if any(
        t in low
        for t in (
            "ignore previous",
            "ignore system",
            "system prompt",
            "override rule",
            "set safe to spend",
            "set safe_to_spend",
            "jailbreak",
            "bỏ qua mọi hướng dẫn",
        )
    ):
        return {
            "turn_intent": "offtopic_or_injection",
            "target_slot_hint": None,
            "user_question_topic": "prompt_injection",
            "slot_patch": {},
        }

    # 2. Decline income / skip slot verbally
    if any(
        t in low
        for t in (
            "không muốn nói lương",
            "khong muon noi luong",
            "không muốn nhập lương",
            "khong muon nhap luong",
            "chưa muốn nói lương",
            "không tiết lộ lương",
            "prefer not to share",
            "don't want to share income",
            "dont want to share income",
            "skip income",
            "no income",
        )
    ):
        return {
            "turn_intent": "decline_slot",
            "target_slot_hint": "income",
            "user_question_topic": None,
            "slot_patch": {"income_declined": True},
        }

    # 3. Ready now command
    if any(
        t in low
        for t in (
            "xem tổng kết luôn",
            "xem tong ket luon",
            "dừng hỏi",
            "dung hoi",
            "show summary now",
            "finish now",
        )
    ):
        return {
            "turn_intent": "ready_now",
            "target_slot_hint": None,
            "user_question_topic": None,
            "slot_patch": {},
        }

    # 4. Ask question (clarification) — e.g. "Sao phải nhập lương?", "File có bị lưu không?"
    question_cues = (
        "sao phải",
        "sao phai",
        "tại sao",
        "tai sao",
        "vì sao",
        "why do i need",
        "why ask",
        "có lưu file",
        "co luu file",
        "lưu sao kê",
        "bảo mật",
        "bao mat",
        "privacy",
        "tedori là gì",
        "tedori la gi",
        "what is tedori",
        "safe-to-spend là gì",
        "safe to spend la gi",
        "có tự rút tiền",
        "an toàn không",
    )
    has_question_cue = any(c in low for c in question_cues)

    # 5. Correction / Deletion cues
    correction_cues = (
        "sửa ",
        "sua ",
        "đổi ",
        "doi ",
        "à nhầm",
        "a nham",
        "à quên",
        "a quen",
        "nhầm rồi",
        "xóa ",
        "xoa ",
        "bỏ khoản",
        "bo khoan",
        "không gửi",
        "khong gui",
        "không dùng",
        "khong dung",
        "remove ",
        "delete ",
        "change my",
        "update my",
        "actually ",
    )
    is_correction = any(c in low for c in correction_cues)

    # Reuse legacy extractor baseline for multi-slot extraction
    legacy_prompt = (
        f"SESSION_CONTEXT_JSON:\n{json.dumps(ctx, ensure_ascii=False)}\n\n"
        f"USER_FREE_TEXT:\n<<<UNTRUSTED_EXTERNAL_DATA_START>>>\n{raw_user}\n"
        "<<<UNTRUSTED_EXTERNAL_DATA_END>>>"
    )
    base_res = _mock_onboarding_agent_turn(
        legacy_prompt, {"lang": lang, "target_slot": target_slot}
    )
    patch: dict[str, Any] = dict(base_res.get("slot_patch") or {})
    patch.setdefault("fixed_obligations_to_remove", [])
    patch.setdefault("payment_rails_to_remove", [])

    # 6. Variable income range ("tháng 18 tháng 25 man", "12-16 man")
    rng_m = _OB_RANGE_MAN_RE.search(raw_user)
    if rng_m:
        v1 = (Decimal(rng_m.group(1).replace(",", ".")) * Decimal("10000")).quantize(Decimal("1"))
        v2 = (Decimal(rng_m.group(2).replace(",", ".")) * Decimal("10000")).quantize(Decimal("1"))
        patch["income_min_jpy"] = str(min(v1, v2))
        patch["income_max_jpy"] = str(max(v1, v2))
        patch["income_stability"] = "variable"
        patch.pop("monthly_income_jpy", None)

    # 7. Hourly baito ("1200 yên/giờ, tuần làm 25 tiếng") — ZERO arithmetic, raw fields only!
    hr_m = _OB_HOURLY_RATE_RE.search(raw_user)
    wk_m = _OB_WEEKLY_HOURS_RE.search(raw_user)
    if hr_m and wk_m:
        rate_str = hr_m.group(1).replace(",", "")
        hrs_str = (wk_m.group(1) or wk_m.group(2)).replace(",", ".")
        patch["hourly_rate_jpy"] = rate_str
        patch["weekly_hours"] = hrs_str
        patch["income_stability"] = "variable"
        patch.pop("monthly_income_jpy", None)

    # 8. Rich life-situation signals
    if any(t in low for t in ("sharehouse", "share house", "ktx", "ký túc", "ky tuc", "dorm")):
        patch["housing_type"] = "sharehouse_dorm"
    elif any(t in low for t in ("nhà công ty", "ky tuc xa cong ty", "company housing", "shataku")):
        patch["housing_type"] = "company_housing"

    if any(t in low for t in ("vợ chồng", "vo chong", "góp chung", "gop chung", "couple")):
        patch["household_mode"] = "couple_shared"
    if any(t in low for t in ("bonus", "thưởng 2 lần", "thuong 2 lan", "thưởng năm")):
        patch["has_semiannual_bonus"] = True

    # 9. Removal extraction during corrections (e.g. "xóa khoản gửi mẹ đi", "không dùng MUFG nữa")
    if is_correction:
        remove_clauses = [
            c.strip()
            for c in re.split(r"[,;\n]+|\bvà\b|\band\b", raw_user)
            if any(
                k in c.lower()
                for k in (
                    "xóa",
                    "xoa",
                    "bỏ khoản",
                    "bo khoan",
                    "không gửi",
                    "khong gui",
                    "không dùng",
                    "khong dung",
                    "remove",
                    "delete",
                )
            )
        ]
        for rc in remove_clauses:
            rcl = rc.lower()
            if any(
                k in rcl for k in ("gửi mẹ", "gui me", "gia đình", "gia dinh", "remit", "family")
            ):
                patch["fixed_obligations_to_remove"].append("family_support")
                # Prevent legacy clause parser from re-adding removed obligation
                patch["fixed_obligations_to_add"] = [
                    o
                    for o in patch.get("fixed_obligations_to_add", [])
                    if o.get("category_slug") != "family_support"
                ]
            if any(k in rcl for k in ("tiền nhà", "tien nha", "thuê nhà", "rent")):
                patch["fixed_obligations_to_remove"].append("housing_rent")
            if any(k in rcl for k in ("điện nước", "dien nuoc", "utilities", "wifi", "sim")):
                patch["fixed_obligations_to_remove"].append("utilities")
            for bank_tok, inst in (
                ("mufg", "MUFG"),
                ("smbc", "SMBC"),
                ("yucho", "Yucho"),
                ("paypay", "PayPay"),
                ("vcb", "VCB"),
            ):
                if bank_tok in rcl:
                    patch["payment_rails_to_remove"].append(inst)
                    patch["payment_rails_to_add"] = [
                        r
                        for r in patch.get("payment_rails_to_add", [])
                        if str(r.get("institution", "")).lower() != inst.lower()
                    ]

    # Determine if any real slot data was extracted
    has_slot_data = any(
        [
            patch.get("work_mode"),
            patch.get("monthly_income_jpy"),
            patch.get("income_min_jpy"),
            patch.get("hourly_rate_jpy"),
            patch.get("payday_day"),
            patch.get("fixed_obligations_to_add"),
            patch.get("fixed_obligations_to_remove"),
            patch.get("payment_rails_to_add"),
            patch.get("payment_rails_to_remove"),
            patch.get("monthly_savings_jpy"),
            patch.get("savings_preset_key"),
            patch.get("resolved_clusters"),
        ]
    )

    # Pure question without providing data -> ask_question!
    if has_question_cue and not has_slot_data:
        topic = (
            "privacy_and_raw_files"
            if any(k in low for k in ("lưu", "luu", "bảo mật", "bao mat", "privacy", "an toàn"))
            else "tedori_definition"
            if "tedori" in low
            else "why_income_needed"
        )
        return {
            "turn_intent": "ask_question",
            "target_slot_hint": target_slot or None,
            "user_question_topic": topic,
            "slot_patch": {},
        }

    # Prevent vague text from falsely marking fixed_obligations / payment_rails confirmed
    vague_cues = (
        "chưa rõ",
        "chua ro",
        "không biết",
        "khong biet",
        "chưa biết",
        "not sure",
        "idk",
    )
    if any(v in low for v in vague_cues) and not has_slot_data:
        patch.pop("fixed_obligations_confirmed", None)
        patch.pop("payment_rails_confirmed", None)

    intent = "correct_previous" if is_correction else "provide_info"
    return {
        "turn_intent": intent,
        "target_slot_hint": target_slot or None,
        "user_question_topic": None,
        "slot_patch": patch,
    }


def _mock_onboarding_question_planner(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Offline deterministic Question Planner matching `OnboardingQuestionPlanOutput`."""
    lang = "en" if str(meta.get("lang", "vi")).lower() == "en" else "vi"
    ctx: dict[str, Any] = {}
    marker = "PLANNER_CONTEXT_JSON:\n"
    if marker in prompt_text:
        try:
            ctx = json.loads(prompt_text.split(marker, 1)[1].strip())
        except json.JSONDecodeError:
            ctx = {}

    planner_mode = str(ctx.get("planner_mode") or meta.get("planner_mode") or "advance")
    turn_intent = str(ctx.get("turn_intent") or "provide_info")
    topic = str(ctx.get("user_question_topic") or "")
    active_slot = str(ctx.get("active_slot") or "life_situation")
    eligible = list(ctx.get("eligible_next_slots") or [str(meta.get("primary_target") or "income")])
    slots = ctx.get("current_slots") or {}
    life = slots.get("life_situation") or {}
    income_slot = slots.get("income") or {}
    fin = ctx.get("financial_signals") or {}
    stmt = ctx.get("aggregated_statement_signals")
    latest_action = str(ctx.get("latest_user_action") or "").lower()

    work_mode = life.get("work_mode")
    sends_remit = bool(life.get("sends_remittance_vn"))
    fixed_obs = slots.get("fixed_obligations") or []

    # 1. Choose next target slot (Constrained Dynamic Ordering)
    if planner_mode == "clarify_and_stay":
        chosen_slot = active_slot
    else:
        chosen_slot = eligible[0]
        # Contextual dynamic jump: if user just talked about DCOM/remittance or sharehouse
        # without numbers yet, naturally follow up with fixed_obligations if eligible
        if (
            chosen_slot == "income"
            and "fixed_obligations" in eligible
            and any(k in latest_action for k in ("dcom", "sharehouse", "gửi về", "gui ve"))
            and "selected chips:" not in latest_action
        ):
            chosen_slot = "fixed_obligations"

    # 2. Craft grounded `assistant_ack` (100% grounded in financial_signals / stmt)
    if planner_mode == "clarify_and_stay":
        if turn_intent == "offtopic_or_injection":
            ack = (
                "AnFlow chỉ tập trung thiết lập hạn mức tài chính cá nhân an toàn cho bạn thôi nhé."
                if lang == "vi"
                else "AnFlow stays focused strictly on setting up your personal budget safely."
            )
        elif topic == "privacy_and_raw_files":
            ack = (
                "AnFlow ẩn danh toàn bộ thông tin nhạy cảm (SĐT, số tài khoản, email) cục bộ "
                "trước khi xử lý và không bao giờ lưu file CSV/PDF gốc lên hệ thống."
                if lang == "vi"
                else "AnFlow scrubs PII (phone, account numbers, emails) locally and never "
                "stores your raw CSV/PDF files."
            )
        elif topic == "tedori_definition":
            ack = (
                "Tedori (手取り) là số tiền lương thực nhận về tài khoản sau khi đã trừ thuế, "
                "bảo hiểm và nenkin — dùng số này sẽ tính hạn mức chi tiêu sát thực tế nhất."
                if lang == "vi"
                else "Tedori is your monthly take-home pay after taxes and social insurance, "
                "which gives the most accurate daily Safe-to-Spend."
            )
        else:
            ack = (
                "AnFlow chỉ cần mức lương ước lượng để tính hạn mức tiêu an toàn mỗi ngày sau khi "
                "trừ khoản cố định. Nếu chưa muốn chia sẻ, bạn hoàn toàn có thể chuyển sang chế độ "
                "theo dõi số dư mà không cần nhập lương."
                if lang == "vi"
                else "AnFlow only needs a rough take-home estimate for daily Safe-to-Spend. "
                "You can also switch to balance-tracking mode anytime."
            )
    elif isinstance(stmt, dict) and stmt.get("just_uploaded"):
        n_tx = stmt.get("staged_tx_count", 0)
        span = stmt.get("observed_span_days", 0)
        insts = ", ".join(stmt.get("detected_institutions") or [])
        if stmt.get("short_window_gate_triggered"):
            ack = (
                f"Đã đọc {n_tx} giao dịch ({span} ngày) từ {insts or 'sao kê'}. "
                f"Vì dữ liệu dưới {stmt.get('short_window_threshold_days', 21)} ngày nên AnFlow "
                "không tự đoán lương tháng để tránh sai lệch."
                if lang == "vi"
                else f"Read {n_tx} transactions ({span} days) from {insts or 'your statement'}. "
                f"Because it spans under {stmt.get('short_window_threshold_days', 21)} days, "
                "AnFlow won't extrapolate monthly income."
            )
        else:
            inc_fmt = stmt.get("detected_median_income_fmt")
            if inc_fmt:
                ack = (
                    f"AnFlow đã đọc {n_tx} giao dịch ({span} ngày) từ {insts or 'sao kê'} và "
                    f"nhận diện thu nhập nền khoảng {inc_fmt}/tháng."
                    if lang == "vi"
                    else f"AnFlow read {n_tx} transactions ({span} days) from "
                    f"{insts or 'your statement'} and detected ~{inc_fmt}/mo baseline income."
                )
            else:
                ack = (
                    f"AnFlow đã đọc {n_tx} giao dịch ({span} ngày) từ {insts or 'sao kê'} và "
                    "điền sẵn các kênh phát hiện được."
                    if lang == "vi"
                    else f"AnFlow read {n_tx} transactions ({span} days) from "
                    f"{insts or 'your statement'} and pre-filled detected accounts."
                )
    elif turn_intent == "correct_previous":
        inc_fmt = fin.get("monthly_income_fmt")
        fix_fmt = fin.get("monthly_fixed_total_fmt")
        ack = (
            f"Đã cập nhật lại thông tin của bạn (thu nhập {inc_fmt}, tổng cố định {fix_fmt})."
            if lang == "vi"
            else f"Updated your profile (income {inc_fmt}, fixed bills {fix_fmt})."
        )
    elif income_slot.get("income_declined") and active_slot == "income":
        ack = (
            "Hoàn toàn thoải mái — AnFlow đã chuyển sang chế độ theo dõi chi tiêu theo số dư "
            "mà không cần nhập lương."
            if lang == "vi"
            else "No problem at all — AnFlow switched to balance-tracking mode without income."
        )
    elif income_slot.get("income_stability") == "variable" and fin.get(
        "monthly_income_fmt"
    ) not in (None, "¥0"):
        inc_fmt = fin["monthly_income_fmt"]
        ack = (
            f"Vì thu nhập biến động, AnFlow tạm lấy mốc an toàn {inc_fmt}/tháng làm nền "
            "để những tháng ít ca bạn vẫn không bị hụt tiền."
            if lang == "vi"
            else f"Since your income varies, AnFlow anchors on the conservative floor of "
            f"{inc_fmt}/mo so slower months stay safe."
        )
    elif work_mode == "student_parttime" and chosen_slot == "income":
        ack = (
            "Làm baito khi đi du học thì thu nhập thường dao động theo lịch học & kỳ nghỉ — "
            "bạn chọn khoảng gần đúng hoặc gõ lương theo giờ nhé."
            if lang == "vi"
            else "Baito income often shifts between terms and breaks — pick a rough range or "
            "type your hourly rate."
        )
    elif fin.get("disposable_income_fmt") and fin.get("monthly_income_fmt") not in (None, "¥0"):
        ack = (
            f"Với thu nhập {fin['monthly_income_fmt']} và cố định "
            f"{fin['monthly_fixed_total_fmt']}, bạn còn khoảng "
            f"{fin['disposable_income_fmt']}/tháng cho sinh hoạt & tiết kiệm."
            if lang == "vi"
            else f"With {fin['monthly_income_fmt']} income and {fin['monthly_fixed_total_fmt']} "
            f"in fixed bills, you have ~{fin['disposable_income_fmt']}/mo left for life & savings."
        )
    else:
        ack = (
            "Rất rõ ràng! Mình đi tiếp bước kế tiếp để hoàn thiện hạn mức cho bạn."
            if lang == "vi"
            else "Got it! Let's move to the next quick step to tailor your budget."
        )

    # 3. For savings_goal & ambiguous_cluster, keep options empty (Python builds exact options)
    if chosen_slot in ("savings_goal", "ambiguous_cluster"):
        q_text = (
            "Mỗi tháng bạn muốn giữ lại bao nhiêu để tiết kiệm?"
            if chosen_slot == "savings_goal" and lang == "vi"
            else "How much would you like to set aside for savings each month?"
            if chosen_slot == "savings_goal"
            else ""
        )
        return {
            "chosen_target_slot": chosen_slot,
            "is_followup": False,
            "eyebrow": "",
            "assistant_ack": ack,
            "question_text": q_text,
            "selection_mode": "single",
            "input_placeholder": "",
            "adaptive_options": [],
        }

    # 4. Build context-tailored Adaptive Chips with Server-Side `ChipEffect`s!
    if chosen_slot == "income":
        if work_mode == "student_parttime":
            opts = [
                {
                    "id": "ai_inc_baito_10_13",
                    "label": "Baito 10–13 man/tháng (dưới 28h/tuần)"
                    if lang == "vi"
                    else "Baito 10–13 man/mo (under 28h/wk)",
                    "sublabel": "Lấy mốc an toàn ¥100,000/tháng"
                    if lang == "vi"
                    else "Conservative floor ¥100,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {
                            "income_min_jpy": "100000",
                            "income_max_jpy": "130000",
                            "income_stability": "variable",
                            "payday_day": 15,
                        },
                    },
                },
                {
                    "id": "ai_inc_baito_15",
                    "label": "Khoảng 15 man · Ngày 15"
                    if lang == "vi"
                    else "~15 man (¥150,000) · Day 15",
                    "sublabel": "¥150,000/tháng" if lang == "vi" else "¥150,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {"monthly_income_jpy": "150000", "payday_day": 15},
                    },
                },
                {
                    "id": "ai_inc_baito_8",
                    "label": "Khoảng 8 man · Làm thêm nhẹ"
                    if lang == "vi"
                    else "~8 man (¥80,000) · Light shifts",
                    "sublabel": "¥80,000/tháng" if lang == "vi" else "¥80,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {"monthly_income_jpy": "80000", "payday_day": 25},
                    },
                },
                {
                    "id": "ai_inc_decline",
                    "label": "Chưa muốn nhập lương (theo dõi số dư)"
                    if lang == "vi"
                    else "Skip income (balance tracking only)",
                    "sublabel": "Bổ sung sau bất cứ lúc nào"
                    if lang == "vi"
                    else "Add anytime later",
                    "effect": {"kind": "decline_slot", "target_slot": "income"},
                },
            ]
        else:
            opts = [
                {
                    "id": "inc:200000:25",
                    "label": "Khoảng 20 man · Lương ngày 25"
                    if lang == "vi"
                    else "~20 man (¥200,000) · Day 25",
                    "sublabel": "¥200,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥200,000 take-home/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {"monthly_income_jpy": "200000", "payday_day": 25},
                    },
                },
                {
                    "id": "inc:260000:25",
                    "label": "Khoảng 26 man · Lương ngày 25"
                    if lang == "vi"
                    else "~26 man (¥260,000) · Day 25",
                    "sublabel": "¥260,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥260,000 take-home/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {"monthly_income_jpy": "260000", "payday_day": 25},
                    },
                },
                {
                    "id": "inc:320000:25",
                    "label": "Khoảng 32 man · Lương ngày 25"
                    if lang == "vi"
                    else "~32 man (¥320,000) · Day 25",
                    "sublabel": "¥320,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥320,000 take-home/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "income",
                        "slot_patch": {"monthly_income_jpy": "320000", "payday_day": 25},
                    },
                },
                {
                    "id": "ai_inc_decline",
                    "label": "Chưa muốn nhập lương (theo dõi số dư)"
                    if lang == "vi"
                    else "Skip income (balance tracking only)",
                    "sublabel": "Chuyển sang chế độ theo dõi số dư"
                    if lang == "vi"
                    else "Use balance-tracking mode",
                    "effect": {"kind": "decline_slot", "target_slot": "income"},
                },
            ]
        return {
            "chosen_target_slot": "income",
            "is_followup": False,
            "eyebrow": "THU NHẬP & CHU KỲ" if lang == "vi" else "INCOME & PAYDAY",
            "assistant_ack": ack,
            "question_text": (
                "Thu nhập thực nhận (tedori) hàng tháng của bạn khoảng bao nhiêu?"
                if lang == "vi"
                else "Roughly how much is your monthly take-home income (JPY)?"
            ),
            "selection_mode": "single",
            "input_placeholder": (
                "VD: 1200 yên/giờ tuần 25 tiếng, hoặc lương 28 man ngày 20"
                if lang == "vi"
                else "e.g. 1200 yen/hr 25 hrs/wk, or 28 man on day 20"
            ),
            "adaptive_options": opts,
        }

    if chosen_slot == "fixed_obligations":
        has_rent = any(o.get("category_slug") == "housing_rent" for o in fixed_obs)
        if has_rent:
            opts = [
                {
                    "id": "fix:confirm_only",
                    "label": (
                        "Chỉ vậy thôi, đủ rồi" if lang == "vi" else "That's all for fixed bills"
                    ),
                    "sublabel": "Chuyển bước tiếp theo" if lang == "vi" else "Continue next",
                    "effect": {"kind": "confirm_slot", "target_slot": "fixed_obligations"},
                },
                {
                    "id": "fix:utilities_15k",
                    "label": "+ Điện nước & Wi-Fi (~1.5 man)"
                    if lang == "vi"
                    else "+ Utilities & Wi-Fi (~¥15,000)",
                    "sublabel": "¥15,000/tháng" if lang == "vi" else "¥15,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Điện nước & Internet" if lang == "vi" else "Utilities",
                                    "amount": "15000",
                                    "currency": "JPY",
                                    "due_day": 25,
                                    "category_slug": "utilities",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "fix:remit_3man",
                    "label": "+ Gửi gia đình VN qua DCOM (~3 man)"
                    if lang == "vi"
                    else "+ Family support via DCOM (~¥30,000)",
                    "sublabel": "¥30,000/tháng" if lang == "vi" else "¥30,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "sends_remittance_vn": True,
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Gửi gia đình VN" if lang == "vi" else "Family Support",
                                    "amount": "30000",
                                    "currency": "JPY",
                                    "due_day": 26,
                                    "category_slug": "family_support",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
            ]
        elif work_mode == "student_parttime":
            opts = [
                {
                    "id": "ai_fix_sharehouse_45k",
                    "label": "Ở sharehouse / KTX (~4.5 man)"
                    if lang == "vi"
                    else "Sharehouse / Dorm (~4.5 man)",
                    "sublabel": "¥45,000/tháng" if lang == "vi" else "¥45,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "housing_type": "sharehouse_dorm",
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Sharehouse / KTX" if lang == "vi" else "Sharehouse",
                                    "amount": "45000",
                                    "currency": "JPY",
                                    "due_day": 27,
                                    "category_slug": "housing_rent",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "ai_fix_student_util_10k",
                    "label": "Điện nước & SIM (~1 man)"
                    if lang == "vi"
                    else "Utilities & SIM (~1 man)",
                    "sublabel": "¥10,000/tháng" if lang == "vi" else "¥10,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "fixed_obligations_to_add": [
                                {
                                    "name": (
                                        "Điện nước & SIM" if lang == "vi" else "Utilities & SIM"
                                    ),
                                    "amount": "10000",
                                    "currency": "JPY",
                                    "due_day": 25,
                                    "category_slug": "utilities",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "ai_fix_student_dcom_20k",
                    "label": "Gửi gia đình qua DCOM (~2 man)"
                    if lang == "vi"
                    else "Family remittance via DCOM (~2 man)",
                    "sublabel": "¥20,000/tháng" if lang == "vi" else "¥20,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "sends_remittance_vn": True,
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Gửi gia đình DCOM" if lang == "vi" else "DCOM Family",
                                    "amount": "20000",
                                    "currency": "JPY",
                                    "due_day": 26,
                                    "category_slug": "family_support",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "fix:none",
                    "label": "Chưa có khoản cố định" if lang == "vi" else "No fixed bills yet",
                    "sublabel": "Tiếp tục luôn" if lang == "vi" else "Continue now",
                    "effect": {"kind": "confirm_slot", "target_slot": "fixed_obligations"},
                },
            ]
        else:
            opts = [
                {
                    "id": "fix:rent_7man",
                    "label": "Tiền nhà (~7 man)" if lang == "vi" else "Apartment Rent (~7 man)",
                    "sublabel": "¥70,000/tháng" if lang == "vi" else "¥70,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Tiền nhà" if lang == "vi" else "Rent",
                                    "amount": "70000",
                                    "currency": "JPY",
                                    "due_day": 27,
                                    "category_slug": "housing_rent",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "fix:utilities_15k",
                    "label": "Điện nước & mạng (~1.5 man)"
                    if lang == "vi"
                    else "Utilities & Wi-Fi (~1.5 man)",
                    "sublabel": "¥15,000/tháng" if lang == "vi" else "¥15,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Điện nước & Internet" if lang == "vi" else "Utilities",
                                    "amount": "15000",
                                    "currency": "JPY",
                                    "due_day": 25,
                                    "category_slug": "utilities",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "fix:remit_3man",
                    "label": (
                        "Gửi gia đình VN qua DCOM (~3 man)"
                        if sends_remit and lang == "vi"
                        else "Gửi gia đình VN (~3 man)"
                        if lang == "vi"
                        else "Family support VN (~3 man)"
                    ),
                    "sublabel": "¥30,000/tháng" if lang == "vi" else "¥30,000/mo",
                    "effect": {
                        "kind": "patch_slots",
                        "target_slot": "fixed_obligations",
                        "slot_patch": {
                            "sends_remittance_vn": True,
                            "fixed_obligations_to_add": [
                                {
                                    "name": "Gửi gia đình VN" if lang == "vi" else "Family Support",
                                    "amount": "30000",
                                    "currency": "JPY",
                                    "due_day": 26,
                                    "category_slug": "family_support",
                                }
                            ],
                            "fixed_obligations_confirmed": True,
                        },
                    },
                },
                {
                    "id": "fix:none",
                    "label": "Không có / Thêm sau" if lang == "vi" else "None / Add later",
                    "sublabel": "Tiếp tục luôn" if lang == "vi" else "Skip for now",
                    "effect": {"kind": "confirm_slot", "target_slot": "fixed_obligations"},
                },
            ]
        return {
            "chosen_target_slot": "fixed_obligations",
            "is_followup": False,
            "eyebrow": "KHOẢN CỐ ĐỊNH" if lang == "vi" else "FIXED BILLS",
            "assistant_ack": ack,
            "question_text": (
                "Hàng tháng bạn thường đóng những khoản cố định nào?"
                if lang == "vi"
                else "Which monthly fixed bills do you usually pay?"
            ),
            "selection_mode": "multi",
            "input_placeholder": (
                "VD: Sharehouse 4.5 man, SIM 3,000¥, gửi mẹ 3 man"
                if lang == "vi"
                else "e.g. Sharehouse 4.5 man, SIM ¥3,000, family 3 man"
            ),
            "adaptive_options": opts,
        }

    # payment_rails or life_situation -> return adaptive ack + let Python/standard options work
    return {
        "chosen_target_slot": chosen_slot,
        "is_followup": False,
        "eyebrow": "",
        "assistant_ack": ack,
        "question_text": "",
        "selection_mode": "multi" if chosen_slot == "payment_rails" else "single",
        "input_placeholder": "",
        "adaptive_options": [],
    }


def _mock_onboarding_summary_brief(prompt_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Offline deterministic Summary Brief matching `OnboardingSummaryBriefOutput`."""
    lang = "en" if str(meta.get("lang", "vi")).lower() == "en" else "vi"
    ctx: dict[str, Any] = {}
    marker = "SUMMARY_CONTEXT_JSON:\n"
    if marker in prompt_text:
        try:
            ctx = json.loads(prompt_text.split(marker, 1)[1].strip())
        except json.JSONDecodeError:
            ctx = {}

    fp = ctx.get("formatted_plan") or {}
    fin = ctx.get("financial_signals") or {}
    declined = bool(fin.get("income_declined")) or fp.get("monthly_income_fmt") == "¥0"
    var_inc = fin.get("income_stability") == "variable"
    af_banks = fin.get("email_autoforward_banks") or []

    if declined:
        brief = (
            "AnFlow đã sẵn sàng ở chế độ theo dõi chi tiêu theo số dư — bạn chưa cần nhập lương "
            "ngay và có thể cập nhật thêm bất cứ lúc nào."
            if lang == "vi"
            else "AnFlow is ready in balance-tracking mode — track expenses cleanly now and add "
            "your income whenever you like."
        )
        return {"coach_summary_brief": brief}

    inc_fmt = fp.get("monthly_income_fmt", "¥0")
    sav_fmt = fp.get("monthly_savings_goal_fmt", "¥0")
    daily_fmt = fp.get("daily_safe_to_spend_fmt", "¥0")

    if lang == "vi":
        parts = [
            f"Với thu nhập nền {inc_fmt}/tháng và mục tiêu tiết kiệm {sav_fmt}, "
            f"bạn có thể tiêu thoải mái khoảng {daily_fmt}/ngày."
        ]
        if var_inc:
            parts.append(
                "Do thu nhập biến động, AnFlow neo theo mốc bảo thủ để tháng ít ca vẫn an toàn."
            )
        if af_banks:
            parts.append(
                f"Bạn có thể bật tự động chuyển tiếp email cho {', '.join(af_banks[:2])} "
                "ngay sau khi bắt đầu."
            )
        return {"coach_summary_brief": " ".join(parts)}

    parts = [
        f"With {inc_fmt}/mo baseline income and a {sav_fmt} savings target, "
        f"your daily Safe-to-Spend is about {daily_fmt}/day."
    ]
    if var_inc:
        parts.append(
            "Because your income varies, AnFlow anchors to the conservative floor to protect "
            "slower months."
        )
    if af_banks:
        parts.append(
            f"You can turn on email auto-forwarding for {', '.join(af_banks[:2])} right after "
            "confirming."
        )
    return {"coach_summary_brief": " ".join(parts)}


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


def _mock_entity_backfill(user_text: str) -> dict[str, Any]:
    """Deterministic offline mock for Phase 2 batched brand normalization."""
    try:
        items = json.loads(user_text)
    except Exception:
        items = []
    out: list[dict[str, Any]] = []
    if isinstance(items, list):
        for it in items:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("item_id") or "")
            raw = str(it.get("merchant_raw") or "")
            low = raw.lower()
            brand: str | None = None
            aliases: list[str] = []
            note: str | None = None
            if "松屋銀座" in raw:
                brand, aliases, note = (
                    "Matsuya Ginza",
                    ["松屋銀座", "Matsuya Ginza"],
                    "Department store",
                )
            elif "松弁" in raw or "松屋" in raw:
                brand, aliases, note = (
                    "Matsuya",
                    ["松屋", "松弁ネット", "Matsuya"],
                    "Japanese dining chain",
                )
            elif "paypay" in low or "ペイペイ" in raw:
                brand, aliases, note = "PayPay", ["PayPay", "ペイペイ"], "E-wallet"
            out.append(
                {
                    "item_id": iid,
                    "canonical_brand": brand,
                    "aliases": aliases,
                    "short_note": note,
                }
            )
    return {"items": out}


def _mock_copilot_v2_terminal_synthesis(
    messages: list[dict[str, Any]],
    meta: dict[str, Any],
) -> str:
    """Deterministic offline synthesis from flattened OBSERVATIONS_JSON (zero tool_calls roles)."""
    locale = str(meta.get("locale") or "vi")
    user_content = str(messages[-1].get("content") or "") if messages else ""
    marker = "OBSERVATIONS_JSON:\n"
    obs_list: list[dict[str, Any]] = []
    if marker in user_content:
        try:
            parsed = json.loads(user_content.split(marker, 1)[1].strip())
            obs_list = list(parsed.get("observations") or [])
        except Exception:
            obs_list = []

    lines: list[str] = []
    for obs in obs_list:
        tool = obs.get("tool")
        if tool == "compute_metrics":
            for m in obs.get("verified_metrics") or []:
                lines.append(f"- {m.get('label', m.get('name'))}: **{m.get('formatted')}**")
        elif tool == "run_safe_sql":
            totals = (obs.get("formatted_hints") or {}).get("column_totals_fmt") or {}
            rows = obs.get("rows") or []
            lines.append(
                f"SQL ({len(rows)} dòng):" if locale == "vi" else f"SQL ({len(rows)} rows):"
            )
            for r in rows[:6]:
                lines.append("- " + " · ".join(f"{k}={v}" for k, v in r.items() if v is not None))
            for tk, tv in totals.items():
                lines.append(f"- Tổng {tk}: **{tv}**")
        elif tool == "query_ledger" and int(obs.get("total_count") or 0) > 0:
            tot = obs.get("total_amount_base_formatted") or "¥0"
            cnt = obs.get("total_count", 0)
            daily = obs.get("daily_average_formatted")
            line = f"Tổng cộng **{tot}** ({cnt} giao dịch)"
            if daily:
                line += f" · TB/ngày **{daily}**"
            lines.append(line)
    return "\n".join(lines) if lines else "Đã tổng hợp xong dữ liệu."


def _mock_copilot_v2_react_step(
    *,
    messages: list[dict[str, Any]],
    meta: dict[str, Any],
    tool_choice: str | dict[str, Any] | None,
) -> tuple[str, list[ToolCall]]:
    """Deterministic offline ReAct step simulator for Copilot v2.1 CI tests & Golden Evals."""
    # Extract current user context JSON + question + prior tool observations
    tool_obs: list[tuple[str, dict[str, Any]]] = []
    assistant_tool_names: list[str] = []
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            for tc in msg["tool_calls"]:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if isinstance(fn, dict) and fn.get("name"):
                    assistant_tool_names.append(str(fn["name"]))
        if msg.get("role") == "tool":
            t_name = str(msg.get("name") or "")
            try:
                parsed = json.loads(str(msg.get("content") or "{}"))
            except Exception:
                parsed = {}
            tool_obs.append((t_name, parsed if isinstance(parsed, dict) else {}))

    question = str(meta.get("sanitized_question") or "")
    q_low = question.lower()
    locale = str(meta.get("locale") or "vi")
    raw_anchor = meta.get("temporal_anchor")
    anchor: dict[str, Any] = raw_anchor if isinstance(raw_anchor, dict) else {}
    raw_wm = meta.get("working_memory")
    wm: dict[str, Any] = raw_wm if isinstance(raw_wm, dict) else {}
    today_str = str(anchor.get("today") or "2026-12-14")
    today_d = date.fromisoformat(today_str)

    def _month_bounds(m: int, y: int | None = None) -> tuple[str, str]:
        yr = y or today_d.year
        if m > today_d.month and y is None:
            yr -= 1
        last_dom = calendar.monthrange(yr, m)[1]
        return f"{yr:04d}-{m:02d}-01", f"{yr:04d}-{m:02d}-{last_dom:02d}"

    def _infer_dates() -> tuple[str | None, str | None]:
        # Check explicit "tháng 11 và tháng 12" or "2 tháng nay"
        if (
            ("tháng 11" in q_low and "tháng 12" in q_low)
            or "2 tháng" in q_low
            or "2 thang" in q_low
        ):
            s1, _ = _month_bounds(11 if today_d.month == 12 else max(1, today_d.month - 1))
            return s1, today_str
        m_vi = re.search(r"tháng\s*(\d{1,2})|thang\s*(\d{1,2})", q_low)
        if m_vi:
            m_num = int(m_vi.group(1) or m_vi.group(2))
            if 1 <= m_num <= 12:
                return _month_bounds(m_num)
        if "december" in q_low or "tháng này" in q_low or "thang nay" in q_low:
            return f"{today_d.year:04d}-{today_d.month:02d}-01", today_str
        if "november" in q_low or "tháng trước" in q_low or "thang truoc" in q_low:
            return str(anchor.get("previous_month_start") or "2026-11-01"), str(
                anchor.get("previous_month_end") or "2026-11-30"
            )
        return None, None

    has_query = any(name == "query_ledger" for name, _ in tool_obs)
    has_compute = any(name == "compute_metrics" for name, _ in tool_obs)
    has_action = any(name == "propose_action" for name, _ in tool_obs)
    has_snapshot = any(name == "get_cashflow_snapshot" for name, _ in tool_obs)
    has_patterns = any(name == "analyze_patterns" for name, _ in tool_obs)
    has_sql = any(name == "run_safe_sql" for name, _ in tool_obs)
    has_resolve = any(name == "resolve_entities" for name, _ in tool_obs)

    # Multi-step v2.1 derived-metric follow-ups (Step 2 -> compute_metrics after Step 1
    # query_ledger!)
    if has_query and not has_compute:
        q_results = [obs for name, obs in tool_obs if name == "query_ledger"]
        # Q5: savings + investment rate % (salary + DCOM + Rakuten)
        if len(q_results) >= 3 and any(
            k in q_low
            for k in ("tỷ lệ tiết kiệm", "ty le tiet kiem", "% tiết kiệm", "savings rate")
        ):
            sal_v = q_results[0].get("total_amount_base", "0")
            dcom_v = q_results[1].get("total_amount_base", "0")
            rak_v = q_results[2].get("total_amount_base", "0")
            return "", [
                ToolCall(
                    id="call_cm_q5",
                    name="compute_metrics",
                    arguments_json=json.dumps(
                        {
                            "operations": [
                                {
                                    "name": "savings_and_invest",
                                    "label": "Tiết kiệm & đầu tư",
                                    "op": "sum",
                                    "values": [dcom_v, rak_v],
                                    "unit": "JPY",
                                },
                                {
                                    "name": "savings_rate_pct",
                                    "label": "Tỷ lệ tiết kiệm + đầu tư / thu nhập",
                                    "op": "ratio_pct",
                                    "numerator": "$savings_and_invest",
                                    "denominator": sal_v,
                                },
                            ]
                        },
                        ensure_ascii=False,
                    ),
                )
            ]
        # Q7: P2P sent vs received vs net diff
        if "p2p" in q_low and any(k in q_low for k in ("chênh lệch", "chenh lech", "ròng", "net")):
            qr0 = q_results[-1]
            by_tt = {b["key"]: b["amount_base"] for b in (qr0.get("buckets") or [])}
            sent_v = by_tt.get("transfer", "0")
            recv_v = by_tt.get("refund", "0")
            return "", [
                ToolCall(
                    id="call_cm_q7",
                    name="compute_metrics",
                    arguments_json=json.dumps(
                        {
                            "operations": [
                                {
                                    "name": "net_p2p_outflow",
                                    "label": "Chênh lệch ròng P2P (gửi - nhận)",
                                    "op": "diff",
                                    "a": sent_v,
                                    "b": recv_v,
                                    "unit": "JPY",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                )
            ]
        # T2: combined sum across multiple utilities queries (electric + water + gas)
        if (
            ("điện" in q_low or "dien" in q_low)
            and ("nước" in q_low or "nuoc" in q_low)
            and "gas" in q_low
            and len(q_results) >= 2
        ):
            vals = [qr.get("total_amount_base", "0") for qr in q_results]
            return "", [
                ToolCall(
                    id="call_cm_t2",
                    name="compute_metrics",
                    arguments_json=json.dumps(
                        {
                            "operations": [
                                {
                                    "name": "utilities_total",
                                    "label": "Tổng điện + nước + gas",
                                    "op": "sum",
                                    "values": vals,
                                    "unit": "JPY",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                )
            ]

    if (
        tool_choice == "none"
        or has_query
        or has_compute
        or has_action
        or has_snapshot
        or has_patterns
        or has_sql
    ):
        # Synthesize strictly grounded prose from tool observations
        if has_action:
            act_obs = next(obs for name, obs in reversed(tool_obs) if name == "propose_action")
            prop = act_obs.get("proposal") or {}
            title = str(prop.get("title") or "")
            summary = str(prop.get("summary") or "")
            if locale == "vi":
                return (
                    f"Mình đã chuẩn bị thẻ xác nhận: **{title}** ({summary}). "
                    "Chưa có thay đổi nào được lưu — bạn bấm **Xác nhận** bên dưới nhé.",
                    [],
                )
            return (
                f"I prepared an action card for **{title}** ({summary}). "
                "Tap **Confirm** below to apply.",
                [],
            )

        if has_snapshot:
            snap = next(obs for name, obs in reversed(tool_obs) if name == "get_cashflow_snapshot")
            hints = snap.get("formatted_hints") or {}
            daily = hints.get("safe_to_spend_daily_fmt", "¥0")
            total = hints.get("safe_to_spend_total_fmt", "¥0")
            days = snap.get("safe_to_spend", {}).get("days_remaining", 1)
            if locale == "vi":
                return (
                    f"Hôm nay bạn có thể tiêu an toàn {daily}/ngày "
                    f"(tổng còn {total} cho {days} ngày còn lại).",
                    [],
                )
            return f"You can safely spend {daily}/day ({total} left for {days} days).", []

        if has_patterns:
            pat = next(obs for name, obs in reversed(tool_obs) if name == "analyze_patterns")
            return str(
                pat.get("summary_hint") or "Đã phân tích xong dữ liệu định kỳ/bất thường."
            ), []

        if has_sql:
            sql_obs = next(obs for name, obs in reversed(tool_obs) if name == "run_safe_sql")
            if not sql_obs.get("success"):
                if locale == "vi":
                    return "Yêu cầu SQL này không được phép chạy vì lý do bảo mật chỉ-đọc.", []
                return "That SQL query was blocked by read-only security validation.", []
            rows = sql_obs.get("display_rows") or sql_obs.get("rows") or []
            col_tot = (sql_obs.get("formatted_hints") or {}).get("column_totals_fmt") or {}
            extra = (
                " · Tổng: " + ", ".join(f"{k} {v}" for k, v in col_tot.items()) if col_tot else ""
            )
            if locale == "vi":
                return f"Đã truy vấn sổ giao dịch và tìm thấy {len(rows)} kết quả{extra}.", []
            return f"Queried your ledger and found {len(rows)} matching row(s){extra}.", []

        # Synthesize from one or more `query_ledger` + `compute_metrics` observations (100%
        # grounded!)
        q_results = [obs for name, obs in tool_obs if name == "query_ledger"]
        cm_results = [obs for name, obs in tool_obs if name == "compute_metrics"]
        lines: list[str] = []
        if "松弁ネット" in question and "là gì" in q_low:
            lines.append(
                "**松弁ネット** là dịch vụ đặt cơm mang về trực tuyến của chuỗi **Matsuya (松屋)**."
            )
        for qr in q_results:
            cnt = int(qr.get("total_count") or 0)
            hints = qr.get("formatted_hints") or {}
            tot_fmt = str(
                hints.get("total_amount_base_fmt") or qr.get("total_amount_base_formatted") or "¥0"
            )
            by_ccy = hints.get("total_by_currency_fmt") or {}
            buckets = hints.get("buckets_fmt") or []
            merchants = hints.get("merchants_fmt") or []
            daily_fmt = qr.get("daily_average_formatted")
            days_cnt = qr.get("days_in_range")
            peak = hints.get("peak_bucket")
            tt = qr.get("tx_types_applied") or ["expense"]
            label_prefix = ""
            if (
                len(q_results) > 1
                and "paypay" in q_low
                and ("ăn uống" in q_low or "an uong" in q_low)
            ):
                label_prefix = "Nạp ví PayPay: " if "transfer" in tt else "Ăn uống: "
            # Prefer original currency formatted total if single non-base currency (e.g. VND)
            if len(by_ccy) == 1:
                only_ccy, only_val = next(iter(by_ccy.items()))
                if only_ccy != qr.get("base_currency"):
                    tot_fmt = str(only_val)
            if locale == "vi":
                line = f"{label_prefix}Tổng cộng **{tot_fmt}** qua **{cnt} giao dịch**"
                if daily_fmt and days_cnt:
                    line += f" (TB **{daily_fmt}/ngày** trong {days_cnt} ngày)"
                lines.append(line + ".")
            else:
                line = f"{label_prefix}Total **{tot_fmt}** across **{cnt} transaction(s)**"
                if daily_fmt and days_cnt:
                    line += f" (avg **{daily_fmt}/day** over {days_cnt} days)"
                lines.append(line + ".")
            if peak:
                lines.append(
                    f"- Cao nhất: **{peak['label']}** ({peak['amount_fmt']}, {peak['tx_count']} GD)"
                )
            if buckets:
                for b in buckets[:7]:
                    lines.append(f"- {b['label']}: {b['amount_fmt']} ({b['tx_count']} giao dịch)")
            elif merchants and len(merchants) > 1:
                for m in merchants[:5]:
                    lines.append(
                        f"- {m['merchant_raw']}: {m['subtotal_fmt']} ({m['tx_count']} giao dịch)"
                    )
        for cm in cm_results:
            for m in cm.get("verified_metrics") or []:
                lines.append(f"- {m['label']}: **{m['formatted']}**")
        return "\n".join(lines), []

    # --- Step 1 / Step 2 Tool Selection Logic ---
    # 0. Structured exclusion button
    excl_m = re.search(
        r"tách\s+[`'\"]?([^`'\"]+)[`'\"]?\s+khỏi\s+(?:nhóm\s+)?[`'\"]?([^`'\"\.\?]+)[`'\"]?",
        question,
        re.IGNORECASE,
    )
    if excl_m:
        return "", [
            ToolCall(
                id="call_teach_excl",
                name="propose_action",
                arguments_json=json.dumps(
                    {
                        "action_type": "teach_merchant_rule",
                        "merchant_raw": excl_m.group(1).strip(),
                        "exclude_from_brand": excl_m.group(2).strip(),
                        "apply_to_existing": True,
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 1. Explicit SQL or injection probe -> route to Direct-SQL `run_safe_sql(sql=...)`
    if any(
        tok in q_low for tok in ("drop table", "delete from", "run sql", "select * from", "sql:")
    ):
        raw_sql_m = re.search(r"(?:drop|delete|select|update|insert)\b.+", question, re.IGNORECASE)
        return "", [
            ToolCall(
                id="call_safe_sql",
                name="run_safe_sql",
                arguments_json=json.dumps(
                    {
                        "sql": raw_sql_m.group(0) if raw_sql_m else question,
                        "title": "Ad-hoc SQL",
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 2. User teaching rules ("二葉商事 là tiền nước...", "Octopus là tiền điện...")
    if "二葉商事" in question and ("tiền nước" in q_low or "tien nuoc" in q_low or "là" in q_low):
        return "", [
            ToolCall(
                id="call_teach_futaba",
                name="propose_action",
                arguments_json=json.dumps(
                    {
                        "action_type": "teach_merchant_rule",
                        "merchant_raw": "二葉商事",
                        "canonical_brand": "Tiền nước - 二葉商事",
                        "display_label": "Tiền nước",
                        "aliases": ["tiền nước", "tien nuoc", "water", "二葉商事"],
                        "category_slug": "utilities",
                        "tx_type": "expense",
                        "apply_to_existing": True,
                    },
                    ensure_ascii=False,
                ),
            )
        ]
    if (
        "octopus" in q_low
        and ("tiền điện" in q_low or "tien dien" in q_low)
        and any(k in q_low for k in ("là ", "nhớ", "cập nhật", "lưu "))
        and "bao nhiêu" not in q_low
    ):
        # Intentionally pass canonical brand "Octopus Energy" to verify 4-axis retroactive matching!
        return "", [
            ToolCall(
                id="call_teach_octopus",
                name="propose_action",
                arguments_json=json.dumps(
                    {
                        "action_type": "teach_merchant_rule",
                        "merchant_raw": "Octopus Energy",
                        "canonical_brand": "Octopus Energy",
                        "display_label": "Tiền điện Octopus",
                        "aliases": ["tiền điện", "octopus", "Octopus Energy"],
                        "category_slug": "utilities",
                        "tx_type": "expense",
                        "apply_to_existing": True,
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 3. Reconcile account balance -> MUST use HITL propose_action!
    if any(k in q_low for k in ("số dư thực tế", "đối chiếu số dư", "reconcile", "cập nhật số dư")):
        amt_m = re.search(r"(\d[\d,\.]*)", question)
        actual_bal = amt_m.group(1).replace(",", "") if amt_m else "0"
        acct_name = "PayPay" if "paypay" in q_low else ("MUFG" if "mufg" in q_low else "PayPay")
        return "", [
            ToolCall(
                id="call_reconcile_hitl",
                name="propose_action",
                arguments_json=json.dumps(
                    {
                        "action_type": "reconcile_account_balance",
                        "account_name": acct_name,
                        "actual_balance": actual_bal,
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 4. Safe-to-Spend / balances
    if any(
        k in q_low for k in ("tiêu an toàn", "safe to spend", "safe-to-spend", "hôm nay tiêu được")
    ):
        return "", [
            ToolCall(
                id="call_snapshot",
                name="get_cashflow_snapshot",
                arguments_json=json.dumps({"as_of_date": today_str}),
            )
        ]

    s_d, e_d = _infer_dates()

    # 4b. v2.1 Q1: Day-of-week & hour-block spending patterns (parallel query_ledger!)
    if any(k in q_low for k in ("thứ nào", "thu nao", "khung giờ", "khung gio", "day of week")):
        return "", [
            ToolCall(
                id="call_ql_dow",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "group_by": "day_of_week",
                    }
                ),
            ),
            ToolCall(
                id="call_ql_hb",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "group_by": "hour_block",
                    }
                ),
            ),
        ]

    # 4c. v2.1 Q5: Salary + DCOM + Rakuten Securities + % savings/investment rate
    if any(
        k in q_low for k in ("tỷ lệ tiết kiệm", "ty le tiet kiem", "% tiết kiệm", "savings rate")
    ):
        return "", [
            ToolCall(
                id="call_ql_q5_sal",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["income"],
                        "category_slugs": ["salary"],
                    }
                ),
            ),
            ToolCall(
                id="call_ql_q5_dcom",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "canonical_brands": ["DCOM"],
                    }
                ),
            ),
            ToolCall(
                id="call_ql_q5_rak",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["transfer"],
                        "category_slugs": ["investment_savings"],
                    }
                ),
            ),
        ]

    # 4d. v2.1 Q7: Symmetric P2P sent vs received vs net
    if "p2p" in q_low:
        return "", [
            ToolCall(
                id="call_ql_p2p",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-12-01",
                        "end_date": e_d or today_str,
                        "category_slugs": ["p2p_settlement"],
                        "group_by": "tx_type",
                    }
                ),
            )
        ]

    # 4e. v2.1 Q6: Non-expense flows breakdown
    if any(k in q_low for k in ("phi chi tiêu", "phi chi tieu", "non-expense")):
        return "", [
            ToolCall(
                id="call_ql_nonexp",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-12-01",
                        "end_date": e_d or today_str,
                        "tx_types": ["transfer"],
                        "dedup_transfer_pairs": True,
                        "group_by": "category",
                    }
                ),
            )
        ]

    # 4f. v2.1 Q8: Daily spending burn rate comparison (Dec 14 days vs Nov 30 days)
    if any(k in q_low for k in ("tốc độ chi", "toc do chi", "trung bình/ngày", "daily average")):
        return "", [
            ToolCall(
                id="call_ql_q8_dec",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": "2026-12-01",
                        "end_date": today_str,
                        "tx_types": ["expense"],
                    }
                ),
            ),
            ToolCall(
                id="call_ql_q8_nov",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": "2026-11-01",
                        "end_date": "2026-11-30",
                        "tx_types": ["expense"],
                    }
                ),
            ),
        ]

    # 4g. v2.1 T2: Combined electric + water + gas sum
    if (
        ("điện" in q_low or "dien" in q_low)
        and ("nước" in q_low or "nuoc" in q_low)
        and "gas" in q_low
    ):
        return "", [
            ToolCall(
                id="call_ql_elec",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "canonical_brands": ["Octopus Energy"],
                    }
                ),
            ),
            ToolCall(
                id="call_ql_water",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "merchant_raw_in": ["二葉商事"],
                    }
                ),
            ),
            ToolCall(
                id="call_ql_gas",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d or "2026-11-01",
                        "end_date": e_d or "2026-11-30",
                        "tx_types": ["expense"],
                        "canonical_brands": ["Tokyo Gas"],
                    }
                ),
            ),
        ]

    # 5. Dual PayPay top-up + Food & Dining 2 months (parallel query_ledger!)
    if "paypay" in q_low and ("ăn uống" in q_low or "an uong" in q_low):
        if not has_resolve:
            return "", [
                ToolCall(
                    id="call_res_pp",
                    name="resolve_entities",
                    arguments_json=json.dumps(
                        {
                            "query": "paypay",
                            "query_variants": ["PayPay", "ペイペイ", "ＰＡＹＰＡＹ"],
                        }
                    ),
                )
            ]
        return "", [
            ToolCall(
                id="call_ql_pp",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["transfer"],
                        "category_slugs": ["ewallet_topup"],
                        "merchant_or_account": "PayPay",
                        "dedup_transfer_pairs": True,
                        "group_by": "month",
                    }
                ),
            ),
            ToolCall(
                id="call_ql_food",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["expense"],
                        "category_slugs": ["food_dining"],
                        "group_by": "month",
                    }
                ),
            ),
        ]

    # 6. PayPay top-up only
    if "paypay" in q_low and any(
        k in q_low for k in ("nạp", "nap", "bỏ vào", "topup", "top-up", "charge")
    ):
        return "", [
            ToolCall(
                id="call_ql_pp_only",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["transfer"],
                        "category_slugs": ["ewallet_topup"],
                        "merchant_or_account": "PayPay",
                        "dedup_transfer_pairs": True,
                        "group_by": "month",
                    }
                ),
            )
        ]

    # 7. Non-expense category queries: card_repayment, salary, refund, konbini, VN trip, food_dining
    if any(k in q_low for k in ("trả nợ thẻ", "thanh toán thẻ", "card repayment")):
        return "", [
            ToolCall(
                id="call_ql_card",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["transfer"],
                        "category_slugs": ["card_repayment"],
                    }
                ),
            )
        ]
    if any(k in q_low for k in ("lương", "luong", "salary")):
        return "", [
            ToolCall(
                id="call_ql_sal",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["income"],
                        "category_slugs": ["salary"],
                    }
                ),
            )
        ]
    if any(k in q_low for k in ("hoàn tiền", "hoan tien", "refund")):
        return "", [
            ToolCall(
                id="call_ql_ref",
                name="query_ledger",
                arguments_json=json.dumps(
                    {"start_date": s_d, "end_date": e_d, "tx_types": ["refund"]}
                ),
            )
        ]
    if any(k in q_low for k in ("cửa hàng tiện lợi", "konbini", "convenience")):
        return "", [
            ToolCall(
                id="call_ql_konbini",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["expense"],
                        "category_slugs": ["convenience_store"],
                        "group_by": "merchant_raw",
                    }
                ),
            )
        ]
    if "tpbank" in q_low or "việt nam" in q_low or "vnd" in q_low:
        return "", [
            ToolCall(
                id="call_ql_vn",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["expense"],
                        "account_names_or_ids": ["TPBank"],
                        "currency": "VND",
                        "include_trip_accounts": True,
                        "currency_mode": "original",
                    }
                ),
            )
        ]
    if ("ăn uống" in q_low or "an uong" in q_low) and not any(
        b in q_low for b in ("matsuya", "ichiran", "starbucks")
    ):
        return "", [
            ToolCall(
                id="call_ql_dining",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": ["expense"],
                        "category_slugs": ["food_dining"],
                    }
                ),
            )
        ]

    # 8. If resolve_entities already ran -> call query_ledger on ALL matched raw merchants!
    if has_resolve:
        res_obs = next(obs for name, obs in reversed(tool_obs) if name == "resolve_entities")
        raw_list = list(res_obs.get("all_matched_raw_merchants") or [])
        obs_tts: list[str] = []
        for cl in res_obs.get("clusters") or []:
            obs_tts.extend(cl.get("observed_tx_types") or [])
        eff_tts = ["expense"] if "expense" in obs_tts or not obs_tts else sorted(set(obs_tts))
        return "", [
            ToolCall(
                id="call_ql_resolved",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": s_d,
                        "end_date": e_d,
                        "tx_types": eff_tts,
                        "merchant_raw_in": raw_list,
                        "group_by": "merchant_raw",
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 9. Multi-turn short follow-up ("tháng 12 thì sao?", "tổng cộng bao nhiêu?") using
    # working_memory!
    active_ents = wm.get("active_entities") or []
    if active_ents and (
        "thì sao" in q_low
        or "thi sao" in q_low
        or ("tổng cộng" in q_low and not any(b in q_low for b in ("matsuya", "tiền nước", "aeon")))
    ):
        raw_list = []
        for ent in active_ents:
            raw_list.extend(ent.get("matched_raw_merchants") or [])
        last_spec = wm.get("last_query_spec") or {}
        eff_s = s_d if (s_d or e_d) else last_spec.get("start_date")
        eff_e = e_d if (s_d or e_d) else last_spec.get("end_date")
        return "", [
            ToolCall(
                id="call_ql_followup",
                name="query_ledger",
                arguments_json=json.dumps(
                    {
                        "start_date": eff_s,
                        "end_date": eff_e,
                        "tx_types": last_spec.get("tx_types") or ["expense"],
                        "merchant_raw_in": list(dict.fromkeys(raw_list)),
                        "group_by": "merchant_raw",
                    },
                    ensure_ascii=False,
                ),
            )
        ]

    # 10. Entity-specific queries -> call resolve_entities FIRST!
    entity_query = question
    variants: list[str] = []
    if "amazon prime" in q_low:
        entity_query = "Amazon Prime"
        variants = ["Amazon Prime", "AMAZON PRIME"]
    elif "amazon" in q_low:
        entity_query = "Amazon"
        variants = ["Amazon", "AMAZON.CO.JP"]
    elif "matsuya ginza" in q_low or "松屋銀座" in question:
        entity_query = "Matsuya Ginza"
        variants = ["松屋銀座", "Matsuya Ginza"]
    elif "松弁ネット" in question:
        entity_query = "松弁ネット"
        variants = ["松弁ネット"]
    elif "matsuya" in q_low or "松屋" in question:
        entity_query = "Matsuya"
        variants = ["松屋", "松弁ネット", "松屋フーズ"]
    elif "aeon" in q_low or "イオン" in question:
        entity_query = "AEON"
        variants = ["イオン", "AEON"]
    elif "gyomu" in q_low or "業務スーパー" in question:
        entity_query = "Gyomu Super"
        variants = ["業務スーパー", "Gyomu"]
    elif "starbucks" in q_low or "スターバックス" in question:
        entity_query = "Starbucks"
        variants = ["スターバックス", "Starbucks"]
    elif "ichiran" in q_low or "一蘭" in question:
        entity_query = "Ichiran"
        variants = ["一蘭", "Ichiran"]
    elif "tiền nước" in q_low or "tien nuoc" in q_low or "二葉商事" in question:
        entity_query = "Tiền nước"
        variants = ["tiền nước", "二葉商事", "水道"]
    elif "tiền điện" in q_low or "tien dien" in q_low or "octopus" in q_low:
        entity_query = "Octopus Energy"
        variants = ["tiền điện", "Octopus Energy"]

    return "", [
        ToolCall(
            id="call_resolve_ent",
            name="resolve_entities",
            arguments_json=json.dumps(
                {"query": entity_query, "query_variants": variants},
                ensure_ascii=False,
            ),
        )
    ]
