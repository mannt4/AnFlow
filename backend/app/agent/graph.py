"""Pillar 4: Explicit LangGraph Deterministic Financial Agent State Machine.

Graph Topology:
    START -> router_node
    router_node --(safe_to_spend | standard_analytics | reconcile_balance)--> typed_tools_node
    router_node --(ad_hoc_sql)--> safe_sql_node
    router_node --(general_guidance)--> synthesizer_node
    safe_sql_node --(sql_error AND sql_attempts <= max_repair_attempts)--> safe_sql_node
    safe_sql_node --(ok OR retries exhausted)--> synthesizer_node
    typed_tools_node -> synthesizer_node -> END

Strict Invariant:
- The LLM NEVER performs arithmetic, percentages, or FX conversions.
- Every numerical figure in `answer` and `citations` comes verbatim from deterministic Python
  `Decimal` tools or AST-validated, RLS-enforced PostgreSQL `readonly_agent` SQL outputs.
"""

from __future__ import annotations

import hashlib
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

from app.agent.safe_sql import SafeSQLExecutor
from app.agent.tools import DeterministicFinancialTools
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import User
from app.ledger.fx_service import FxService
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier
from app.privacy.gate import PrivacyGate

AgentIntent = Literal[
    "safe_to_spend",
    "standard_analytics",
    "ad_hoc_sql",
    "reconcile_balance",
    "general_guidance",
]
AgentLocale = Literal["vi", "en", "ja"]

_ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"JPY", "VND", "KRW"})

_VI_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưàáạảãầấậẩẫằắặẳẵèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]",
    re.IGNORECASE,
)
_JA_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_VI_KEYWORDS: tuple[str, ...] = (
    "bao nhieu",
    "thang nay",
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


class RouterDecision(BaseModel):
    intent: AgentIntent
    selected_tool: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    reasoning: str = ""


class AgentCitation(BaseModel):
    label: str
    value: str
    currency: str | None = None
    source: str


class AgentChatResponse(BaseModel):
    """Structured grounded financial analyst response with full execution & Langfuse trace."""

    answer: str
    intent: AgentIntent
    tool_badge: Literal["typed_tool", "sandboxed_sql", "guidance"]
    tool_name: str | None = None
    base_currency: str
    data: dict[str, Any] = Field(default_factory=dict)
    table_columns: list[str] = Field(default_factory=list)
    table_rows: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[AgentCitation] = Field(default_factory=list)
    sql_query: str | None = None
    sql_attempts: int = 0
    sql_validation_log: list[dict[str, Any]] = Field(default_factory=list)
    execution_path: list[str] = Field(default_factory=list)
    trace_id: str
    langfuse_metadata: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class AgentGraphState(TypedDict, total=False):
    user_id: str
    question: str
    framed_question: str
    as_of_date: str
    base_currency: str
    locale: AgentLocale
    intent: AgentIntent
    selected_tool: str | None
    tool_args: dict[str, Any]
    tool_result: dict[str, Any] | None
    sql_query: str | None
    sql_attempts: int
    sql_error: str | None
    sql_validation_log: list[dict[str, Any]]
    sql_columns: list[str]
    sql_rows: list[dict[str, Any]]
    answer: str
    tool_badge: Literal["typed_tool", "sandboxed_sql", "guidance"]
    citations: list[dict[str, Any]]
    execution_path: list[str]
    trace_id: str
    started_at_perf: float
    langfuse_metadata: dict[str, Any]
    error: str | None


_DATE_RANGE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def _deterministic_route(
    question: str,
    as_of: date,
) -> RouterDecision | None:
    """Fast deterministic intent router for the 80% core financial queries ($0 LLM)."""
    lower = question.lower()

    # 1. Safe-to-Spend
    if any(
        kw in lower
        for kw in (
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
        return RouterDecision(
            intent="safe_to_spend",
            selected_tool="calculate_safe_to_spend",
            tool_args={"as_of_date": as_of.isoformat()},
            reasoning="deterministic_safe_to_spend_trigger",
        )

    # 2. Explicit Ad-Hoc SQL / Custom Ranking / Cross-filter analytics
    if any(
        kw in lower
        for kw in (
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
        return RouterDecision(
            intent="ad_hoc_sql",
            selected_tool=None,
            tool_args={},
            reasoning="deterministic_ad_hoc_sql_trigger",
        )

    # 3. Balance Reconciliation
    if any(
        kw in lower
        for kw in (
            "reconcile",
            "actual balance",
            "cash drift",
            "unlogged cash",
            "đối chiếu số dư",
            "残高調整",
        )
    ):
        args: dict[str, Any] = {}
        u_match = _UUID_RE.search(question)
        if u_match:
            args["account_id"] = u_match.group(0)
        amt_match = re.search(r"(?:balance|to|is|=)\s*([0-9][0-9,\.]*)", lower)
        if amt_match:
            args["actual_balance"] = amt_match.group(1).replace(",", "")
        return RouterDecision(
            intent="reconcile_balance",
            selected_tool="reconcile_account_balance",
            tool_args=args,
            reasoning="deterministic_reconcile_trigger",
        )

    # 4. Recurring / Ghost Subscriptions
    if any(
        kw in lower
        for kw in (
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
        return RouterDecision(
            intent="standard_analytics",
            selected_tool="detect_recurring_subscriptions",
            tool_args={"lookback_days": 120, "as_of_date": as_of.isoformat()},
            reasoning="deterministic_recurring_trigger",
        )

    # 5. Spending Anomalies
    if any(kw in lower for kw in ("anomal", "unusual", "spike", "outlier", "bất thường", "異常")):
        return RouterDecision(
            intent="standard_analytics",
            selected_tool="detect_spending_anomalies",
            tool_args={"period_days": 30, "baseline_days": 90, "as_of_date": as_of.isoformat()},
            reasoning="deterministic_anomalies_trigger",
        )

    # 6. Standard Spending Breakdown
    if any(
        kw in lower
        for kw in (
            "spending",
            "spent",
            "spend",
            "breakdown",
            "expense",
            "how much did i",
            "total cost",
            "chi tiêu",
            "đã tiêu",
            "支出",
            "いくら使った",
        )
    ):
        dates = _DATE_RANGE_RE.findall(question)
        if len(dates) >= 2:
            start_s, end_s = dates[0], dates[1]
        elif "last 7" in lower or "this week" in lower or "tuần" in lower:
            start_s = (as_of - timedelta(days=6)).isoformat()
            end_s = as_of.isoformat()
        elif "last 90" in lower or "3 months" in lower:
            start_s = (as_of - timedelta(days=89)).isoformat()
            end_s = as_of.isoformat()
        else:
            start_s = date(as_of.year, as_of.month, 1).isoformat()
            end_s = as_of.isoformat()

        group_by = "category"
        if "merchant" in lower or "store" in lower or "shop" in lower:
            group_by = "merchant"
        elif "currency" in lower or "jpy" in lower or "vnd" in lower:
            group_by = "currency"
        elif "day" in lower or "daily" in lower:
            group_by = "day"

        currency_mode = "original" if "original currency" in lower else "base"
        return RouterDecision(
            intent="standard_analytics",
            selected_tool="get_spending_breakdown",
            tool_args={
                "start_date": start_s,
                "end_date": end_s,
                "group_by": group_by,
                "currency_mode": currency_mode,
            },
            reasoning="deterministic_spending_breakdown_trigger",
        )

    return None


class FinancialAgent:
    """Explicit LangGraph State Machine orchestrating Typed Tools + Sandboxed Safe SQL."""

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
        builder.add_node("safe_sql_node", self._safe_sql_node)
        builder.add_node("synthesizer_node", self._synthesizer_node)

        builder.add_edge(START, "router_node")
        builder.add_conditional_edges(
            "router_node",
            self._route_after_router,
            {
                "typed_tools_node": "typed_tools_node",
                "safe_sql_node": "safe_sql_node",
                "synthesizer_node": "synthesizer_node",
            },
        )
        builder.add_edge("typed_tools_node", "synthesizer_node")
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
        intent = state.get("intent", "general_guidance")
        if intent in ("safe_to_spend", "standard_analytics", "reconcile_balance"):
            return "typed_tools_node"
        if intent == "ad_hoc_sql":
            return "safe_sql_node"
        return "synthesizer_node"

    def _route_after_safe_sql(self, state: AgentGraphState) -> str:
        sql_err = state.get("sql_error")
        attempts = int(state.get("sql_attempts", 0))
        # Initial attempt is 1; up to `safe_sql_max_repair_attempts` (default 2) repair retries
        max_total = 1 + self._settings.safe_sql_max_repair_attempts
        if sql_err and attempts < max_total:
            return "safe_sql_node"
        return "synthesizer_node"

    async def _router_node(self, state: AgentGraphState) -> AgentGraphState:
        path = [*state.get("execution_path", []), "router_node"]
        question = state["question"]
        as_of = date.fromisoformat(state["as_of_date"])

        # Scrub PII & frame untrusted input before any LLM call
        gate_res = self._privacy_gate.process_text(question, context_label="agent_question")
        framed = gate_res.framed_body_text

        decision = _deterministic_route(gate_res.sanitized_body_text, as_of)
        if decision is None:
            messages = [
                {
                    "role": "system",
                    "content": (
                        "You are AnFlow's financial query router. Classify the user's question "
                        "into one intent: 'safe_to_spend', 'standard_analytics', 'ad_hoc_sql', "
                        "'reconcile_balance', or 'general_guidance'. Prefer typed tools for "
                        "standard analytics (get_spending_breakdown, "
                        "detect_recurring_subscriptions, detect_spending_anomalies) and "
                        "'ad_hoc_sql' for custom analytical queries. "
                        "Return strict JSON matching RouterDecision."
                    ),
                },
                {"role": "user", "content": framed},
            ]
            decision, _ = await self._gateway.complete_structured(
                messages=messages,
                response_model=RouterDecision,
                tier=ModelTier.TIER_2_REASONING,
                span_name="agent_router",
                metadata={"task": "agent_router"},
            )

        return {
            "framed_question": framed,
            "intent": decision.intent,
            "selected_tool": decision.selected_tool,
            "tool_args": dict(decision.tool_args),
            "execution_path": path,
        }

    async def _typed_tools_node(self, state: AgentGraphState) -> AgentGraphState:
        path = [*state.get("execution_path", []), "typed_tools_node"]
        uid = uuid.UUID(state["user_id"])
        as_of = date.fromisoformat(state["as_of_date"])
        tool_name = state.get("selected_tool") or "get_spending_breakdown"
        args = dict(state.get("tool_args") or {})

        try:
            if tool_name == "calculate_safe_to_spend":
                target_date = (
                    date.fromisoformat(str(args["as_of_date"])) if args.get("as_of_date") else as_of
                )
                sts_res = await self._tools.calculate_safe_to_spend(
                    user_id=uid, as_of_date=target_date
                )
                return {
                    "selected_tool": tool_name,
                    "tool_badge": "typed_tool",
                    "tool_result": sts_res.model_dump(mode="json"),
                    "execution_path": path,
                    "error": None,
                }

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
                brk_res = await self._tools.get_spending_breakdown(
                    user_id=uid,
                    start_date=start_d,
                    end_date=end_d,
                    group_by=group_by,
                    currency_mode=currency_mode,
                )
                return {
                    "selected_tool": tool_name,
                    "tool_badge": "typed_tool",
                    "tool_result": brk_res.model_dump(mode="json"),
                    "execution_path": path,
                    "error": None,
                }

            if tool_name == "detect_recurring_subscriptions":
                lookback = int(args.get("lookback_days", 120) or 120)
                rec_res = await self._tools.detect_recurring_subscriptions(
                    user_id=uid, lookback_days=lookback, as_of_date=as_of
                )
                return {
                    "selected_tool": tool_name,
                    "tool_badge": "typed_tool",
                    "tool_result": rec_res.model_dump(mode="json"),
                    "execution_path": path,
                    "error": None,
                }

            if tool_name == "detect_spending_anomalies":
                period_days = int(args.get("period_days", 30) or 30)
                baseline_days = int(args.get("baseline_days", 90) or 90)
                anom_res = await self._tools.detect_spending_anomalies(
                    user_id=uid,
                    period_days=period_days,
                    baseline_days=baseline_days,
                    as_of_date=as_of,
                )
                return {
                    "selected_tool": tool_name,
                    "tool_badge": "typed_tool",
                    "tool_result": anom_res.model_dump(mode="json"),
                    "execution_path": path,
                    "error": None,
                }

            if tool_name == "reconcile_account_balance":
                raw_acct = args.get("account_id")
                raw_bal = args.get("actual_balance")
                if not raw_acct or raw_bal is None:
                    return {
                        "selected_tool": tool_name,
                        "tool_badge": "typed_tool",
                        "tool_result": None,
                        "execution_path": path,
                        "error": (
                            "To reconcile an account balance, please provide both `account_id` "
                            "and `actual_balance` (or use the 1-tap Reconcile button)."
                        ),
                    }
                try:
                    acct_uuid = uuid.UUID(str(raw_acct))
                    bal_dec = Decimal(str(raw_bal))
                except (ValueError, InvalidOperation) as exc:
                    return {
                        "selected_tool": tool_name,
                        "tool_badge": "typed_tool",
                        "tool_result": None,
                        "execution_path": path,
                        "error": f"Invalid account_id or actual_balance: {exc}",
                    }
                rec_out = await self._tools.reconcile_account_balance(
                    user_id=uid,
                    account_id=acct_uuid,
                    actual_balance=bal_dec,
                    note=str(args.get("note")) if args.get("note") else None,
                )
                return {
                    "selected_tool": tool_name,
                    "tool_badge": "typed_tool",
                    "tool_result": rec_out.model_dump(mode="json"),
                    "execution_path": path,
                    "error": None,
                }

            return {
                "selected_tool": tool_name,
                "tool_badge": "typed_tool",
                "tool_result": None,
                "execution_path": path,
                "error": f"Unknown typed tool: {tool_name}",
            }
        except Exception as exc:
            return {
                "selected_tool": tool_name,
                "tool_badge": "typed_tool",
                "tool_result": None,
                "execution_path": path,
                "error": f"Tool execution error: {exc}",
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
        """Synthesize warm, concise grounded prose strictly from deterministic tool outputs."""
        path = [*state.get("execution_path", []), "synthesizer_node"]
        base_ccy = state["base_currency"]
        locale: AgentLocale = state.get("locale") or detect_locale(state["question"])
        intent = state.get("intent", "general_guidance")
        tool_name = state.get("selected_tool")
        tool_result = state.get("tool_result")
        sql_rows = state.get("sql_rows") or []
        sql_cols = state.get("sql_columns") or []
        error = state.get("error") or state.get("sql_error")

        citations: list[dict[str, Any]] = []
        badge: Literal["typed_tool", "sandboxed_sql", "guidance"] = state.get(
            "tool_badge", "guidance"
        )

        if error and not tool_result and not sql_rows:
            if locale == "vi":
                answer = (
                    "Mình chưa thể trả lời câu hỏi này lúc này. "
                    "Bạn thử hỏi về số tiền có thể tiêu an toàn hôm nay, "
                    "chi tiêu tháng này, gói đăng ký định kỳ hoặc khoản chi bất thường nhé."
                )
            elif locale == "ja":
                answer = (
                    "この質問には現在お答えできませんでした。"
                    "今日使えるお金、今月の支出内訳、定期支払い、または異常な支出について聞いてみてください。"
                )
            else:
                answer = (
                    "I could not complete that request right now. "
                    "Try asking about your safe-to-spend amount, spending breakdown, "
                    "recurring subscriptions, or unusual spending."
                )
        elif tool_name == "calculate_safe_to_spend" and tool_result:
            badge = "typed_tool"
            sts_total = tool_result["safe_to_spend_total"]
            sts_daily = tool_result["safe_to_spend_daily"]
            sts_weekly = tool_result["safe_to_spend_weekly"]
            liquid = tool_result["liquid_balance_base"]
            obligations = tool_result["upcoming_obligations_base"]
            savings = tool_result["monthly_savings_target_base"]
            days_rem = tool_result["days_remaining"]

            total_fmt = format_money_prose(sts_total, base_ccy)
            daily_fmt = format_money_prose(sts_daily, base_ccy)
            weekly_fmt = format_money_prose(sts_weekly, base_ccy)
            liquid_fmt = format_money_prose(liquid, base_ccy)
            ob_fmt = format_money_prose(obligations, base_ccy)
            sav_fmt = format_money_prose(savings, base_ccy)
            is_tight = Decimal(str(sts_total)) <= Decimal("0")

            if locale == "vi":
                if is_tight:
                    answer = (
                        f"Ngân sách tháng này đang hơi sát ({total_fmt} cho {days_rem} ngày "
                        f"còn lại, khoảng {daily_fmt}/ngày). Hiện bạn có {liquid_fmt}, trừ "
                        f"{ob_fmt} hóa đơn sắp tới và {sav_fmt} mục tiêu tiết kiệm — "
                        "bạn có thể cập nhật lại số dư hoặc điều chỉnh mục tiêu tiết kiệm nhé."
                    )
                else:
                    answer = (
                        f"Hôm nay bạn có thể tiêu an toàn {daily_fmt}/ngày "
                        f"(tổng còn {total_fmt} cho {days_rem} ngày còn lại, "
                        f"khoảng {weekly_fmt}/tuần). Tính từ {liquid_fmt} đang có, "
                        f"trừ {ob_fmt} hóa đơn sắp tới và {sav_fmt} mục tiêu tiết kiệm."
                    )
            elif locale == "ja":
                answer = (
                    f"残り{days_rem}日間で安心して使える金額は合計{total_fmt}"
                    f"（1日あたり{daily_fmt}、週あたり{weekly_fmt}）です。"
                    f"現在の残高{liquid_fmt}から、今後の固定費{ob_fmt}と"
                    f"貯蓄目標{sav_fmt}を差し引いて計算しています。"
                )
            else:
                if is_tight:
                    answer = (
                        f"Your budget is tight for the remaining {days_rem} days "
                        f"({total_fmt} left, or {daily_fmt}/day). You have {liquid_fmt} available "
                        f"after setting aside {ob_fmt} for upcoming bills and {sav_fmt} "
                        "for your savings goal."
                    )
                else:
                    answer = (
                        f"You can safely spend {daily_fmt}/day ({total_fmt} left for the "
                        f"remaining {days_rem} days, or {weekly_fmt}/week). That's based on "
                        f"{liquid_fmt} available minus {ob_fmt} in upcoming bills and "
                        f"{sav_fmt} for your savings goal."
                    )

            citations = [
                {
                    "label": "Safe-to-Spend Total",
                    "value": str(sts_total),
                    "currency": base_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Safe-to-Spend Daily",
                    "value": str(sts_daily),
                    "currency": base_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Safe-to-Spend Weekly",
                    "value": str(sts_weekly),
                    "currency": base_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Liquid Balances",
                    "value": str(liquid),
                    "currency": base_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Upcoming Obligations",
                    "value": str(obligations),
                    "currency": base_ccy,
                    "source": tool_name,
                },
                {
                    "label": "Savings Target",
                    "value": str(savings),
                    "currency": base_ccy,
                    "source": tool_name,
                },
            ]
        elif tool_name == "get_spending_breakdown" and tool_result:
            badge = "typed_tool"
            net_total = tool_result["total_net_spending_base"]
            tx_cnt = tool_result["transaction_count"]
            buckets = tool_result.get("buckets", [])
            group_by = str(tool_result.get("group_by", "category"))
            net_fmt = format_money_prose(net_total, base_ccy)

            top_parts: list[str] = []
            for b in buckets[:5]:
                raw_label = str(b.get("key") if group_by == "category" else b.get("label", ""))
                disp_label = (
                    _localize_category(raw_label, locale)
                    if group_by == "category"
                    else str(b.get("label", raw_label))
                )
                amt_fmt = format_money_prose(b["net_spending"], str(b["currency"]))
                pct_fmt = _format_pct_prose(b["share_pct"])
                top_parts.append(f"{disp_label}: {amt_fmt} ({pct_fmt}%)")

            if locale == "vi":
                if top_parts:
                    answer = (
                        f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                        f"bạn đã chi tổng cộng {net_fmt} qua {tx_cnt} giao dịch. "
                        f"Chi nhiều nhất: {'; '.join(top_parts)}."
                    )
                else:
                    answer = (
                        f"Từ {tool_result['start_date']} đến {tool_result['end_date']}, "
                        f"chưa có khoản chi nào được ghi nhận ({net_fmt})."
                    )
            elif locale == "ja":
                if top_parts:
                    answer = (
                        f"{tool_result['start_date']}〜{tool_result['end_date']}の支出合計は"
                        f"{net_fmt}（{tx_cnt}件）です。主な内訳：{'、'.join(top_parts)}。"
                    )
                else:
                    answer = (
                        f"{tool_result['start_date']}〜{tool_result['end_date']}の支出は"
                        f"ありません（{net_fmt}）。"
                    )
            else:
                if top_parts:
                    answer = (
                        f"You spent {net_fmt} across {tx_cnt} transactions from "
                        f"{tool_result['start_date']} to {tool_result['end_date']}. "
                        f"Top spending: {'; '.join(top_parts)}."
                    )
                else:
                    answer = (
                        f"No spending transactions were recorded from "
                        f"{tool_result['start_date']} to {tool_result['end_date']} ({net_fmt})."
                    )

            citations.append(
                {
                    "label": "Total Net Spending",
                    "value": str(net_total),
                    "currency": base_ccy,
                    "source": tool_name,
                }
            )
            for b in buckets[:5]:
                citations.append(
                    {
                        "label": str(b["label"]),
                        "value": str(b["net_spending"]),
                        "currency": str(b["currency"]),
                        "source": tool_name,
                    }
                )
        elif tool_name == "detect_recurring_subscriptions" and tool_result:
            badge = "typed_tool"
            subs = tool_result.get("subscriptions", [])
            monthly_eq = tool_result["total_monthly_equivalent_base"]
            upcoming = tool_result.get("upcoming_within_3_days", [])
            monthly_fmt = format_money_prose(monthly_eq, base_ccy)

            if subs:
                if locale == "vi":
                    names = ", ".join(
                        f"{s['merchant']} ("
                        f"{format_money_prose(s['average_amount_original'], str(s['currency']))}/"
                        f"{_CADENCE_LABELS_VI.get(str(s['cadence']), str(s['cadence']))})"
                        for s in subs[:5]
                    )
                    due_note = (
                        f" Có {len(upcoming)} khoản sắp tự trừ tiền trong 3 ngày tới."
                        if upcoming
                        else " Chưa có khoản nào sắp đến hạn trong 3 ngày tới."
                    )
                    answer = (
                        f"Mình phát hiện {len(subs)} khoản định kỳ, tổng khoảng "
                        f"{monthly_fmt}/tháng: {names}.{due_note}"
                    )
                elif locale == "ja":
                    names = "、".join(
                        f"{s['merchant']}（"
                        f"{format_money_prose(s['average_amount_original'], str(s['currency']))}）"
                        for s in subs[:5]
                    )
                    answer = (
                        f"{len(subs)}件の定期支払いが見つかりました（月換算 {monthly_fmt}）："
                        f"{names}。3日以内の更新予定は{len(upcoming)}件です。"
                    )
                else:
                    names = ", ".join(
                        f"{s['merchant']} ("
                        f"{format_money_prose(s['average_amount_original'], str(s['currency']))}/"
                        f"{s['cadence']})"
                        for s in subs[:5]
                    )
                    answer = (
                        f"Found {len(subs)} recurring subscription(s) totaling about "
                        f"{monthly_fmt}/month: {names}. "
                        f"{len(upcoming)} renewal(s) coming up within 3 days."
                    )
            else:
                if locale == "vi":
                    answer = "Chưa phát hiện gói đăng ký hay khoản trừ tiền định kỳ nào gần đây."
                elif locale == "ja":
                    answer = "最近の履歴から定期支払いは見つかりませんでした。"
                else:
                    answer = "No recurring subscriptions were found in your recent history."
            citations.append(
                {
                    "label": "Monthly Recurring Equivalent",
                    "value": str(monthly_eq),
                    "currency": base_ccy,
                    "source": tool_name,
                }
            )
        elif tool_name == "detect_spending_anomalies" and tool_result:
            badge = "typed_tool"
            anoms = tool_result.get("anomalies", [])
            if anoms:
                parts: list[str] = []
                for a in anoms[:3]:
                    cur_fmt = format_money_prose(a["current_amount_base"], base_ccy)
                    base_fmt = format_money_prose(a["baseline_amount_base"], base_ccy)
                    ratio = a["ratio"]
                    if a.get("anomaly_type") == "category_spike":
                        cat_lbl = _localize_category(a.get("category_slug"), locale)
                        if locale == "vi":
                            parts.append(
                                f"{cat_lbl} tăng lên {cur_fmt} "
                                f"(gấp {ratio} lần mức thường {base_fmt})"
                            )
                        else:
                            parts.append(
                                f"{cat_lbl} reached {cur_fmt} ({ratio}× your usual {base_fmt})"
                            )
                    else:
                        merch = str(a.get("merchant") or a.get("title") or "")
                        if locale == "vi":
                            parts.append(
                                f"{merch} hết {cur_fmt} (gấp {ratio} lần mức thường {base_fmt})"
                            )
                        else:
                            parts.append(
                                f"{merch} was {cur_fmt} ({ratio}× your usual {base_fmt})"
                            )

                if locale == "vi":
                    answer = (
                        f"Phát hiện {len(anoms)} khoản chi cao bất thường so với thói quen "
                        f"gần đây: {'; '.join(parts)}."
                    )
                elif locale == "ja":
                    ja_joined = "；".join(parts)
                    answer = f"{len(anoms)}件の通常より高い支出が見つかりました：{ja_joined}。"
                else:
                    answer = f"Spotted {len(anoms)} unusual spending spike(s): {'; '.join(parts)}."

                for a in anoms[:5]:
                    citations.append(
                        {
                            "label": str(a["title"]),
                            "value": str(a["current_amount_base"]),
                            "currency": base_ccy,
                            "source": tool_name,
                        }
                    )
            else:
                if locale == "vi":
                    answer = (
                        "Chi tiêu gần đây của bạn rất ổn định, "
                        "chưa có khoản nào tăng bất thường so với bình thường."
                    )
                elif locale == "ja":
                    answer = "最近の支出は安定しており、異常な増加は見つかりませんでした。"
                else:
                    answer = "Your recent spending looks steady with no unusual spikes."
        elif tool_name == "reconcile_account_balance" and tool_result:
            badge = "typed_tool"
            acct_name = str(tool_result["account_name"])
            acct_ccy = str(tool_result["currency"])
            actual_fmt = format_money_prose(tool_result["actual_balance"], acct_ccy)
            drift_fmt = format_money_prose(tool_result["drift_original"], acct_ccy, signed=True)
            if locale == "vi":
                answer = (
                    f"Đã cập nhật số dư {acct_name} thành {actual_fmt} "
                    f"(chênh lệch {drift_fmt})."
                )
            elif locale == "ja":
                answer = f"{acct_name}の残高を{actual_fmt}に更新しました（差額 {drift_fmt}）。"
            else:
                answer = (
                    f"Updated {acct_name} balance to {actual_fmt} (difference {drift_fmt})."
                )
            citations = [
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
        elif badge == "sandboxed_sql":
            if sql_rows:
                preview = "; ".join(
                    _format_sql_row_preview(row, base_ccy, locale) for row in sql_rows[:5]
                )
                if locale == "vi":
                    answer = (
                        f"Mình đã kiểm tra sổ chi tiêu và tìm thấy {len(sql_rows)} mục: "
                        f"{preview}."
                    )
                elif locale == "ja":
                    answer = f"家計データから{len(sql_rows)}件の結果が見つかりました：{preview}。"
                else:
                    answer = f"Here's what I found across {len(sql_rows)} result(s): {preview}."
                for idx, row in enumerate(sql_rows[:5]):
                    citations.append(
                        {
                            "label": f"Row {idx + 1}",
                            "value": ", ".join(f"{k}={v}" for k, v in row.items()),
                            "currency": None,
                            "source": "sandboxed_read_only_sql",
                        }
                    )
            else:
                if locale == "vi":
                    answer = "Chưa có dữ liệu chi tiêu phù hợp với câu hỏi này."
                elif locale == "ja":
                    answer = "該当する支出データは見つかりませんでした。"
                else:
                    answer = "No matching spending records were found for that question."
        else:
            badge = "guidance"
            if locale == "vi":
                answer = (
                    "Mình có thể giúp bạn xem hôm nay tiêu an toàn được bao nhiêu, "
                    "phân tích chi tiêu theo danh mục hoặc theo tiền Yên/VND, "
                    "kiểm tra gói đăng ký sắp gia hạn, hoặc phát hiện khoản chi bất thường."
                )
            elif locale == "ja":
                answer = (
                    "今日安心して使える金額、カテゴリ別やJPY/VND別の支出内訳、"
                    "定期支払いのチェック、通常より高い支出の検出などをお手伝いできます。"
                )
            else:
                answer = (
                    "I can check how much is safe to spend today, break down your spending "
                    "by category or currency (JPY/VND), spot upcoming subscriptions, "
                    "or highlight unusual spending spikes."
                )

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
            status="error" if (error and not tool_result and not sql_rows) else "ok",
            metadata=langfuse_meta,
        )

        return {
            "answer": answer,
            "tool_badge": badge,
            "citations": citations,
            "execution_path": path,
            "langfuse_metadata": langfuse_meta,
        }

    async def run(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AgentChatResponse:
        """Execute the compiled LangGraph state machine for `user_id` and return response."""
        trace_id = self._gateway.tracer.new_trace_id()
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            base_currency = user_row.base_currency.upper()

        effective_date = as_of_date or datetime.now(UTC).date()
        resolved_locale = detect_locale(question, locale)
        initial_state: AgentGraphState = {
            "user_id": str(user_id),
            "question": question,
            "as_of_date": effective_date.isoformat(),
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

        final_state: AgentGraphState = await self._graph.ainvoke(initial_state)
        return self._state_to_response(final_state)

    async def stream_events(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield node-by-node progress events followed by the final grounded response payload."""
        trace_id = self._gateway.tracer.new_trace_id()
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            base_currency = user_row.base_currency.upper()

        effective_date = as_of_date or datetime.now(UTC).date()
        resolved_locale = detect_locale(question, locale)
        state: AgentGraphState = {
            "user_id": str(user_id),
            "question": question,
            "as_of_date": effective_date.isoformat(),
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
        yield {"event": "final", "response": response.model_dump(mode="json")}

    @staticmethod
    def _state_to_response(state: AgentGraphState) -> AgentChatResponse:
        tool_result = state.get("tool_result") or {}
        table_columns = list(state.get("sql_columns") or [])
        table_rows = list(state.get("sql_rows") or [])

        # Populate tabular view for typed tools too so UI can render clean numeric tables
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

        return AgentChatResponse(
            answer=state.get("answer", ""),
            intent=state.get("intent", "general_guidance"),
            tool_badge=state.get("tool_badge", "guidance"),
            tool_name=state.get("selected_tool"),
            base_currency=state.get("base_currency", "JPY"),
            data=tool_result,
            table_columns=table_columns,
            table_rows=table_rows,
            citations=[AgentCitation(**c) for c in state.get("citations", [])],
            sql_query=state.get("sql_query"),
            sql_attempts=int(state.get("sql_attempts", 0)),
            sql_validation_log=list(state.get("sql_validation_log") or []),
            execution_path=list(state.get("execution_path") or []),
            trace_id=state.get("trace_id", ""),
            langfuse_metadata=dict(state.get("langfuse_metadata") or {}),
            error=state.get("error"),
        )
