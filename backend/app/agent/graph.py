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
from decimal import Decimal, InvalidOperation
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
        """Synthesize concise grounded answer strictly from deterministic tool outputs."""
        path = [*state.get("execution_path", []), "synthesizer_node"]
        base_ccy = state["base_currency"]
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
            answer = (
                f"I could not complete that query safely: {error}. "
                "Try asking for Safe-to-Spend, spending breakdown, subscriptions, or anomalies."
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
            answer = (
                f"Your Safe-to-Spend is {sts_total} {base_ccy} for the remaining {days_rem} days "
                f"({sts_daily} {base_ccy}/day, {sts_weekly} {base_ccy}/week). "
                f"Computed deterministically from {liquid} {base_ccy} liquid balances "
                f"minus {obligations} {base_ccy} upcoming confirmed obligations "
                f"and {savings} {base_ccy} monthly savings target."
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
            top_parts = [
                f"{b['label']}: {b['net_spending']} {b['currency']} ({b['share_pct']}%)"
                for b in buckets[:5]
            ]
            top_str = "; ".join(top_parts) if top_parts else "No expense transactions in this range"
            answer = (
                f"Total net spending from {tool_result['start_date']} to {tool_result['end_date']} "
                f"is {net_total} {base_ccy} across {tx_cnt} transactions "
                f"(transfers, adjustments, and merged duplicates excluded). "
                "top breakdown: "
                f"{top_str}."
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
            if subs:
                names = ", ".join(
                    f"{s['merchant']} "
                    f"({s['average_amount_original']} {s['currency']}/{s['cadence']})"
                    for s in subs[:5]
                )
                answer = (
                    f"Detected {len(subs)} recurring subscription(s) totaling "
                    f"{monthly_eq} {base_ccy}/month equivalent: {names}. "
                    f"{len(upcoming)} renewal(s) due within 3 days."
                )
            else:
                answer = "No recurring subscriptions were detected in the lookback window."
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
                summary = "; ".join(a["explanation"] for a in anoms[:3])
                answer = f"Found {len(anoms)} spending anomalie(s): {summary}"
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
                answer = "No unusual spending spikes or outlier transactions detected."
        elif tool_name == "reconcile_account_balance" and tool_result:
            badge = "typed_tool"
            answer = str(tool_result["message"])
            citations = [
                {
                    "label": "Actual Balance",
                    "value": str(tool_result["actual_balance"]),
                    "currency": str(tool_result["currency"]),
                    "source": tool_name,
                },
                {
                    "label": "Unlogged Cash / Drift",
                    "value": str(tool_result["drift_original"]),
                    "currency": str(tool_result["currency"]),
                    "source": tool_name,
                },
            ]
        elif badge == "sandboxed_sql":
            if sql_rows:
                preview = "; ".join(
                    ", ".join(f"{k}={v}" for k, v in row.items()) for row in sql_rows[:5]
                )
                answer = (
                    f"Executed sandboxed read-only SQL query and returned {len(sql_rows)} row(s): "
                    f"{preview}."
                )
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
                answer = "Sandboxed read-only SQL query succeeded and returned 0 rows."
        else:
            badge = "guidance"
            answer = (
                "I can calculate your multi-currency Safe-to-Spend, break down spending by "
                "category/merchant/currency, hunt recurring subscriptions, spot anomalies, "
                "reconcile cash drift, or run sandboxed read-only analytical queries."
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
        initial_state: AgentGraphState = {
            "user_id": str(user_id),
            "question": question,
            "as_of_date": effective_date.isoformat(),
            "base_currency": base_currency,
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
        state: AgentGraphState = {
            "user_id": str(user_id),
            "question": question,
            "as_of_date": effective_date.isoformat(),
            "base_currency": base_currency,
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
