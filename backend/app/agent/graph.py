"""Pillar 4: Explicit LangGraph Full Action Copilot State Machine.

Graph Topology:
    START -> router_node
    router_node --(read_tools | coaching)--> typed_tools_node -> synthesizer_node -> END
    router_node --(propose_action)--> propose_action_node -> synthesizer_node -> END
    router_node --(ad_hoc_sql)--> safe_sql_node
    safe_sql_node --(sql_error AND sql_attempts <= max_repair_attempts)--> safe_sql_node
    safe_sql_node --(ok OR retries exhausted)--> synthesizer_node -> END
    router_node --(clarify)--> synthesizer_node -> END

Strict Invariants:
- 0% LLM Arithmetic: every sum, diff, percentage, FX conversion, Safe-to-Spend,
  and action preview is computed strictly in Python `Decimal` or RLS-enforced SQL.
- Tier 0 Local Privacy: current message & conversation history are scrubbed via
  `PrivacyGate` before any LLM call or telemetry trace.
- Strict Propose-then-Confirm: LLM NEVER mutates ledger tables directly; write intents
  create server-persisted RLS-enforced `AgentActionProposal` cards requiring explicit
  user confirmation.
- Numeric Grounding Guardrail: LLM-synthesized prose is verified deterministically
  against grounded tool numbers; any ungrounded figure triggers safe localized fallback.
"""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.actions import (
    ActionIntentPayload,
    ActionProposalCard,
    CopilotActionService,
)
from app.agent.numeric_guard import verify_grounded_numbers
from app.agent.safe_sql import SafeSQLExecutor
from app.agent.tools import DeterministicFinancialTools, compute_period_comparison_delta
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, AgentThread, Category, User
from app.ledger.fx_service import FxService
from app.ledger.service import SpendingBreakdownResult, user_today
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier
from app.privacy.gate import PrivacyGate

logger = logging.getLogger(__name__)

AgentIntent = Literal[
    "safe_to_spend",
    "standard_analytics",
    "ad_hoc_sql",
    "reconcile_balance",
    "propose_action",
    "coaching",
    "clarify",
    "general_guidance",
]
ToolBadge = Literal["typed_tool", "sandboxed_sql", "action_proposal", "guidance"]
AgentLocale = Literal["vi", "en", "ja"]
ReadToolName = Literal[
    "calculate_safe_to_spend",
    "get_spending_breakdown",
    "detect_recurring_subscriptions",
    "detect_spending_anomalies",
    "search_transactions",
    "reconcile_account_balance",
]

_ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"JPY", "VND", "KRW"})

_VI_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưàáạảãầấậẩẫằắặẳẵèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]",
    re.IGNORECASE,
)
_JA_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_VI_KEYWORDS: tuple[str, ...] = (
    "bao nhieu",
    "thang nay",
    "thang truoc",
    "hom nay",
    "chi tieu",
    "an toan",
    "dinh ky",
    "bat thuong",
    "doi chieu",
    "danh muc",
    "tong chi",
    "so sanh",
    "goi dang ky",
    "tu tru tien",
    "ghi giup",
    "tiet kiem",
    "giao dich",
)

_EXPLICIT_SQL_FAST_PATH_RE = re.compile(
    r"\b(?:run\s+(?:a\s+)?sql|sql\s+query|execute\s+sql)\b",
    re.IGNORECASE,
)

_CATEGORY_LABELS_VI: dict[str, str] = {
    "food_dining": "Ăn uống",
    "groceries": "Đi chợ & Siêu thị",
    "convenience_store": "Cửa hàng tiện lợi",
    "transport": "Di chuyển & Tàu xe",
    "housing_rent": "Nhà ở & Tiền thuê",
    "utilities": "Điện nước & Viễn thông",
    "shopping": "Mua sắm",
    "health_medical": "Sức khỏe & Y tế",
    "entertainment": "Giải trí",
    "subscriptions": "Gói đăng ký",
    "education": "Giáo dục",
    "family_support": "Gửi gia đình",
    "travel": "Du lịch",
    "fees_fx": "Phí ngân hàng & FX",
    "other_expense": "Khác",
    "salary": "Lương",
    "freelance_bonus": "Thưởng & Thu nhập thêm",
    "refund_cashback": "Hoàn tiền",
    "other_income": "Thu nhập khác",
    "internal_transfer": "Chuyển khoản nội bộ",
    "card_repayment": "Thanh toán thẻ tín dụng",
    "balance_adjustment": "Điều chỉnh số dư",
    "investment_savings": "Đầu tư & Tiết kiệm",
    "ewallet_topup": "Nạp ví điện tử",
    "p2p_settlement": "Chuyển khoản bạn bè / Chia tiền",
}

_CATEGORY_LABELS_EN: dict[str, str] = {
    "food_dining": "Food & Dining",
    "groceries": "Groceries",
    "convenience_store": "Convenience Store",
    "transport": "Transport & Transit",
    "housing_rent": "Housing & Rent",
    "utilities": "Utilities & Telecom",
    "shopping": "Shopping",
    "health_medical": "Health & Medical",
    "entertainment": "Entertainment",
    "subscriptions": "Subscriptions",
    "education": "Education",
    "family_support": "Family Support",
    "travel": "Travel",
    "fees_fx": "Bank & FX Fees",
    "other_expense": "Other",
    "salary": "Salary",
    "freelance_bonus": "Bonus & Side Income",
    "refund_cashback": "Refund & Cashback",
    "other_income": "Other Income",
    "internal_transfer": "Internal Transfer",
    "card_repayment": "Credit Card Payment",
    "balance_adjustment": "Balance Adjustment",
    "investment_savings": "Investment & Savings",
    "ewallet_topup": "E-wallet Top-up",
    "p2p_settlement": "P2P & Split Settlement",
}

_ACCOUNT_TYPE_LABELS_VI: dict[str, str] = {
    "bank": "Ngân hàng",
    "e_wallet": "Ví điện tử",
    "credit_card": "Thẻ tín dụng",
    "cash": "Tiền mặt",
}

_ACCOUNT_TYPE_LABELS_EN: dict[str, str] = {
    "bank": "Bank",
    "e_wallet": "E-wallet",
    "credit_card": "Credit card",
    "cash": "Cash",
}

_CADENCE_LABELS_VI: dict[str, str] = {
    "monthly": "tháng",
    "weekly": "tuần",
    "yearly": "năm",
}


def detect_locale(
    question: str,
    explicit_locale: AgentLocale | None = None,
) -> AgentLocale:
    """Resolve response locale from explicit request or question language cues."""
    if explicit_locale in ("vi", "en", "ja"):
        return explicit_locale
    if _VI_DIACRITIC_RE.search(question):
        return "vi"
    lower = question.lower()
    if any(kw in lower for kw in _VI_KEYWORDS):
        return "vi"
    if _JA_KANA_RE.search(question):
        return "ja"
    return "en"


def format_money_prose(
    value: Decimal | str | int | float,
    currency: str,
    *,
    signed: bool = False,
) -> str:
    """Format monetary values naturally for human prose using exact Decimal rounding."""
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return f"{value} {currency.upper()}"

    ccy = currency.upper()
    sign = "-" if dec < 0 else ("+" if signed and dec > 0 else "")
    abs_dec = abs(dec)

    if ccy in _ZERO_DECIMAL_CURRENCIES:
        rounded = abs_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.0f}"
    else:
        rounded = abs_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.2f}"

    symbols = {"JPY": "¥", "VND": "₫", "USD": "$", "EUR": "€", "KRW": "₩"}
    sym = symbols.get(ccy)
    if sym:
        return f"{sign}{sym}{num_str}"
    return f"{sign}{num_str} {ccy}"


def _format_pct_prose(value: Decimal | str | int | float) -> str:
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
        rounded = dec.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        text = f"{rounded:.1f}"
        return text[:-2] if text.endswith(".0") else text
    except (InvalidOperation, ValueError):
        return str(value)


def _localize_category(slug_or_label: str | None, locale: AgentLocale) -> str:
    if not slug_or_label:
        return "Khác" if locale == "vi" else "Other"
    key = slug_or_label.strip().lower()
    if locale == "vi":
        return _CATEGORY_LABELS_VI.get(key, slug_or_label)
    return _CATEGORY_LABELS_EN.get(key, slug_or_label)


def _build_temporal_anchor(
    as_of: date,
    *,
    tz_name: str,
    payday_day: int,
    base_currency: str,
) -> dict[str, Any]:
    cur_start = date(as_of.year, as_of.month, 1)
    if as_of.month == 1:
        prev_y, prev_m = as_of.year - 1, 12
    else:
        prev_y, prev_m = as_of.year, as_of.month - 1
    prev_start = date(prev_y, prev_m, 1)
    prev_end = date(prev_y, prev_m, calendar.monthrange(prev_y, prev_m)[1])
    cur_month_total_days = calendar.monthrange(as_of.year, as_of.month)[1]
    week_start = as_of - timedelta(days=as_of.weekday())
    return {
        "today": as_of.isoformat(),
        "timezone": tz_name,
        "current_month": f"{as_of.year:04d}-{as_of.month:02d}",
        "current_month_start": cur_start.isoformat(),
        "current_month_end": as_of.isoformat(),
        "current_month_elapsed_days": as_of.day,
        "current_month_total_days": cur_month_total_days,
        "previous_month": f"{prev_y:04d}-{prev_m:02d}",
        "previous_month_start": prev_start.isoformat(),
        "previous_month_end": prev_end.isoformat(),
        "previous_month_total_days": prev_end.day,
        "this_week_start": week_start.isoformat(),
        "last_7_days_start": (as_of - timedelta(days=6)).isoformat(),
        "payday_day": payday_day,
        "base_currency": base_currency,
    }


def _format_sql_row_preview(
    row: dict[str, Any],
    base_ccy: str,
    locale: AgentLocale,
) -> str:
    row_ccy = str(row.get("currency") or row.get("currency_original") or base_ccy).upper()
    parts: list[str] = []
    for col, val in row.items():
        if val is None:
            continue
        low = col.lower()
        if low in ("currency", "currency_original") and any(
            k.lower()
            in (
                "total_original",
                "amount_original",
                "current_balance",
                "balance_original",
                "net_spending",
            )
            for k in row
        ):
            continue
        if low == "category_slug":
            parts.append(_localize_category(str(val), locale))
        elif low == "account_type":
            at_key = str(val).strip().lower()
            parts.append(
                _ACCOUNT_TYPE_LABELS_VI.get(at_key, str(val))
                if locale == "vi"
                else _ACCOUNT_TYPE_LABELS_EN.get(at_key, str(val))
            )
        elif low in ("merchant_raw_sanitized", "merchant_normalized", "name", "currency_original"):
            parts.append(str(val))
        elif low in ("total_base", "total_amount_base", "amount_base", "balance_base"):
            parts.append(format_money_prose(val, base_ccy))
        elif low in (
            "total_original",
            "amount_original",
            "current_balance",
            "balance_original",
            "net_spending",
        ):
            parts.append(format_money_prose(val, row_ccy))
        elif low in ("tx_count", "transaction_count"):
            parts.append(f"{val} giao dịch" if locale == "vi" else f"{val} tx")
        else:
            parts.append(f"{val}")
    return " · ".join(parts)


class PlannedToolCall(BaseModel):
    tool_name: ReadToolName
    label: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)


class CopilotRouterPlan(BaseModel):
    """Structured multi-turn, multi-tool Copilot routing plan."""

    mode: Literal["read_tools", "propose_action", "ad_hoc_sql", "coaching", "clarify"]
    tool_calls: list[PlannedToolCall] = Field(default_factory=list, max_length=3)
    action_intent: ActionIntentPayload | None = None
    clarifying_question: str | None = None
    reasoning: str = ""


class AgentCitation(BaseModel):
    label: str
    value: str
    currency: str | None = None
    source: str


class EntityEvidenceSource(BaseModel):
    """Single raw statement descriptor included inside an aggregated Copilot answer."""

    merchant_raw: str
    canonical_brand: str | None = None
    tx_count: int
    subtotal_base: str
    subtotal_original: str
    currency: str
    subtotal_formatted: str
    match_reason: str = "ledger_match"


class EntityEvidenceGroup(BaseModel):
    """Transparent entity cluster powering the consumer-calm collapsible Evidence Strip."""

    cluster_label: str
    canonical_brand: str | None = None
    total_amount_base: str
    total_amount_formatted: str
    total_count: int
    currency: str
    start_date: str | None = None
    end_date: str | None = None
    tx_types: list[str] = Field(default_factory=list)
    sources: list[EntityEvidenceSource] = Field(default_factory=list)


class TableColumnMeta(BaseModel):
    """First-class display column contract for GroundedTableCard (ADR-002 v2.1)."""

    key: str
    label_vi: str
    label_en: str
    kind: Literal[
        "money", "percent", "count", "date", "datetime", "category", "tx_type", "text"
    ] = "text"
    currency: str | None = None


class AgentChatResponse(BaseModel):
    """Structured grounded financial copilot response with optional HITL Action Card."""

    thread_id: uuid.UUID | None = None
    answer: str
    intent: AgentIntent
    tool_badge: ToolBadge
    tool_name: str | None = None
    base_currency: str
    data: dict[str, Any] = Field(default_factory=dict)
    table_columns: list[str] = Field(default_factory=list)
    table_rows: list[dict[str, Any]] = Field(default_factory=list)
    table_schema: list[TableColumnMeta] = Field(default_factory=list)
    citations: list[AgentCitation] = Field(default_factory=list)
    entity_evidence: list[EntityEvidenceGroup] = Field(default_factory=list)
    action_proposal: ActionProposalCard | None = None
    sql_query: str | None = None
    sql_attempts: int = 0
    sql_validation_log: list[dict[str, Any]] = Field(default_factory=list)
    execution_path: list[str] = Field(default_factory=list)
    trace_id: str
    langfuse_metadata: dict[str, Any] = Field(default_factory=dict)
    working_memory_snapshot: dict[str, Any] | None = None
    error: str | None = None


class AgentGraphState(TypedDict, total=False):
    user_id: str
    thread_id: str | None
    question: str
    sanitized_question: str
    framed_question: str
    history: list[dict[str, Any]]
    recent_context_tx_ids: list[str]
    as_of_date: str
    timezone: str
    temporal_anchor: dict[str, Any]
    user_accounts_context: list[dict[str, Any]]
    category_slugs: list[str]
    base_currency: str
    locale: AgentLocale
    router_mode: Literal["read_tools", "propose_action", "ad_hoc_sql", "coaching", "clarify"]
    planned_tool_calls: list[dict[str, Any]]
    action_intent: dict[str, Any] | None
    clarifying_question: str | None
    intent: AgentIntent
    selected_tool: str | None
    tool_args: dict[str, Any]
    tool_result: dict[str, Any] | None
    action_proposal: dict[str, Any] | None
    sql_query: str | None
    sql_attempts: int
    sql_error: str | None
    sql_validation_log: list[dict[str, Any]]
    sql_columns: list[str]
    sql_rows: list[dict[str, Any]]
    answer: str
    tool_badge: ToolBadge
    citations: list[dict[str, Any]]
    execution_path: list[str]
    trace_id: str
    started_at_perf: float
    langfuse_metadata: dict[str, Any]
    error: str | None


_ROUTER_SYSTEM_PROMPT = """You are AnFlow's structured Financial Copilot Router for Vietnamese
residents living in Japan (primary currency JPY, secondary VND, default timezone Asia/Tokyo).

Analyze the user's current message together with the recent conversation history, temporal anchor,
user's accounts, and category slugs. Return ONLY strict JSON matching `CopilotRouterPlan`.

Modes:
1. `read_tools`: Run 1 to 3 typed deterministic read tools in parallel:
   - `calculate_safe_to_spend(as_of_date?)`
   - `get_spending_breakdown(start_date, end_date, group_by='category'|'merchant'|'currency'|'day',
     currency_mode='base'|'original', include_trip_accounts=false)`
     * For comparing 2 periods (e.g. "tháng này với tháng trước", "tháng 11 vs tháng 12"), emit TWO
       `get_spending_breakdown` calls with distinct `start_date`/`end_date` and labels
       (`current_month`, `previous_month`, etc.).
     * Set `include_trip_accounts=true` ONLY when the user explicitly asks about Vietnam trips, VND
       spending, or occasional trip accounts (e.g. TPBank / về VN).
   - `detect_recurring_subscriptions(lookback_days=120)`
   - `detect_spending_anomalies(period_days=30, baseline_days=90, include_trip_accounts=false)`
   - `search_transactions(query?, category_slug?, start_date?, end_date?, currency?, min_amount?,
     max_amount?, limit=15)`
   - `reconcile_account_balance(account_id, actual_balance, note?)`
2. `propose_action`: When the user asks to log, edit/update, add a fixed bill, or change
   budget/income/payday/savings goal. Populate `action_intent` for ONE of:
   - `log_transaction`: `amount`, `currency`, `merchant`, `tx_type`, `category_slug`, `occurred_at`,
     `account_name`, `note`
   - `update_transaction`: `target_transaction_id` or
     `search_query`/`search_date`/`search_amount`/`pick_latest`, plus
     `new_category_slug`/`new_tx_type`/`new_merchant_normalized`/`new_amount`,
     `learn_merchant_memory=true`
   - `upsert_fixed_obligation`: `obligation_name`, `amount`, `currency`, `cadence`, `due_day`
   - `update_budget_profile`: `monthly_income_base`, `payday_day`, `savings_goal_base`
   Note: Japanese/Vietnamese unit conversions: `1 man` / `1 vạn` / `1万` = `10000` JPY; `1 triệu` /
   `1tr` = `1000000` VND; `1k` = `1000` VND. Emit exact numeric values in `action_intent`.
3. `ad_hoc_sql`: Only for custom analytical queries not covered by the typed tools (rankings,
   cross-filters, counts).
4. `coaching`: Financial advice, budgeting tips, saving strategies, or general personal finance
   guidance tailored to the user's real numbers.
5. `clarify`: Only when a write request is missing critical fields (e.g. no amount to log) and
   cannot be safely inferred from history. Put a short, warm question in `clarifying_question`.

Resolve follow-up questions (e.g. "còn tháng trước thì sao?", "what about last month?") using the
conversation history and the exact dates in `temporal_anchor`."""


_SYNTHESIZER_SYSTEM_PROMPT = """You are AnFlow, a calm, thoughtful personal finance copilot for
Vietnamese living in Japan.
Write a clear, concise, human response in the exact `locale` specified in the payload (`vi`, `en`,
or `ja`).

STRICT RULES:
1. ZERO ARITHMETIC & ZERO INVENTED NUMBERS: Only cite figures explicitly present in `GROUNDED_DATA`.
   Prefer the preformatted strings in `formatted_hints` (e.g. ¥15,942, ₫50,887,000) and never output
   raw 4-decimal strings like `1380.0000` for JPY/VND.
2. Natural formatting: Use concise sentences or short bullet points (`- ...`). NEVER dump
   semicolon-separated lists or expose internal SQL/JSON/tool names.
3. For `propose_action`: Briefly confirm what will be recorded/updated and the Safe-to-Spend impact,
   then invite the user to tap Confirm or Cancel on the card below.
4. For `coaching`: Give practical, empathetic, specific advice grounded directly in the user's
   Safe-to-Spend and top spending categories—never print a generic capability menu.
5. Keep responses crisp (2–6 short lines)."""


def _extract_recent_tx_ids(history: list[dict[str, Any]]) -> list[str]:
    tx_ids: list[str] = []
    for turn in reversed(history[-6:]):
        payload = turn.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        data = payload.get("data") or {}
        if isinstance(data, dict):
            items = data.get("items")
            if isinstance(items, list):
                for it in items[:5]:
                    if isinstance(it, dict) and it.get("id"):
                        tx_ids.append(str(it["id"]))
            candidates = data.get("candidates")
            if isinstance(candidates, list):
                for it in candidates[:5]:
                    if isinstance(it, dict) and it.get("id"):
                        tx_ids.append(str(it["id"]))
        prop = payload.get("action_proposal")
        if isinstance(prop, dict):
            ex = prop.get("executed_result") or {}
            if isinstance(ex, dict) and ex.get("transaction_id"):
                tx_ids.append(str(ex["transaction_id"]))
        if tx_ids:
            break
    return list(dict.fromkeys(tx_ids))


def _build_formatted_hints(
    *,
    tool_name: str | None,
    tool_result: dict[str, Any] | None,
    action_proposal: dict[str, Any] | None,
    sql_rows: list[dict[str, Any]],
    base_ccy: str,
    locale: AgentLocale,
) -> dict[str, Any]:
    hints: dict[str, Any] = {"base_currency": base_ccy}
    if action_proposal:
        prev = action_proposal.get("preview") or {}
        if "amount_original" in prev and "currency_original" in prev:
            hints["amount_original_fmt"] = format_money_prose(
                prev["amount_original"], str(prev["currency_original"])
            )
        elif "amount" in prev and "currency" in prev:
            hints["amount_original_fmt"] = format_money_prose(prev["amount"], str(prev["currency"]))
        for key in (
            "safe_to_spend_before_total",
            "safe_to_spend_after_total",
            "safe_to_spend_before_daily",
            "safe_to_spend_after_daily",
            "safe_to_spend_delta_total",
            "fixed_obligations_before_base",
            "fixed_obligations_after_base",
        ):
            if key in prev and prev[key] is not None:
                hints[f"{key}_fmt"] = format_money_prose(
                    prev[key], base_ccy, signed=("delta" in key)
                )
        return hints

    if not tool_result:
        if sql_rows:
            hints["sql_previews"] = [
                _format_sql_row_preview(r, base_ccy, locale) for r in sql_rows[:5]
            ]
        return hints

    if tool_name == "calculate_safe_to_spend":
        for k in (
            "safe_to_spend_total",
            "safe_to_spend_daily",
            "safe_to_spend_weekly",
            "liquid_balance_base",
            "upcoming_obligations_base",
            "monthly_savings_target_base",
            "monthly_income_base",
            "cycle_variable_spent_base",
        ):
            if k in tool_result:
                hints[f"{k}_fmt"] = format_money_prose(tool_result[k], base_ccy)
    elif tool_name == "get_spending_breakdown":
        hints["total_net_spending_fmt"] = format_money_prose(
            tool_result.get("total_net_spending_base", "0"), base_ccy
        )
        group_by = str(tool_result.get("group_by", "category"))
        hints["top_buckets"] = [
            {
                "label": (
                    _localize_category(str(b.get("key") or b.get("label")), locale)
                    if group_by == "category"
                    else str(b.get("label"))
                ),
                "amount_fmt": format_money_prose(b["net_spending"], str(b["currency"])),
                "share_pct_fmt": f"{_format_pct_prose(b['share_pct'])}%",
            }
            for b in (tool_result.get("buckets") or [])[:5]
        ]
    elif tool_name == "compare_spending_periods" and "comparison_delta" in tool_result:
        delta = tool_result["comparison_delta"]
        hints["current_total_fmt"] = format_money_prose(
            delta["current_period"]["total_net_spending_base"], base_ccy
        )
        hints["baseline_total_fmt"] = format_money_prose(
            delta["baseline_period"]["total_net_spending_base"], base_ccy
        )
        hints["diff_amount_fmt"] = format_money_prose(delta["diff_amount"], base_ccy, signed=True)
        hints["diff_pct_fmt"] = (
            f"{_format_pct_prose(delta['diff_pct'])}%"
            if delta.get("diff_pct") is not None
            else None
        )
        hints["top_category_deltas"] = [
            {
                "label": _localize_category(str(d["key"]), locale),
                "current_fmt": format_money_prose(d["current_amount"], base_ccy),
                "baseline_fmt": format_money_prose(d["baseline_amount"], base_ccy),
                "diff_fmt": format_money_prose(d["diff_amount"], base_ccy, signed=True),
            }
            for d in (delta.get("top_category_deltas") or [])[:4]
        ]
    elif tool_name == "search_transactions":
        hints["items_fmt"] = [
            {
                "date": it["occurred_date"],
                "merchant": it["merchant"],
                "amount_fmt": format_money_prose(it["amount_original"], it["currency_original"]),
                "category": _localize_category(it.get("category_slug"), locale),
                "account": it.get("account_name"),
            }
            for it in (tool_result.get("items") or [])[:8]
        ]
    elif tool_name == "detect_recurring_subscriptions":
        hints["total_monthly_fmt"] = format_money_prose(
            tool_result.get("total_monthly_equivalent_base", "0"), base_ccy
        )
        hints["subscriptions_fmt"] = [
            {
                "merchant": s["merchant"],
                "amount_fmt": format_money_prose(s["average_amount_original"], s["currency"]),
                "cadence": s["cadence"],
                "days_until_due": s["days_until_due"],
            }
            for s in (tool_result.get("subscriptions") or [])[:5]
        ]
    elif tool_name == "detect_spending_anomalies":
        hints["anomalies_fmt"] = [
            {
                "label": (
                    _localize_category(a.get("category_slug"), locale)
                    if a.get("anomaly_type") == "category_spike"
                    else str(a.get("merchant") or a.get("title") or "")
                ),
                "current_fmt": format_money_prose(a["current_amount_base"], base_ccy),
                "baseline_fmt": format_money_prose(a["baseline_amount_base"], base_ccy),
                "ratio": str(a["ratio"]),
            }
            for a in (tool_result.get("anomalies") or [])[:4]
        ]
    elif tool_name == "reconcile_account_balance":
        acct_ccy = str(tool_result.get("currency", base_ccy))
        hints["actual_fmt"] = format_money_prose(tool_result["actual_balance"], acct_ccy)
        hints["drift_fmt"] = format_money_prose(
            tool_result["drift_original"], acct_ccy, signed=True
        )
    elif isinstance(tool_result.get("results"), list):
        sub_hints: list[dict[str, Any]] = []
        for entry in tool_result["results"]:
            sub_hints.append(
                {
                    "tool_name": entry.get("tool_name"),
                    "hints": _build_formatted_hints(
                        tool_name=entry.get("tool_name"),
                        tool_result=entry.get("result"),
                        action_proposal=None,
                        sql_rows=[],
                        base_ccy=base_ccy,
                        locale=locale,
                    ),
                }
            )
        hints["multi_tool_hints"] = sub_hints

    return hints


def _extract_citations(
    *,
    tool_name: str | None,
    tool_result: dict[str, Any] | None,
    action_proposal: dict[str, Any] | None,
    sql_rows: list[dict[str, Any]],
    base_ccy: str,
) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    if action_proposal:
        prev = action_proposal.get("preview") or {}
        if "safe_to_spend_before_total" in prev:
            citations.append(
                {
                    "label": "Safe-to-Spend Before",
                    "value": str(prev["safe_to_spend_before_total"]),
                    "currency": base_ccy,
                    "source": f"proposal:{action_proposal.get('action_type')}",
                }
            )
        if "safe_to_spend_after_total" in prev:
            citations.append(
                {
                    "label": "Safe-to-Spend After",
                    "value": str(prev["safe_to_spend_after_total"]),
                    "currency": base_ccy,
                    "source": f"proposal:{action_proposal.get('action_type')}",
                }
            )
        return citations

    if tool_result and tool_name == "calculate_safe_to_spend":
        for label, key in (
            ("Safe-to-Spend Total", "safe_to_spend_total"),
            ("Safe-to-Spend Daily", "safe_to_spend_daily"),
            ("Safe-to-Spend Weekly", "safe_to_spend_weekly"),
            ("Liquid Balances", "liquid_balance_base"),
            ("Upcoming Obligations", "upcoming_obligations_base"),
            ("Savings Target", "monthly_savings_target_base"),
        ):
            if key in tool_result:
                citations.append(
                    {
                        "label": label,
                        "value": str(tool_result[key]),
                        "currency": base_ccy,
                        "source": tool_name,
                    }
                )
    elif tool_result and tool_name == "get_spending_breakdown":
        citations.append(
            {
                "label": "Total Net Spending",
                "value": str(tool_result["total_net_spending_base"]),
                "currency": base_ccy,
                "source": tool_name,
            }
        )
        for b in (tool_result.get("buckets") or [])[:5]:
            citations.append(
                {
                    "label": str(b["label"]),
                    "value": str(b["net_spending"]),
                    "currency": str(b["currency"]),
                    "source": tool_name,
                }
            )
    elif tool_result and tool_name == "compare_spending_periods":
        delta = tool_result.get("comparison_delta") or {}
        cur_p = delta.get("current_period") or {}
        base_p = delta.get("baseline_period") or {}
        if "total_net_spending_base" in cur_p:
            citations.append(
                {
                    "label": f"Period ({cur_p.get('label', 'Current')})",
                    "value": str(cur_p["total_net_spending_base"]),
                    "currency": base_ccy,
                    "source": "get_spending_breakdown",
                }
            )
        if "total_net_spending_base" in base_p:
            citations.append(
                {
                    "label": f"Period ({base_p.get('label', 'Baseline')})",
                    "value": str(base_p["total_net_spending_base"]),
                    "currency": base_ccy,
                    "source": "get_spending_breakdown",
                }
            )
        if "diff_amount" in delta:
            citations.append(
                {
                    "label": "Period Delta",
                    "value": str(delta["diff_amount"]),
                    "currency": base_ccy,
                    "source": "compute_period_comparison_delta",
                }
            )
    elif tool_result and tool_name == "detect_recurring_subscriptions":
        citations.append(
            {
                "label": "Monthly Recurring Equivalent",
                "value": str(tool_result["total_monthly_equivalent_base"]),
                "currency": base_ccy,
                "source": tool_name,
            }
        )
    elif tool_result and tool_name == "detect_spending_anomalies":
        for a in (tool_result.get("anomalies") or [])[:5]:
            citations.append(
                {
                    "label": str(a["title"]),
                    "value": str(a["current_amount_base"]),
                    "currency": base_ccy,
                    "source": tool_name,
                }
            )
    elif tool_result and tool_name == "search_transactions":
        for it in (tool_result.get("items") or [])[:5]:
            citations.append(
                {
                    "label": f"{it['occurred_date']} · {it['merchant']}",
                    "value": str(it["amount_original"]),
                    "currency": str(it["currency_original"]),
                    "source": tool_name,
                }
            )
    elif tool_result and tool_name == "reconcile_account_balance":
        acct_ccy = str(tool_result["currency"])
        citations.extend(
            [
                {
                    "label": "Actual Balance",
                    "value": str(tool_result["actual_balance"]),
                    "currency": acct_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Unlogged Cash / Drift",
                    "value": str(tool_result["drift_original"]),
                    "currency": acct_ccy,
                    "source": tool_name,
                },
            ]
        )
    elif tool_result and isinstance(tool_result.get("results"), list):
        for entry in tool_result["results"]:
            citations.extend(
                _extract_citations(
                    tool_name=entry.get("tool_name"),
                    tool_result=entry.get("result"),
                    action_proposal=None,
                    sql_rows=[],
                    base_ccy=base_ccy,
                )[:3]
            )
    elif sql_rows:
        for idx, row in enumerate(sql_rows[:5]):
            citations.append(
                {
                    "label": f"Row {idx + 1}",
                    "value": ", ".join(f"{k}={v}" for k, v in row.items()),
                    "currency": None,
                    "source": "sandboxed_read_only_sql",
                }
            )
    return citations


def _build_deterministic_summary(
    *,
    locale: AgentLocale,
    base_ccy: str,
    intent: AgentIntent,
    tool_name: str | None,
    tool_result: dict[str, Any] | None,
    action_proposal: dict[str, Any] | None,
    clarifying_question: str | None,
    sql_rows: list[dict[str, Any]],
    badge: ToolBadge,
    error: str | None,
) -> str:
    """Clean, natural bilingual deterministic fallback when LLM fails or guardrail triggers."""
    if clarifying_question:
        return clarifying_question

    if error and not tool_result and not sql_rows and not action_proposal:
        if locale == "vi":
            return (
                "Mình chưa thể hoàn thành yêu cầu này lúc này. "
                "Bạn thử hỏi cụ thể hơn về số tiền tiêu an toàn hôm nay, chi tiêu theo tháng, "
                "hoặc giao dịch cần ghi nhé."
            )
        if locale == "ja":
            return (
                "このリクエストを完了できませんでした。"
                "今日使える金額、月別の支出内訳、または記録したい取引について聞いてみてください。"
            )
        return (
            "I could not complete that request right now. "
            "Try asking about your safe-to-spend amount, monthly spending, "
            "recurring bills, or a transaction you want to log."
        )

    if action_proposal:
        prev = action_proposal.get("preview") or {}
        title = str(action_proposal.get("title") or prev.get("title") or "")
        before_tot = format_money_prose(prev.get("safe_to_spend_before_total", "0"), base_ccy)
        after_tot = format_money_prose(prev.get("safe_to_spend_after_total", "0"), base_ccy)
        before_day = format_money_prose(prev.get("safe_to_spend_before_daily", "0"), base_ccy)
        after_day = format_money_prose(prev.get("safe_to_spend_after_daily", "0"), base_ccy)
        if locale == "vi":
            return (
                f"Mình đã chuẩn bị thẻ xác nhận: **{title}**.\n"
                f"- Safe-to-Spend còn lại: {before_tot} → {after_tot} "
                f"({before_day}/ngày → {after_day}/ngày).\n"
                "Chưa có thay đổi nào được lưu — bạn bấm **Xác nhận** bên dưới để thực hiện nhé."
            )
        if locale == "ja":
            return (
                f"確認カードを作成しました：**{title}**。\n"
                f"- Safe-to-Spend：{before_tot} → {after_tot}（{before_day}/日 → {after_day}/日）。"
                "\n"
                "下の**確認**ボタンを押すまでデータは変更されません。"
            )
        return (
            f"I prepared an action card for **{title}**.\n"
            f"- Safe-to-Spend impact: {before_tot} → {after_tot} "
            f"({before_day}/day → {after_day}/day).\n"
            "Nothing has been saved yet — tap **Confirm** below to apply it."
        )

    if tool_name == "calculate_safe_to_spend" and tool_result:
        sts_total = tool_result["safe_to_spend_total"]
        sts_daily = tool_result["safe_to_spend_daily"]
        sts_weekly = tool_result["safe_to_spend_weekly"]
        liquid = tool_result["liquid_balance_base"]
        obligations = tool_result["upcoming_obligations_base"]
        savings = tool_result["monthly_savings_target_base"]
        days_rem = tool_result["days_remaining"]
        b_mode = str(tool_result.get("budget_mode") or "liquid_balance")
        monthly_inc = tool_result.get("monthly_income_base", "0")
        cycle_var = tool_result.get("cycle_variable_spent_base", "0")

        total_fmt = format_money_prose(sts_total, base_ccy)
        daily_fmt = format_money_prose(sts_daily, base_ccy)
        weekly_fmt = format_money_prose(sts_weekly, base_ccy)
        liquid_fmt = format_money_prose(liquid, base_ccy)
        ob_fmt = format_money_prose(obligations, base_ccy)
        sav_fmt = format_money_prose(savings, base_ccy)
        inc_fmt = format_money_prose(monthly_inc, base_ccy)
        var_fmt = format_money_prose(cycle_var, base_ccy)
        is_tight = Decimal(str(sts_total)) <= Decimal("0")

        if b_mode == "paycheck_cycle":
            if locale == "vi":
                return (
                    f"Hôm nay bạn có thể tiêu an toàn {daily_fmt}/ngày "
                    f"(tổng còn {total_fmt} cho {days_rem} ngày còn lại trong chu kỳ, "
                    f"khoảng {weekly_fmt}/tuần). Tính theo chu kỳ lương {inc_fmt}, "
                    f"trừ {ob_fmt} chi cố định, {sav_fmt} tiết kiệm và {var_fmt} đã chi sinh hoạt."
                )
            if locale == "ja":
                return (
                    f"残り{days_rem}日間で安心して使える金額は合計{total_fmt}"
                    f"（1日あたり{daily_fmt}、週あたり{weekly_fmt}）です。"
                    f"収入{inc_fmt}から固定費{ob_fmt}、貯蓄目標{sav_fmt}、変動支出{var_fmt}を差し引いています。"
                )
            return (
                f"You can safely spend {daily_fmt}/day ({total_fmt} left for the "
                f"remaining {days_rem} days in your cycle, or {weekly_fmt}/week). "
                f"Based on {inc_fmt} income minus {ob_fmt} fixed bills, {sav_fmt} savings, "
                f"and {var_fmt} variable spending so far."
            )
        if locale == "vi":
            if is_tight:
                return (
                    f"Ngân sách chu kỳ này đang hơi sát ({total_fmt} cho {days_rem} ngày còn lại, "
                    f"khoảng {daily_fmt}/ngày). Hiện có {liquid_fmt}, trừ {ob_fmt} hóa đơn sắp tới "
                    f"và {sav_fmt} mục tiêu tiết kiệm."
                )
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
                f"残高{liquid_fmt}から固定費{ob_fmt}と貯蓄目標{sav_fmt}を差し引いて計算しています。"
            )
        if is_tight:
            return (
                f"Your budget is tight for the remaining {days_rem} days "
                f"({total_fmt} left, or {daily_fmt}/day) from {liquid_fmt} available "
                f"after {ob_fmt} in bills and {sav_fmt} for savings."
            )
        return (
            f"You can safely spend {daily_fmt}/day ({total_fmt} left for the "
            f"remaining {days_rem} days, or {weekly_fmt}/week) from {liquid_fmt} available "
            f"minus {ob_fmt} in upcoming bills and {sav_fmt} for your savings goal."
        )

    if tool_name == "get_spending_breakdown" and tool_result:
        net_fmt = format_money_prose(tool_result["total_net_spending_base"], base_ccy)
        tx_cnt = tool_result["transaction_count"]
        buckets = tool_result.get("buckets") or []
        group_by = str(tool_result.get("group_by", "category"))
        bullet_lines: list[str] = []
        for b in buckets[:5]:
            raw_label = str(b.get("key") if group_by == "category" else b.get("label", ""))
            disp_label = (
                _localize_category(raw_label, locale)
                if group_by == "category"
                else str(b.get("label", raw_label))
            )
            amt_fmt = format_money_prose(b["net_spending"], str(b["currency"]))
            pct_fmt = _format_pct_prose(b["share_pct"])
            bullet_lines.append(f"- {disp_label}: {amt_fmt} ({pct_fmt}%)")

        if locale == "vi":
            if bullet_lines:
                return (
                    f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                    f"bạn đã chi tổng cộng {net_fmt} qua {tx_cnt} giao dịch:\n"
                    + "\n".join(bullet_lines)
                )
            return (
                f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                f"chưa có khoản chi nào được ghi nhận ({net_fmt})."
            )
        if locale == "ja":
            if bullet_lines:
                return (
                    f"{tool_result['start_date']}〜{tool_result['end_date']}の支出合計は"
                    f"{net_fmt}（{tx_cnt}件）です：\n" + "\n".join(bullet_lines)
                )
            return (
                f"{tool_result['start_date']}〜{tool_result['end_date']}"
                f"の支出はありません（{net_fmt}）。"
            )
        if bullet_lines:
            return (
                f"You spent {net_fmt} across {tx_cnt} transactions from "
                f"{tool_result['start_date']} to {tool_result['end_date']}:\n"
                + "\n".join(bullet_lines)
            )
        return (
            f"No spending transactions were recorded from "
            f"{tool_result['start_date']} to {tool_result['end_date']} ({net_fmt})."
        )

    if (
        tool_name == "compare_spending_periods"
        and tool_result
        and "comparison_delta" in tool_result
    ):
        delta = tool_result["comparison_delta"]
        cur_p = delta["current_period"]
        base_p = delta["baseline_period"]
        cur_fmt = format_money_prose(cur_p["total_net_spending_base"], base_ccy)
        base_fmt = format_money_prose(base_p["total_net_spending_base"], base_ccy)
        diff_fmt = format_money_prose(delta["diff_amount"], base_ccy, signed=True)
        pct_str = (
            f" ({_format_pct_prose(delta['diff_pct'])}%)"
            if delta.get("diff_pct") is not None
            else ""
        )
        top_lines: list[str] = []
        for d in (delta.get("top_category_deltas") or [])[:3]:
            cat_lbl = _localize_category(str(d["key"]), locale)
            c_fmt = format_money_prose(d["current_amount"], base_ccy)
            b_fmt = format_money_prose(d["baseline_amount"], base_ccy)
            d_fmt = format_money_prose(d["diff_amount"], base_ccy, signed=True)
            top_lines.append(f"- {cat_lbl}: {b_fmt} → {c_fmt} ({d_fmt})")

        if locale == "vi":
            direction_vi = (
                "cao hơn"
                if delta["direction"] == "higher"
                else ("thấp hơn" if delta["direction"] == "lower" else "tương đương")
            )
            body = (
                f"So sánh kỳ {cur_p['start_date']}–{cur_p['end_date']} ({cur_fmt}) với "
                f"kỳ {base_p['start_date']}–{base_p['end_date']} ({base_fmt}): "
                f"chi tiêu {direction_vi} {diff_fmt}{pct_str}."
            )
            return f"{body}\n" + "\n".join(top_lines) if top_lines else body
        if locale == "ja":
            body = (
                f"{cur_p['start_date']}〜{cur_p['end_date']}（{cur_fmt}）と"
                f"{base_p['start_date']}〜{base_p['end_date']}（{base_fmt}）の比較："
                f"差額 {diff_fmt}{pct_str}。"
            )
            return f"{body}\n" + "\n".join(top_lines) if top_lines else body
        direction_en = (
            "higher by"
            if delta["direction"] == "higher"
            else ("lower by" if delta["direction"] == "lower" else "unchanged at")
        )
        body = (
            f"Comparing {cur_p['start_date']}–{cur_p['end_date']} ({cur_fmt}) vs "
            f"{base_p['start_date']}–{base_p['end_date']} ({base_fmt}): "
            f"spending is {direction_en} {diff_fmt}{pct_str}."
        )
        return f"{body}\n" + "\n".join(top_lines) if top_lines else body

    if tool_name == "search_transactions" and tool_result:
        items = tool_result.get("items") or []
        total_matched = tool_result.get("total_matched", len(items))
        if not items:
            if locale == "vi":
                return "Mình không tìm thấy giao dịch nào khớp với tiêu chí bạn hỏi."
            if locale == "ja":
                return "条件に一致する取引は見つかりませんでした。"
            return "No transactions matched your search criteria."
        lines = [
            f"- {it['occurred_date']} · {it['merchant']} · "
            f"{format_money_prose(it['amount_original'], it['currency_original'])} "
            f"({_localize_category(it.get('category_slug'), locale)})"
            for it in items[:8]
        ]
        if locale == "vi":
            return f"Mình tìm thấy {total_matched} giao dịch khớp:\n" + "\n".join(lines)
        if locale == "ja":
            return f"{total_matched}件の取引が見つかりました：\n" + "\n".join(lines)
        return f"Found {total_matched} matching transaction(s):\n" + "\n".join(lines)

    if tool_name == "detect_recurring_subscriptions" and tool_result:
        subs = tool_result.get("subscriptions") or []
        monthly_fmt = format_money_prose(tool_result["total_monthly_equivalent_base"], base_ccy)
        upcoming = tool_result.get("upcoming_within_3_days") or []
        if not subs:
            if locale == "vi":
                return "Chưa phát hiện gói đăng ký hay khoản trừ tiền định kỳ nào gần đây."
            if locale == "ja":
                return "最近の履歴から定期支払いは見つかりませんでした。"
            return "No recurring subscriptions were found in your recent history."
        lines = [
            f"- {s['merchant']}: {format_money_prose(s['average_amount_original'], s['currency'])}/"
            f"{_CADENCE_LABELS_VI.get(str(s['cadence']), str(s['cadence'])) if locale == 'vi' else s['cadence']}"  # noqa: E501
            for s in subs[:5]
        ]
        if locale == "vi":
            due_note = (
                f"Có {len(upcoming)} khoản sắp tự trừ tiền trong 3 ngày tới."
                if upcoming
                else "Chưa có khoản nào sắp đến hạn trong 3 ngày tới."
            )
            return (
                f"Mình phát hiện {len(subs)} khoản định kỳ, tổng khoảng {monthly_fmt}/tháng:\n"
                + "\n".join(lines)
                + f"\n{due_note}"
            )
        if locale == "ja":
            return (
                f"{len(subs)}件の定期支払いが見つかりました（月換算 {monthly_fmt}）：\n"
                + "\n".join(lines)
                + f"\n3日以内の更新予定は{len(upcoming)}件です。"
            )
        return (
            f"Found {len(subs)} recurring subscription(s) totaling about {monthly_fmt}/month:\n"
            + "\n".join(lines)
            + f"\n{len(upcoming)} renewal(s) coming up within 3 days."
        )

    if tool_name == "detect_spending_anomalies" and tool_result:
        anoms = tool_result.get("anomalies") or []
        if not anoms:
            if locale == "vi":
                return "Chi tiêu gần đây của bạn ổn định, chưa có khoản nào tăng bất thường."
            if locale == "ja":
                return "最近の支出は安定しており、異常な増加は見つかりませんでした。"
            return "Your recent spending looks steady with no unusual spikes."
        lines = []
        for a in anoms[:4]:
            cur_fmt = format_money_prose(a["current_amount_base"], base_ccy)
            base_fmt = format_money_prose(a["baseline_amount_base"], base_ccy)
            label = (
                _localize_category(a.get("category_slug"), locale)
                if a.get("anomaly_type") == "category_spike"
                else str(a.get("merchant") or a.get("title") or "")
            )
            if locale == "vi":
                lines.append(f"- {label}: {cur_fmt} (gấp {a['ratio']} lần mức thường {base_fmt})")
            else:
                lines.append(f"- {label}: {cur_fmt} ({a['ratio']}× your usual {base_fmt})")
        if locale == "vi":
            return f"Phát hiện {len(anoms)} khoản chi tăng bất thường:\n" + "\n".join(lines)
        if locale == "ja":
            return f"{len(anoms)}件の通常より高い支出が見つかりました：\n" + "\n".join(lines)
        return f"Spotted {len(anoms)} unusual spending spike(s):\n" + "\n".join(lines)

    if tool_name == "reconcile_account_balance" and tool_result:
        acct_name = str(tool_result["account_name"])
        acct_ccy = str(tool_result["currency"])
        actual_fmt = format_money_prose(tool_result["actual_balance"], acct_ccy)
        drift_fmt = format_money_prose(tool_result["drift_original"], acct_ccy, signed=True)
        if locale == "vi":
            return f"Đã cập nhật số dư {acct_name} thành {actual_fmt} (chênh lệch {drift_fmt})."
        if locale == "ja":
            return f"{acct_name}の残高を{actual_fmt}に更新しました（差額 {drift_fmt}）。"
        return f"Updated {acct_name} balance to {actual_fmt} (difference {drift_fmt})."

    if intent == "coaching" and tool_result and isinstance(tool_result.get("results"), list):
        sts_entry = next(
            (
                r["result"]
                for r in tool_result["results"]
                if r["tool_name"] == "calculate_safe_to_spend"
            ),
            None,
        )
        brk_entry = next(
            (
                r["result"]
                for r in tool_result["results"]
                if r["tool_name"] == "get_spending_breakdown"
            ),
            None,
        )
        lines = []
        if sts_entry:
            daily_fmt = format_money_prose(sts_entry["safe_to_spend_daily"], base_ccy)
            total_fmt = format_money_prose(sts_entry["safe_to_spend_total"], base_ccy)
            sav_fmt = format_money_prose(sts_entry["monthly_savings_target_base"], base_ccy)
            if locale == "vi":
                lines.append(
                    f"Hiện bạn còn {total_fmt} tiêu an toàn (~{daily_fmt}/ngày) sau khi giữ lại "
                    f"{sav_fmt} tiết kiệm."
                )
            else:
                lines.append(
                    f"You currently have {total_fmt} safe to spend (~{daily_fmt}/day) after "
                    f"setting aside {sav_fmt} for savings."
                )
        if brk_entry and brk_entry.get("buckets"):
            top_b = brk_entry["buckets"][0]
            top_cat = _localize_category(str(top_b.get("key")), locale)
            top_fmt = format_money_prose(top_b["net_spending"], str(top_b["currency"]))
            if locale == "vi":
                lines.append(
                    f"- Danh mục chi nhiều nhất tháng này là {top_cat} ({top_fmt}). "
                    "Nếu muốn tăng dư địa cuối tháng, bạn có thể ưu tiên đặt nhịp chi nhẹ lại ở "
                    "nhóm này hoặc kiểm tra các gói đăng ký định kỳ."
                )
            else:
                lines.append(
                    f"- Your top spending category this month is {top_cat} ({top_fmt}). "
                    "Pacing that category slightly or trimming unused recurring bills will widen "
                    "your daily headroom."
                )
        if lines:
            return "\n".join(lines)

    if badge == "sandboxed_sql":
        if sql_rows:
            lines = [f"- {_format_sql_row_preview(row, base_ccy, locale)}" for row in sql_rows[:5]]
            if locale == "vi":
                return (
                    f"Mình đã kiểm tra sổ chi tiêu và tìm thấy {len(sql_rows)} kết quả:\n"
                    + "\n".join(lines)
                )
            if locale == "ja":
                return f"家計データから{len(sql_rows)}件の結果が見つかりました：\n" + "\n".join(
                    lines
                )
            return f"Here is what I found across {len(sql_rows)} result(s):\n" + "\n".join(lines)
        if locale == "vi":
            return "Chưa có dữ liệu chi tiêu phù hợp với câu hỏi này."
        if locale == "ja":
            return "該当する支出データは見つかりませんでした。"
        return "No matching spending records were found for that question."

    if locale == "vi":
        return (
            "Bạn có thể hỏi mình bất kỳ câu nào về chi tiêu, so sánh giữa các tháng, "
            "tìm giao dịch, hoặc nhắn trực tiếp để ghi/sửa giao dịch và cập nhật ngân sách nhé."
        )
    if locale == "ja":
        return (
            "支出の分析、月別比較、取引検索、または取引記録や予算更新などお気軽にお聞きください。"
        )
    return (
        "Ask me anything about your safe-to-spend, monthly comparisons, transaction search, "
        "or tell me to log a transaction or update your budget."
    )


class FinancialAgent:
    """Explicit LangGraph Full Action Copilot with Multi-Turn Memory & HITL Action Cards."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        gateway: LLMGateway | None = None,
        privacy_gate: PrivacyGate | None = None,
        fx_service: FxService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._gateway = gateway or get_llm_gateway()
        self._privacy_gate = privacy_gate or PrivacyGate()
        self._fx = fx_service or FxService(settings=self._settings)
        self._tools = DeterministicFinancialTools(db=self._db, fx_service=self._fx)
        self._actions = CopilotActionService(
            db=self._db,
            gateway=self._gateway,
            fx_service=self._fx,
            privacy_gate=self._privacy_gate,
            settings=self._settings,
        )
        self._safe_sql = SafeSQLExecutor(
            db=self._db,
            gateway=self._gateway,
            settings=self._settings,
        )
        self._graph = self._compile_graph()

    def _compile_graph(self) -> Any:
        builder: StateGraph[AgentGraphState] = StateGraph(AgentGraphState)
        builder.add_node("router_node", self._router_node)
        builder.add_node("typed_tools_node", self._typed_tools_node)
        builder.add_node("propose_action_node", self._propose_action_node)
        builder.add_node("safe_sql_node", self._safe_sql_node)
        builder.add_node("synthesizer_node", self._synthesizer_node)

        builder.add_edge(START, "router_node")
        builder.add_conditional_edges(
            "router_node",
            self._route_after_router,
            {
                "typed_tools_node": "typed_tools_node",
                "propose_action_node": "propose_action_node",
                "safe_sql_node": "safe_sql_node",
                "synthesizer_node": "synthesizer_node",
            },
        )
        builder.add_edge("typed_tools_node", "synthesizer_node")
        builder.add_edge("propose_action_node", "synthesizer_node")
        builder.add_conditional_edges(
            "safe_sql_node",
            self._route_after_safe_sql,
            {
                "safe_sql_node": "safe_sql_node",
                "synthesizer_node": "synthesizer_node",
            },
        )
        builder.add_edge("synthesizer_node", END)
        return builder.compile()

    def _route_after_router(self, state: AgentGraphState) -> str:
        mode = state.get("router_mode", "coaching")
        if mode in ("read_tools", "coaching"):
            return "typed_tools_node"
        if mode == "propose_action":
            return "propose_action_node"
        if mode == "ad_hoc_sql":
            return "safe_sql_node"
        return "synthesizer_node"

    def _route_after_safe_sql(self, state: AgentGraphState) -> str:
        sql_err = state.get("sql_error")
        attempts = int(state.get("sql_attempts", 0))
        max_total = 1 + self._settings.safe_sql_max_repair_attempts
        if sql_err and attempts < max_total:
            return "safe_sql_node"
        return "synthesizer_node"

    async def _router_node(self, state: AgentGraphState) -> AgentGraphState:
        path = [*state.get("execution_path", []), "router_node"]
        question = state["question"]
        locale = state.get("locale") or detect_locale(question)
        anchor = dict(state.get("temporal_anchor") or {})
        history = list(state.get("history") or [])

        # Tier 0 Privacy: scrub current message + conversation history before LLM call
        gate_res = self._privacy_gate.process_text(question, context_label="agent_question")
        sanitized_q = gate_res.sanitized_body_text
        framed = gate_res.framed_body_text

        scrubbed_history: list[dict[str, str]] = []
        for turn in history[-10:]:
            role = str(turn.get("role") or "user")
            raw_content = str(turn.get("content") or "")
            clean_content = self._privacy_gate.process_text(
                raw_content, context_label="agent_history_turn"
            ).sanitized_body_text[:450]
            scrubbed_history.append({"role": role, "content": clean_content})

        recent_tx_ids = _extract_recent_tx_ids(history)

        # Narrow unambiguous fast-path strictly for explicit SQL commands
        # (preserves scripted SQL-repair tests without consuming queued SQL mocks)
        if _EXPLICIT_SQL_FAST_PATH_RE.search(sanitized_q):
            return {
                "sanitized_question": sanitized_q,
                "framed_question": framed,
                "recent_context_tx_ids": recent_tx_ids,
                "router_mode": "ad_hoc_sql",
                "intent": "ad_hoc_sql",
                "planned_tool_calls": [],
                "action_intent": None,
                "clarifying_question": None,
                "selected_tool": None,
                "tool_args": {},
                "execution_path": path,
            }

        router_context = {
            "temporal_anchor": anchor,
            "locale": locale,
            "accounts": state.get("user_accounts_context") or [],
            "category_slugs": state.get("category_slugs") or [],
            "recent_history": scrubbed_history,
            "recent_context_tx_ids": recent_tx_ids,
        }
        user_payload = (
            f"CONTEXT_JSON:\n{json.dumps(router_context, ensure_ascii=False)}\n\n"
            f"CURRENT_USER_MESSAGE:\n{framed}"
        )
        messages = [
            {"role": "system", "content": _ROUTER_SYSTEM_PROMPT},
            {"role": "user", "content": user_payload},
        ]

        try:
            plan, _ = await self._gateway.complete_structured(
                messages=messages,
                response_model=CopilotRouterPlan,
                tier=ModelTier.TIER_1_MULTIMODAL,
                span_name="agent_router",
                metadata={"task": "agent_router", "locale": locale},
            )
        except Exception as exc:
            logger.warning("Copilot router failed (%s); falling back to coaching snapshot", exc)
            plan = CopilotRouterPlan(
                mode="coaching",
                tool_calls=[
                    PlannedToolCall(
                        tool_name="calculate_safe_to_spend",
                        args={"as_of_date": anchor.get("today")},
                    )
                ],
                reasoning="router_error_fallback",
            )

        planned_dicts = [tc.model_dump(mode="json") for tc in plan.tool_calls[:3]]
        primary_tool = planned_dicts[0]["tool_name"] if planned_dicts else None
        primary_args = dict(planned_dicts[0].get("args") or {}) if planned_dicts else {}

        intent: AgentIntent
        if plan.mode == "read_tools":
            if len(planned_dicts) == 1 and primary_tool == "calculate_safe_to_spend":
                intent = "safe_to_spend"
            elif len(planned_dicts) == 1 and primary_tool == "reconcile_account_balance":
                intent = "reconcile_balance"
            else:
                intent = "standard_analytics"
        elif plan.mode == "propose_action":
            intent = "propose_action"
        elif plan.mode == "ad_hoc_sql":
            intent = "ad_hoc_sql"
        elif plan.mode == "clarify":
            intent = "clarify"
        else:
            intent = "coaching"

        return {
            "sanitized_question": sanitized_q,
            "framed_question": framed,
            "recent_context_tx_ids": recent_tx_ids,
            "router_mode": plan.mode,
            "intent": intent,
            "planned_tool_calls": planned_dicts,
            "action_intent": plan.action_intent.model_dump(mode="json")
            if plan.action_intent
            else None,
            "clarifying_question": plan.clarifying_question,
            "selected_tool": primary_tool,
            "tool_args": primary_args,
            "execution_path": path,
        }

    async def _execute_single_read_tool(
        self,
        *,
        uid: uuid.UUID,
        as_of: date,
        tool_name: str,
        args: dict[str, Any],
    ) -> tuple[str, Any, str | None]:
        """Run one deterministic read tool under its own readonly RLS session."""
        try:
            if tool_name == "calculate_safe_to_spend":
                target_date = (
                    date.fromisoformat(str(args["as_of_date"])) if args.get("as_of_date") else as_of
                )
                sts_res = await self._tools.calculate_safe_to_spend(
                    user_id=uid, as_of_date=target_date
                )
                return tool_name, sts_res, None

            if tool_name == "get_spending_breakdown":
                start_d = (
                    date.fromisoformat(str(args["start_date"]))
                    if args.get("start_date")
                    else date(as_of.year, as_of.month, 1)
                )
                end_d = date.fromisoformat(str(args["end_date"])) if args.get("end_date") else as_of
                group_by = cast(
                    Literal["category", "merchant", "currency", "day"],
                    args.get("group_by", "category")
                    if args.get("group_by") in ("category", "merchant", "currency", "day")
                    else "category",
                )
                currency_mode = cast(
                    Literal["base", "original"],
                    args.get("currency_mode", "base")
                    if args.get("currency_mode") in ("base", "original")
                    else "base",
                )
                include_trip = bool(args.get("include_trip_accounts", False))
                brk_res = await self._tools.get_spending_breakdown(
                    user_id=uid,
                    start_date=start_d,
                    end_date=end_d,
                    group_by=group_by,
                    currency_mode=currency_mode,
                    include_trip_accounts=include_trip,
                )
                return tool_name, brk_res, None

            if tool_name == "detect_recurring_subscriptions":
                lookback = int(args.get("lookback_days", 120) or 120)
                sub_res = await self._tools.detect_recurring_subscriptions(
                    user_id=uid, lookback_days=lookback, as_of_date=as_of
                )
                return tool_name, sub_res, None

            if tool_name == "detect_spending_anomalies":
                period_days = int(args.get("period_days", 30) or 30)
                baseline_days = int(args.get("baseline_days", 90) or 90)
                include_trip = bool(args.get("include_trip_accounts", False))
                anom_res = await self._tools.detect_spending_anomalies(
                    user_id=uid,
                    period_days=period_days,
                    baseline_days=baseline_days,
                    as_of_date=as_of,
                    include_trip_accounts=include_trip,
                )
                return tool_name, anom_res, None

            if tool_name == "search_transactions":
                search_start_d = (
                    date.fromisoformat(str(args["start_date"])) if args.get("start_date") else None
                )
                search_end_d = (
                    date.fromisoformat(str(args["end_date"])) if args.get("end_date") else None
                )
                min_amt = (
                    Decimal(str(args["min_amount"]).replace(",", ""))
                    if args.get("min_amount") is not None
                    else None
                )
                max_amt = (
                    Decimal(str(args["max_amount"]).replace(",", ""))
                    if args.get("max_amount") is not None
                    else None
                )
                search_res = await self._tools.search_transactions(
                    user_id=uid,
                    query=str(args["query"]) if args.get("query") else None,
                    category_slug=str(args["category_slug"]) if args.get("category_slug") else None,
                    start_date=search_start_d,
                    end_date=search_end_d,
                    currency=str(args["currency"]) if args.get("currency") else None,
                    min_amount=min_amt,
                    max_amount=max_amt,
                    limit=int(args.get("limit", 15) or 15),
                    include_trip_accounts=bool(args.get("include_trip_accounts", True)),
                )
                return tool_name, search_res, None

            if tool_name == "reconcile_account_balance":
                raw_acct = args.get("account_id")
                raw_bal = args.get("actual_balance")
                if not raw_acct or raw_bal is None:
                    return (
                        tool_name,
                        None,
                        "To reconcile an account balance, please provide both `account_id` "
                        "and `actual_balance` (or use the 1-tap Reconcile button).",
                    )
                acct_uuid = uuid.UUID(str(raw_acct))
                bal_dec = Decimal(str(raw_bal))
                rec_res = await self._tools.reconcile_account_balance(
                    user_id=uid,
                    account_id=acct_uuid,
                    actual_balance=bal_dec,
                    note=str(args.get("note")) if args.get("note") else None,
                )
                return tool_name, rec_res, None

            return tool_name, None, f"Unknown typed tool: {tool_name}"
        except Exception as exc:
            return tool_name, None, f"Tool execution error: {exc}"

    async def _typed_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        path = [*state.get("execution_path", []), "typed_tools_node"]
        uid = uuid.UUID(state["user_id"])
        as_of = date.fromisoformat(state["as_of_date"])
        mode = state.get("router_mode", "read_tools")
        planned = list(state.get("planned_tool_calls") or [])

        if mode == "coaching" and not planned:
            cur_start = date(as_of.year, as_of.month, 1).isoformat()
            planned = [
                {
                    "tool_name": "calculate_safe_to_spend",
                    "label": "safe_to_spend",
                    "args": {"as_of_date": as_of.isoformat()},
                },
                {
                    "tool_name": "get_spending_breakdown",
                    "label": "current_month",
                    "args": {
                        "start_date": cur_start,
                        "end_date": as_of.isoformat(),
                        "group_by": "category",
                    },
                },
            ]
        elif not planned:
            planned = [
                {
                    "tool_name": state.get("selected_tool") or "calculate_safe_to_spend",
                    "label": None,
                    "args": dict(state.get("tool_args") or {}),
                }
            ]

        raw_outcomes = await asyncio.gather(
            *(
                self._execute_single_read_tool(
                    uid=uid,
                    as_of=as_of,
                    tool_name=str(tc["tool_name"]),
                    args=dict(tc.get("args") or {}),
                )
                for tc in planned[:3]
            )
        )

        # Single tool execution preserves flat top-level schema for backwards compatibility
        if len(raw_outcomes) == 1:
            t_name, res_obj, err = raw_outcomes[0]
            if err is not None or res_obj is None:
                return {
                    "selected_tool": t_name,
                    "tool_badge": "typed_tool",
                    "tool_result": None,
                    "execution_path": path,
                    "error": err or "Tool returned empty result",
                }
            return {
                "selected_tool": t_name,
                "tool_badge": "typed_tool",
                "tool_result": res_obj.model_dump(mode="json"),
                "execution_path": path,
                "error": None,
            }

        # Two get_spending_breakdown calls -> compute deterministic Python comparison_delta!
        successful = [
            (planned[i], t_name, res_obj)
            for i, (t_name, res_obj, err) in enumerate(raw_outcomes)
            if err is None and res_obj is not None
        ]
        if not successful:
            first_err = next((e for _, _, e in raw_outcomes if e), "All tools failed")
            return {
                "selected_tool": str(planned[0]["tool_name"]),
                "tool_badge": "typed_tool",
                "tool_result": None,
                "execution_path": path,
                "error": first_err,
            }

        if (
            len(successful) == 2
            and all(t == "get_spending_breakdown" for _, t, _ in successful)
            and isinstance(successful[0][2], SpendingBreakdownResult)
            and isinstance(successful[1][2], SpendingBreakdownResult)
        ):
            tc_a, _, brk_a = successful[0]
            tc_b, _, brk_b = successful[1]
            delta = compute_period_comparison_delta(
                brk_a,
                brk_b,
                label_a=tc_a.get("label"),
                label_b=tc_b.get("label"),
            )
            later = brk_b if brk_b.start_date > brk_a.start_date else brk_a
            return {
                "selected_tool": "compare_spending_periods",
                "tool_badge": "typed_tool",
                "tool_result": {
                    "base_currency": later.base_currency,
                    "comparison_delta": delta,
                    "periods": [
                        brk_a.model_dump(mode="json"),
                        brk_b.model_dump(mode="json"),
                    ],
                    "buckets": [b.model_dump(mode="json") for b in later.buckets],
                },
                "execution_path": path,
                "error": None,
            }

        # Multi-tool heterogeneous result (e.g. coaching snapshot or multi-question)
        packed_results = [
            {
                "tool_name": t_name,
                "label": tc.get("label"),
                "result": res_obj.model_dump(mode="json"),
            }
            for tc, t_name, res_obj in successful
        ]
        return {
            "selected_tool": "coaching_snapshot" if mode == "coaching" else "multi_tool_analysis",
            "tool_badge": "guidance" if mode == "coaching" else "typed_tool",
            "tool_result": {
                "base_currency": state["base_currency"],
                "results": packed_results,
            },
            "execution_path": path,
            "error": None,
        }

    async def _propose_action_node(self, state: AgentGraphState) -> AgentGraphState:
        """Validate write intent and persist pending HITL Action Proposal (0% ledger mutation)."""
        path = [*state.get("execution_path", []), "propose_action_node"]
        uid = uuid.UUID(state["user_id"])
        as_of = date.fromisoformat(state["as_of_date"])
        locale: AgentLocale = state.get("locale") or "vi"
        raw_intent = state.get("action_intent")

        if not raw_intent:
            return {
                "tool_badge": "guidance",
                "selected_tool": "clarify_action",
                "clarifying_question": state.get("clarifying_question")
                or (
                    "Bạn cho mình thêm chi tiết (số tiền, tên cửa hàng hoặc khoản cần cập nhật) "
                    "nhé?"
                    if locale == "vi"
                    else "Could you share more details (amount, merchant, or setting to update)?"
                ),
                "execution_path": path,
            }

        try:
            action_intent = ActionIntentPayload.model_validate(raw_intent)
        except Exception as exc:
            logger.warning("Invalid action_intent from router: %s", exc)
            return {
                "tool_badge": "guidance",
                "selected_tool": "clarify_action",
                "clarifying_question": (
                    "Mình chưa đọc rõ thông tin để tạo thẻ xác nhận. Bạn nói rõ lại số tiền và nội "
                    "dung giúp mình nhé."
                    if locale == "vi"
                    else (
                        "I couldn't parse all required fields for that action. Could you restate "
                        "the amount and details?"
                    )
                ),
                "execution_path": path,
            }

        # Ensure a valid RLS-protected AgentThread exists for FK integrity
        thread_id_str = state.get("thread_id")
        if thread_id_str:
            thread_uuid = uuid.UUID(thread_id_str)
        else:
            now_utc = datetime.now(UTC)
            thread_uuid = uuid.uuid4()
            async with self._db.tenant_session(uid) as session:
                session.add(
                    AgentThread(
                        id=thread_uuid,
                        user_id=uid,
                        title=(state.get("sanitized_question") or "AnFlow Copilot")[:80],
                        created_at=now_utc,
                        updated_at=now_utc,
                    )
                )
                await session.flush()

        outcome = await self._actions.prepare_proposal(
            user_id=uid,
            thread_id=thread_uuid,
            intent=action_intent,
            as_of_date=as_of,
            locale=locale,
            recent_context_tx_ids=list(state.get("recent_context_tx_ids") or []),
        )

        if outcome.needs_clarification or outcome.proposal is None:
            return {
                "thread_id": str(thread_uuid),
                "intent": "clarify",
                "tool_badge": "guidance",
                "selected_tool": f"clarify_{action_intent.action_type}",
                "clarifying_question": outcome.clarifying_question,
                "tool_result": {"candidates": outcome.candidates} if outcome.candidates else None,
                "action_proposal": None,
                "execution_path": path,
            }

        card_dict = outcome.proposal.model_dump(mode="json")
        return {
            "thread_id": str(thread_uuid),
            "intent": "propose_action",
            "tool_badge": "action_proposal",
            "selected_tool": f"propose_{action_intent.action_type}",
            "tool_result": dict(outcome.proposal.preview),
            "action_proposal": card_dict,
            "clarifying_question": None,
            "execution_path": path,
            "error": None,
        }

    async def _safe_sql_node(self, state: AgentGraphState) -> AgentGraphState:
        attempt = int(state.get("sql_attempts", 0)) + 1
        path = [*state.get("execution_path", []), f"safe_sql_node#attempt_{attempt}"]
        uid = uuid.UUID(state["user_id"])
        as_of = date.fromisoformat(state["as_of_date"])
        val_log = list(state.get("sql_validation_log") or [])

        gen, _ = await self._safe_sql.generate_sql(
            framed_question=state.get("framed_question") or state["question"],
            base_currency=state["base_currency"],
            as_of_date=as_of,
            previous_sql=state.get("sql_query"),
            previous_error=state.get("sql_error"),
        )

        exec_res = await self._safe_sql.execute_sql(user_id=uid, sql=gen.sql)
        val_log.append(
            {
                "attempt": attempt,
                "sql": exec_res.sql,
                "success": exec_res.success,
                "row_count": exec_res.row_count,
                "tables_referenced": exec_res.tables_referenced,
                "violation_code": exec_res.violation_code,
                "error": exec_res.error,
            }
        )

        if exec_res.success:
            return {
                "selected_tool": "sandboxed_read_only_sql",
                "tool_badge": "sandboxed_sql",
                "sql_query": exec_res.sql,
                "sql_attempts": attempt,
                "sql_error": None,
                "sql_validation_log": val_log,
                "sql_columns": exec_res.columns,
                "sql_rows": exec_res.rows,
                "execution_path": path,
                "error": None,
            }

        return {
            "selected_tool": "sandboxed_read_only_sql",
            "tool_badge": "sandboxed_sql",
            "sql_query": exec_res.sql,
            "sql_attempts": attempt,
            "sql_error": exec_res.error or "SQL execution failed",
            "sql_validation_log": val_log,
            "sql_columns": [],
            "sql_rows": [],
            "execution_path": path,
            "error": exec_res.error,
        }

    async def _synthesizer_node(self, state: AgentGraphState) -> AgentGraphState:
        """Grounded Tier 1 LLM Synthesizer protected by deterministic Numeric Guardrail."""
        path = [*state.get("execution_path", []), "synthesizer_node"]
        base_ccy = state["base_currency"]
        locale: AgentLocale = state.get("locale") or detect_locale(state["question"])
        intent = state.get("intent", "coaching")
        tool_name = state.get("selected_tool")
        tool_result = state.get("tool_result")
        action_proposal = state.get("action_proposal")
        clarifying_q = state.get("clarifying_question")
        sql_rows = state.get("sql_rows") or []
        sql_cols = state.get("sql_columns") or []
        error = state.get("error") or state.get("sql_error")
        badge: ToolBadge = state.get("tool_badge", "guidance")

        citations = _extract_citations(
            tool_name=tool_name,
            tool_result=tool_result,
            action_proposal=action_proposal,
            sql_rows=sql_rows,
            base_ccy=base_ccy,
        )
        deterministic_fallback = _build_deterministic_summary(
            locale=locale,
            base_ccy=base_ccy,
            intent=intent,
            tool_name=tool_name,
            tool_result=tool_result,
            action_proposal=action_proposal,
            clarifying_question=clarifying_q,
            sql_rows=sql_rows,
            badge=badge,
            error=error,
        )

        numeric_guard_triggered = False
        ungrounded_numbers: list[str] = []
        synthesizer_mode = "deterministic"
        answer = deterministic_fallback

        has_grounded_context = bool(tool_result or action_proposal or sql_rows)
        should_call_llm = (
            has_grounded_context
            and not clarifying_q
            and not (error and not tool_result and not sql_rows and not action_proposal)
        )

        if should_call_llm:
            formatted_hints = _build_formatted_hints(
                tool_name=tool_name,
                tool_result=tool_result,
                action_proposal=action_proposal,
                sql_rows=sql_rows,
                base_ccy=base_ccy,
                locale=locale,
            )
            synth_payload = {
                "locale": locale,
                "base_currency": base_ccy,
                "intent": intent,
                "selected_tool": tool_name,
                "question": state.get("sanitized_question") or state["question"],
                "tool_result": tool_result,
                "action_proposal": action_proposal,
                "sql_rows": sql_rows[:10],
                "formatted_hints": formatted_hints,
            }
            messages = [
                {"role": "system", "content": _SYNTHESIZER_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"GROUNDED_DATA_JSON:\n{json.dumps(synth_payload, ensure_ascii=False)}"
                    ),
                },
            ]
            try:
                llm_res = await self._gateway.complete(
                    messages=messages,
                    tier=ModelTier.TIER_1_MULTIMODAL,
                    temperature=0.1,
                    span_name="agent_synthesizer",
                    metadata={
                        "task": "agent_synthesizer",
                        "locale": locale,
                        "intent": intent,
                        "selected_tool": tool_name or "",
                    },
                )
                candidate = (llm_res.content or "").strip()
                if candidate:
                    guard_source = {
                        "tool_result": tool_result,
                        "action_proposal": action_proposal,
                        "sql_rows": sql_rows,
                        "formatted_hints": formatted_hints,
                    }
                    guard = verify_grounded_numbers(candidate, guard_source)
                    if guard.passed:
                        answer = candidate
                        synthesizer_mode = "llm_grounded"
                    else:
                        numeric_guard_triggered = True
                        ungrounded_numbers = guard.ungrounded_numbers
                        synthesizer_mode = "deterministic_guard_fallback"
                        logger.warning(
                            "Numeric grounding guardrail triggered; ungrounded=%s",
                            ungrounded_numbers,
                        )
            except Exception as exc:
                logger.warning("Tier 1 synthesizer failed (%s); using deterministic fallback", exc)
                synthesizer_mode = "deterministic_error_fallback"

        elapsed_ms = int(
            (time.perf_counter() - float(state.get("started_at_perf", time.perf_counter()))) * 1000
        )
        uid_hash = hashlib.sha256(state["user_id"].encode("utf-8")).hexdigest()[:16]
        langfuse_meta: dict[str, Any] = {
            "user_hash": uid_hash,
            "intent": intent,
            "tool_badge": badge,
            "selected_tool": tool_name,
            "execution_path": path,
            "synthesizer_mode": synthesizer_mode,
            "numeric_guard_triggered": numeric_guard_triggered,
            "ungrounded_numbers": ungrounded_numbers,
            "sql_attempts": int(state.get("sql_attempts", 0)),
            "sql_row_count": len(sql_rows),
            "sql_columns": sql_cols,
            "latency_ms": elapsed_ms,
        }

        self._gateway.tracer.record_generation(
            trace_id=state["trace_id"],
            span_name="langgraph_financial_agent",
            model=f"langgraph/{badge}",
            tier="agent_orchestrator",
            latency_ms=elapsed_ms,
            status="error" if (error and not has_grounded_context) else "ok",
            metadata=langfuse_meta,
        )

        return {
            "answer": answer,
            "tool_badge": badge,
            "citations": citations,
            "execution_path": path,
            "langfuse_metadata": langfuse_meta,
        }

    async def _prepare_initial_state(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        thread_id: uuid.UUID | None = None,
        history: list[dict[str, Any]] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AgentGraphState:
        trace_id = self._gateway.tracer.new_trace_id()
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            base_currency = user_row.base_currency.upper()
            tz_name = user_row.timezone or "Asia/Tokyo"
            payday_day = int((user_row.settings_json or {}).get("cycle_start_day", 1) or 1)
            accounts = list(
                (await session.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            cats = list((await session.execute(select(Category))).scalars().all())

        effective_date = as_of_date or user_today(tz_name)
        resolved_locale = detect_locale(question, locale)
        anchor = _build_temporal_anchor(
            effective_date,
            tz_name=tz_name,
            payday_day=payday_day,
            base_currency=base_currency,
        )
        accounts_ctx = [
            {
                "name": a.name,
                "currency": a.currency.upper(),
                "type": a.account_type,
                "usage_mode": getattr(a, "usage_mode", "daily"),
            }
            for a in accounts[:15]
        ]
        category_slugs = sorted({c.slug for c in cats})

        return {
            "user_id": str(user_id),
            "thread_id": str(thread_id) if thread_id else None,
            "question": question,
            "history": list(history or []),
            "as_of_date": effective_date.isoformat(),
            "timezone": tz_name,
            "temporal_anchor": anchor,
            "user_accounts_context": accounts_ctx,
            "category_slugs": category_slugs,
            "base_currency": base_currency,
            "locale": resolved_locale,
            "sql_attempts": 0,
            "sql_validation_log": [],
            "sql_columns": [],
            "sql_rows": [],
            "execution_path": [],
            "trace_id": trace_id,
            "started_at_perf": time.perf_counter(),
        }

    async def run(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        thread_id: uuid.UUID | None = None,
        history: list[dict[str, Any]] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AgentChatResponse:
        """Execute the compiled LangGraph Copilot state machine and return response."""
        initial_state = await self._prepare_initial_state(
            user_id=user_id,
            question=question,
            thread_id=thread_id,
            history=history,
            as_of_date=as_of_date,
            locale=locale,
        )
        final_state: AgentGraphState = await self._graph.ainvoke(initial_state)
        return self._state_to_response(final_state)

    async def stream_events(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        thread_id: uuid.UUID | None = None,
        history: list[dict[str, Any]] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield node transitions, streamed answer deltas, and final grounded payload."""
        state = await self._prepare_initial_state(
            user_id=user_id,
            question=question,
            thread_id=thread_id,
            history=history,
            as_of_date=as_of_date,
            locale=locale,
        )
        trace_id = state["trace_id"]

        merged: dict[str, Any] = dict(state)
        async for chunk in self._graph.astream(state):
            for node_name, node_update in chunk.items():
                if isinstance(node_update, dict):
                    merged.update(node_update)
                yield {
                    "event": "node",
                    "node": node_name,
                    "trace_id": trace_id,
                    "intent": merged.get("intent"),
                    "selected_tool": merged.get("selected_tool"),
                }

        response = self._state_to_response(cast(AgentGraphState, merged))
        # Emit streamed answer deltas so frontend renders smooth live typography
        text = response.answer
        if text:
            words = text.split(" ")
            step = max(3, len(words) // 8)
            for idx in range(0, len(words), step):
                part = " ".join(words[idx : idx + step])
                suffix = " " if idx + step < len(words) else ""
                yield {"event": "answer_delta", "delta": part + suffix, "trace_id": trace_id}

        yield {"event": "final", "response": response.model_dump(mode="json")}

    @staticmethod
    def _state_to_response(state: AgentGraphState) -> AgentChatResponse:
        tool_result = state.get("tool_result") or {}
        table_columns = list(state.get("sql_columns") or [])
        table_rows = list(state.get("sql_rows") or [])

        if not table_rows and tool_result:
            if "buckets" in tool_result and isinstance(tool_result["buckets"], list):
                table_columns = [
                    "label",
                    "net_spending",
                    "currency",
                    "share_pct",
                    "transaction_count",
                ]
                table_rows = [{k: b.get(k) for k in table_columns} for b in tool_result["buckets"]]
            elif "items" in tool_result and isinstance(tool_result["items"], list):
                table_columns = [
                    "occurred_date",
                    "merchant",
                    "amount_original",
                    "currency_original",
                    "category_slug",
                    "account_name",
                ]
                table_rows = [{k: it.get(k) for k in table_columns} for it in tool_result["items"]]
            elif "subscriptions" in tool_result and isinstance(tool_result["subscriptions"], list):
                table_columns = [
                    "merchant",
                    "cadence",
                    "average_amount_original",
                    "currency",
                    "predicted_next_due_date",
                ]
                table_rows = [
                    {k: s.get(k) for k in table_columns} for s in tool_result["subscriptions"]
                ]
            elif "accounts" in tool_result and isinstance(tool_result["accounts"], list):
                table_columns = [
                    "name",
                    "account_type",
                    "balance_original",
                    "currency",
                    "balance_base",
                ]
                table_rows = [{k: a.get(k) for k in table_columns} for a in tool_result["accounts"]]

        raw_prop = state.get("action_proposal")
        proposal_card = ActionProposalCard.model_validate(raw_prop) if raw_prop else None
        raw_tid = state.get("thread_id")

        return AgentChatResponse(
            thread_id=uuid.UUID(raw_tid) if raw_tid else None,
            answer=state.get("answer", ""),
            intent=state.get("intent", "coaching"),
            tool_badge=state.get("tool_badge", "guidance"),
            tool_name=state.get("selected_tool"),
            base_currency=state.get("base_currency", "JPY"),
            data=tool_result,
            table_columns=table_columns,
            table_rows=table_rows,
            citations=[AgentCitation(**c) for c in state.get("citations", [])],
            action_proposal=proposal_card,
            sql_query=state.get("sql_query"),
            sql_attempts=int(state.get("sql_attempts", 0)),
            sql_validation_log=list(state.get("sql_validation_log") or []),
            execution_path=list(state.get("execution_path") or []),
            trace_id=state.get("trace_id", ""),
            langfuse_metadata=dict(state.get("langfuse_metadata") or {}),
            error=state.get("error"),
        )
