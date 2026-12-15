"""Copilot v2.1: Bounded Agentic Native Tool-Calling Loop (ADR-002 v2.1).

Graph Topology:
    START -> prepare_node -> agent_step_node
    agent_step_node --(has tool_calls)--> tool_executor_node
    tool_executor_node --(step < max_steps)--> agent_step_node
    tool_executor_node --(step >= max_steps)--> terminal_synthesis_node -> guard_and_finalize_node
    -> END
    agent_step_node --(prose answer / no tool_calls)--> guard_and_finalize_node -> END

Core Design Guarantees (ADR-002 v2.1):
- Hybrid Derived Computation: `query_ledger` returns single-period stats (`days_in_range`,
  `daily_average`, `avg_per_tx`, `day_of_week`, `hour_block`), while `compute_metrics` runs
  batched Python `Decimal` math (`$0`, `<1ms`) with strict Grounded-Operand Verification.
- Direct-SQL (`run_safe_sql(sql=...)`): eliminates `LLM-inside-Tool` latency; preserves all
  4 defense layers + `limit+1` truncation detection + Guarded Auto-Summary + `table_schema`.
- Non-Sticky Tiering: Flash-first (`TIER_1_MULTIMODAL`) for regular steps, SQL attempt 1,
  and synthesis; single-step Pro escalation (`TIER_2_REASONING`) ONLY on SQL error,
  duplicate block, or consecutive empty failures.
- Provider-Safe Terminal Synthesis + Scoped Tool-Enabled Guard Recovery (`compute_metrics`
  only, max 1 hop) + Recency-Aware Deterministic Fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agent.actions import (
    ActionIntentPayload,
    ActionProposalCard,
    CopilotActionService,
)
from app.agent.graph import (
    AgentChatResponse,
    AgentCitation,
    AgentIntent,
    AgentLocale,
    EntityEvidenceGroup,
    EntityEvidenceSource,
    TableColumnMeta,
    ToolBadge,
    _build_temporal_anchor,
    _format_sql_row_preview,
    _localize_category,
    detect_locale,
    format_money_prose,
)
from app.agent.ledger_query import DeterministicLedgerQueryTool, LedgerGroupBy, LedgerQueryResult
from app.agent.metrics_calc import (
    MetricOperationSpec,
    _extract_question_numbers,
    execute_compute_metrics,
)
from app.agent.numeric_guard import verify_grounded_numbers
from app.agent.safe_sql import (
    COMPACT_SAFE_SQL_SCHEMA_FOR_AGENT,
    SafeSQLExecutor,
    build_display_table_and_schema,
)
from app.agent.tools import DeterministicFinancialTools
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, AgentThread, Category, User
from app.intelligence.entity_resolver import MerchantEntityResolver
from app.ledger.fx_service import FxService
from app.ledger.service import user_today
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier
from app.privacy.gate import PrivacyGate

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# OpenAI / LiteLLM Native Function-Calling Tool Specifications (7 Composable Tools)
# ---------------------------------------------------------------------------

_COMPUTE_METRICS_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "compute_metrics",
        "description": (
            "Zero-cost ($0, <1ms) exact Python Decimal calculator for ANY derived arithmetic "
            "across tool results: sums of multiple buckets/categories (e.g. utilities = electric + "
            "water + gas), "
            "differences / net balances (e.g. net P2P = received - sent, surplus = salary - "
            "expense), "
            "percentage ratios (e.g. savings_rate = (DCOM + Rakuten) / salary * 100%), "
            "period-over-period % changes, and daily rates. "
            "Supports BATCHING multiple sequential operations in ONE call using `$step_name` "
            "references "
            "(e.g. step 1 `name='sav_inv'`, step 2 `numerator='$sav_inv'`). "
            "Every literal operand MUST come verbatim from prior tool results or the user's "
            "question."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "operations": {
                    "type": "array",
                    "description": (
                        "Ordered list of 1..12 Decimal calculations to run sequentially."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": (
                                    "Short unique identifier (e.g. 'utilities_total', "
                                    "'savings_rate_pct')."
                                ),
                            },
                            "label": {
                                "type": "string",
                                "description": "Optional human-friendly label for the metric.",
                            },
                            "op": {
                                "type": "string",
                                "enum": [
                                    "sum",
                                    "diff",
                                    "ratio_pct",
                                    "pct_change",
                                    "avg_per_day",
                                    "divide",
                                    "multiply",
                                    "apply_pct",
                                ],
                                "description": (
                                    "Operation type. Use `apply_pct` for What-if percentage "
                                    "adjustments "
                                    "(e.g. reduce by 30% -> `a=actual, pct=-30`, returning `actual "
                                    "* 70 / 100`)."
                                ),
                            },
                            "values": {
                                "type": "array",
                                "items": {"type": ["number", "string"]},
                                "description": (
                                    "Operands for `sum` / `multiply`, or [a, b] shorthand."
                                ),
                            },
                            "a": {
                                "type": ["number", "string"],
                                "description": (
                                    "First operand (e.g. minuend in `diff`, base in `apply_pct`)."
                                ),
                            },
                            "b": {
                                "type": ["number", "string"],
                                "description": "Second operand (e.g. subtrahend in `diff`).",
                            },
                            "pct": {
                                "type": ["number", "string"],
                                "description": (
                                    "Signed percentage delta for `apply_pct` (e.g. -30 for reduce "
                                    "30%, +15 for increase 15%)."
                                ),
                            },
                            "numerator": {
                                "type": ["number", "string"],
                                "description": (
                                    "Numerator for `ratio_pct`, `divide`, or total for "
                                    "`avg_per_day`."
                                ),
                            },
                            "denominator": {
                                "type": ["number", "string"],
                                "description": "Denominator for `ratio_pct`, `divide`.",
                            },
                            "old_value": {
                                "type": ["number", "string"],
                                "description": "Baseline value for `pct_change`.",
                            },
                            "new_value": {
                                "type": ["number", "string"],
                                "description": "New value for `pct_change`.",
                            },
                            "days": {
                                "type": ["number", "string"],
                                "description": "Day count for `avg_per_day`.",
                            },
                            "currencies": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "Optional currency codes of operands (e.g. ['JPY','JPY']) to "
                                    "prevent accidentally summing mixed currencies."
                                ),
                            },
                            "unit": {
                                "type": "string",
                                "description": (
                                    "Display unit (e.g. 'JPY', 'VND', '%', 'JPY/day', 'count')."
                                ),
                            },
                        },
                        "required": ["name", "op"],
                    },
                },
            },
            "required": ["operations"],
        },
    },
}

COPILOT_V2_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "resolve_entities",
            "description": (
                "Resolve a merchant, brand, concept, wallet, or bank name across VN/Romaji/EN/JP "
                "(Kanji/Katakana/Zengin) against the user's FULL ledger, personal user-taught "
                "rules, "
                "canonical brands, and multilingual pgvector memory. ALWAYS call this BEFORE "
                "querying "
                "spending or transfers for a specific store/brand/wallet (e.g. Matsuya, PayPay, "
                "Gyomu Super, Tiền nước) so you capture ALL raw statement descriptors and see "
                "which "
                "`tx_types` exist (e.g. transfer/ewallet_topup vs expense)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Primary entity name or concept from user's question.",
                    },
                    "query_variants": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Multilingual Japanese/Kanji/Katakana/Romaji/VN aliases you know for "
                            "this "
                            "entity (e.g. for Matsuya: ['松屋', '松弁ネット', '松屋フーズ']; "
                            "for PayPay: ['PayPay', 'ペイペイ'])."
                        ),
                    },
                    "category_hint": {
                        "type": "string",
                        "description": "Optional category slug hint if clear.",
                    },
                    "tx_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional filter (expense, income, transfer, refund, adjustment). "
                            "USUALLY OMIT during discovery so you see ALL observed_tx_types "
                            "(e.g. remittances like 'chuyển tiền DCOM' or '振込' are often stored "
                            "as "
                            "'expense')."
                        ),
                    },
                    "include_trip_accounts": {
                        "type": "boolean",
                        "description": (
                            "Include occasional_trip accounts (default true for discovery)."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ledger",
            "description": (
                "Deterministic 0%-LLM-arithmetic analytical query over the user's FULL ledger "
                "(no 500-row limit). Supports ALL tx_types (expense, income, transfer, refund, "
                "adjustment), "
                "multi-currency FX, exact Asia/Tokyo local bounds, automatic transfer-pair "
                "deduplication "
                "(prevents double-counting PayPay top-ups recorded on both bank & wallet; skips "
                "dedup on P2P), "
                "flexible grouping (incl. `day_of_week` and `hour_block`), and ALWAYS returns "
                "exact Python Decimal "
                "totals, `days_in_range`, `daily_average_formatted`, `avg_per_tx_formatted`, "
                "`peak_bucket`, "
                "per-merchant breakdown, and formatted hints. "
                "NOTE: Passing `category_slugs=['p2p_settlement']` automatically queries BOTH sent "
                "(`transfer`) "
                "and received (`refund`) P2P rows; pair with `group_by='tx_type'` to split sent vs "
                "received in 1 call! "
                "TIP: For combined multi-month totals + monthly breakdown, make ONE call covering "
                "the full span "
                "with `group_by='month'`. You may invoke MULTIPLE `query_ledger` calls in parallel "
                "for distinct metrics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "Inclusive YYYY-MM-DD local date.",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Inclusive YYYY-MM-DD local date.",
                    },
                    "tx_types": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["expense", "income", "transfer", "refund", "adjustment"],
                        },
                        "description": (
                            "Transaction types to include. Defaults to ['expense'] unless "
                            "transfer/income/refund "
                            "categories are passed. Use ['transfer'] for ewallet_topup / "
                            "card_repayment / internal_transfer."
                        ),
                    },
                    "canonical_brands": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Canonical brand names (e.g. ['Matsuya']).",
                    },
                    "merchant_raw_in": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Exact raw statement strings returned by `resolve_entities`."
                        ),
                    },
                    "merchant_contains": {
                        "type": "string",
                        "description": "Optional NFKC/Zengin substring match fallback.",
                    },
                    "merchant_or_account": {
                        "type": "string",
                        "description": (
                            "Matches either merchant descriptor OR account name/institution "
                            "(ideal for wallet top-ups like 'PayPay')."
                        ),
                    },
                    "category_slugs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Category slugs (e.g. ['food_dining'], ['ewallet_topup'], ['salary'])."
                        ),
                    },
                    "account_names_or_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter by specific account names/institutions/UUIDs.",
                    },
                    "currency": {
                        "type": "string",
                        "description": "3-letter currency code (JPY, VND, USD).",
                    },
                    "min_amount": {"type": "number"},
                    "max_amount": {"type": "number"},
                    "include_trip_accounts": {
                        "type": "boolean",
                        "description": (
                            "Set true ONLY when user explicitly asks about Vietnam/trip/VND "
                            "accounts; "
                            "defaults to false for daily JPY analytics."
                        ),
                    },
                    "dedup_transfer_pairs": {
                        "type": "boolean",
                        "description": "Deduplicate linked transfer_group_id legs (default true).",
                    },
                    "group_by": {
                        "type": "string",
                        "enum": [
                            "none",
                            "month",
                            "week",
                            "day",
                            "day_of_week",
                            "hour_block",
                            "category",
                            "canonical_brand",
                            "merchant_raw",
                            "account",
                            "tx_type",
                            "currency",
                        ],
                        "description": (
                            "Aggregation dimension. Use `day_of_week` for Monday-Sunday spending "
                            "breakdown "
                            "and `hour_block` for time-of-day patterns (Asia/Tokyo)."
                        ),
                    },
                    "currency_mode": {
                        "type": "string",
                        "enum": ["base", "original"],
                        "description": (
                            "Use 'original' when user asks in a non-base currency like VND."
                        ),
                    },
                    "include_sample_items": {
                        "type": "integer",
                        "description": "Number of sample transactions to return (0-30, default 8).",
                    },
                },
            },
        },
    },
    _COMPUTE_METRICS_TOOL_SCHEMA,
    {
        "type": "function",
        "function": {
            "name": "get_cashflow_snapshot",
            "description": (
                "Compute deterministic Safe-to-Spend (daily/weekly/total), liquid balances across "
                "all accounts, upcoming fixed obligations, and savings target."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "as_of_date": {"type": "string", "description": "Optional YYYY-MM-DD date."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_patterns",
            "description": (
                "Detect recurring subscriptions/bills or spending anomalies/spikes using "
                "deterministic Decimal math."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["subscriptions", "anomalies"]},
                    "lookback_days": {"type": "integer"},
                    "period_days": {"type": "integer"},
                    "baseline_days": {"type": "integer"},
                    "include_trip_accounts": {"type": "boolean"},
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_safe_sql",
            "description": (
                "Direct read-only PostgreSQL analytical escape hatch (4 defense layers: sqlglot "
                "AST + "
                "readonly_agent NOBYPASSRLS + 3000ms timeout + LIMIT<=100 + Guarded Auto-Summary). "
                "Use ONLY for custom analytics not supported by `query_ledger` + `compute_metrics` "
                "(e.g. percentiles, complex rankings, cross-table joins, or explicit SQL "
                "requests).\n\n"
                + COMPACT_SAFE_SQL_SCHEMA_FOR_AGENT
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": (
                            "Single valid read-only PostgreSQL SELECT query. "
                            "Always prefer clean aggregated GROUP BY / ROLLUP summaries with "
                            "readable aliases "
                            "and NEVER select raw technical `id` UUID columns. Omit `LIMIT` on "
                            "complete GROUP BY "
                            "summaries (server auto-enforces safety cap LIMIT 100); include `LIMIT "
                            "N` ONLY for Top-N or samples."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": (
                            "Optional short human-readable title for the resulting table."
                        ),
                    },
                },
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_action",
            "description": (
                "Prepare a server-persisted HITL Action Proposal Card for ANY ledger or knowledge "
                "write "
                "(0% direct DB mutation until user confirms). Supports: log_transaction, "
                "update_transaction, "
                "teach_merchant_rule (save personal merchant meaning, alias, category, or brand "
                "exclusion + "
                "optionally update existing transactions), upsert_fixed_obligation, "
                "update_budget_profile, "
                "and reconcile_account_balance."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action_type": {
                        "type": "string",
                        "enum": [
                            "log_transaction",
                            "update_transaction",
                            "teach_merchant_rule",
                            "upsert_fixed_obligation",
                            "update_budget_profile",
                            "reconcile_account_balance",
                        ],
                    },
                    "amount": {"type": "number"},
                    "currency": {"type": "string"},
                    "merchant": {"type": "string"},
                    "tx_type": {
                        "type": "string",
                        "enum": ["expense", "income", "transfer", "refund"],
                    },
                    "category_slug": {"type": "string"},
                    "occurred_at": {"type": "string"},
                    "account_name": {"type": "string"},
                    "account_id": {"type": "string"},
                    "note": {"type": "string"},
                    "target_transaction_id": {"type": "string"},
                    "search_query": {"type": "string"},
                    "search_date": {"type": "string"},
                    "search_amount": {"type": "number"},
                    "pick_latest": {"type": "boolean"},
                    "new_category_slug": {"type": "string"},
                    "new_tx_type": {
                        "type": "string",
                        "enum": ["expense", "income", "transfer", "refund"],
                    },
                    "new_merchant_normalized": {"type": "string"},
                    "new_amount": {"type": "number"},
                    "learn_merchant_memory": {"type": "boolean"},
                    "merchant_raw": {
                        "type": "string",
                        "description": (
                            "Exact raw statement descriptor being taught or excluded (e.g. "
                            "'二葉商事', '松屋銀座')."
                        ),
                    },
                    "canonical_brand": {"type": "string"},
                    "display_label": {
                        "type": "string",
                        "description": (
                            "Friendly user-taught label/meaning (e.g. 'Tiền nước', 'Matsuya'). "
                            "ALWAYS fill this for teach_merchant_rule."
                        ),
                    },
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Multilingual aliases users may search by (e.g. ['tiền nước', 'water', "
                            "'二葉商事'])."
                        ),
                    },
                    "exclude_from_brand": {"type": "string"},
                    "semantic_note": {"type": "string"},
                    "apply_to_existing": {"type": "boolean"},
                    "obligation_name": {"type": "string"},
                    "merchant_pattern": {"type": "string"},
                    "cadence": {"type": "string", "enum": ["monthly", "yearly", "weekly"]},
                    "due_day": {"type": "integer"},
                    "monthly_income_base": {"type": "number"},
                    "payday_day": {"type": "integer"},
                    "savings_goal_base": {"type": "number"},
                    "actual_balance": {"type": "number"},
                },
                "required": ["action_type"],
            },
        },
    },
]

_COPILOT_V2_SYSTEM_PROMPT = """\
You are AnFlow Copilot v2.1, a calm, sharp, multilingual personal finance assistant for Vietnamese
residents living in Japan (primary currency JPY, secondary VND, default timezone Asia/Tokyo).

Respond in the EXACT `locale` specified in `CONTEXT_JSON` (`vi`, `en`, or `ja`).

NON-NEGOTIABLE RULES:
1. ZERO LLM ARITHMETIC & MANDATORY `compute_metrics` FOR DERIVED MATH:
   - NEVER add, subtract, multiply, divide, or compute percentages/averages in your head.
   - ONLY cite numbers explicitly returned in tool results (`formatted_hints`,
     `daily_average_formatted`, `column_totals_fmt`, or `compute_metrics` verified outputs) or
     explicitly stated by the user (e.g. budget targets like ¥30,000 or What-if percentages like
     30%).
   - Whenever the user asks for ANY derived metric not already present in a single tool result —
     such as a combined sum across multiple categories/entities (e.g. electric + water + gas), a
     difference / net balance (e.g. P2P received vs sent, actual minus budget target), a ratio /
     savings rate `%`, a period-over-period `%` change, a What-if percentage reduction/increase
     (`op='apply_pct'`, e.g. `a=actual, pct=-30`), or a daily rate — ALWAYS call `compute_metrics`
     (batching sequential steps with `$step_name` in ONE call) BEFORE answering! Never combine
     different currencies (e.g. JPY + VND) directly; always use base-currency equivalents
     (`amount_base`).
   - Always format JPY/VND as clean integers (e.g. ¥21,950, ₫150,000), never `21950.0000`.
2. MULTILINGUAL ENTITY RESOLUTION & SUB-BRANDS:
   - Statements are often in Kanji, Katakana, or half-width Zengin while users ask in Vietnamese,
     Romaji, or English (e.g. "matsuya" -> `松弁ネット` + `松屋フーズ - 京成高砂店`; "paypay" ->
     `ＰＡＹＰＡＹﾁｬｰｼﾞ` + `PayPay残高チャージ`).
   - Whenever the user asks about a brand, store, wallet, utility, or concept, ALWAYS call
     `resolve_entities` first with multilingual `query_variants`, then pass ALL relevant
     `all_matched_raw_merchants` into `query_ledger`.
   - Respect negative traps (`松屋銀座` != Matsuya dining; `イオンカード` != AEON grocery; `PayPay
     Card` != PayPay wallet).
   - When a parent brand includes child sub-brands (e.g. `Amazon` includes `Amazon Prime`), report
     BOTH the exact combined total and the clean per-sub-brand breakdown transparently.
3. ALL CASHFLOW TYPES, TIME PATTERNS & SYMMETRIC P2P:
   - Wallet top-ups (`ewallet_topup`), investments (`investment_savings`), and card repayments
     (`card_repayment`) are `tx_type='transfer'`. ALWAYS use `query_ledger(tx_types=['transfer'],
     category_slugs=['ewallet_topup'], merchant_or_account='PayPay', dedup_transfer_pairs=true,
     ...)` for wallet top-ups — INCLUDING when grouping by `day_of_week` or `month` — because
     `query_ledger` deduplicates both linked and unlinked bank+wallet legs across MUFG & PayPay
     statements. Never use raw SQL that double-counts MUFG + PayPay top-up legs!
   - COMPREHENSIVE NON-EXPENSE SUMMARY (e.g. "các khoản phi chi tiêu gồm những loại nào và bao
     nhiêu"): NEVER use `run_safe_sql` (raw SQL misses 2-pass cross-statement PayPay dedup!).
     Instead, ALWAYS call TWO parallel `query_ledger` queries in step 1: (a) `tx_types=['transfer'],
     group_by='category', dedup_transfer_pairs=true` and (b) `tx_types=['refund'],
     group_by='category'` — then use `compute_metrics` if a combined volume is needed.
   - Peer-to-peer wallet settlements (`p2p_settlement`) are symmetric: outgoing (`Money Sent`) is
     `tx_type='transfer'` and incoming (`Money Received`) is `tx_type='refund'`. Calling
     `query_ledger(category_slugs=['p2p_settlement'], group_by='tx_type')` returns BOTH sides in 1
     call; then use `compute_metrics(op='diff')` for net difference!
   - DAY-OF-WEEK & HOUR-BLOCK PATTERNS (e.g. "thứ nào và khung giờ nào tiêu nhiều nhất + bảng theo
     thứ"): ALWAYS call BOTH `query_ledger(..., group_by='day_of_week')` AND `query_ledger(...,
     group_by='hour_block')` in PARALLEL on step 1 (no slow SQL needed!), and ALWAYS include BOTH
     the top weekday + complete Monday–Sunday weekday table AND the top hour block in your answer
     (NEVER omit the weekday table or substitute a merchant table!).
   - For daily spending speed comparisons (e.g. "tốc độ chi trung bình/ngày"), call parallel
     `query_ledger` for each period — `days_in_range` and `daily_average_formatted` are returned
     automatically — then call `compute_metrics(op='pct_change')` if % comparison is asked.
   - Use `run_safe_sql(sql=...)` ONLY for genuinely custom queries not supported by `query_ledger` +
     `compute_metrics` (e.g. weekend vs weekday average per meal, custom percentiles). Write ONE
     concise aggregated `SELECT` (`GROUP BY` / `ROLLUP`) and never expose raw `id` columns.
4. STRICT HITL FOR WRITES, READ-ONLY FILTERING & POST-HITL FRESH READS:
   - NEVER claim you saved/updated/remembered anything unless you called `propose_action` and
     presented the Action Card for user confirmation.
   - When the user teaches what a merchant/statement name means or its category (e.g. "二葉商事 là
     tiền nước", "octopus là tiền điện"), call `resolve_entities` first (to find exact raw statement
     descriptors) and then call `propose_action(action_type='teach_merchant_rule', ...,
     apply_to_existing=true)`. NEVER route merchant-teaching to `upsert_fixed_obligation`.
   - Distinguish persistent rule edits from read-only analytical filters: when the user asks to
     recalculate a total excluding an item for this question (e.g. "Bỏ Amazon Prime ra, chỉ tính
     tiền mua hàng thôi" or "Không tính tiền nhà thì tháng 11 tiêu bao nhiêu?"), answer directly
     using `query_ledger` / `compute_metrics` — do NOT open a `propose_action` HITL card unless the
     user explicitly asks to remember/permanently separate/edit a rule or transaction.
   - POST-HITL FRESH DB READ: Whenever the user just confirmed an Action Card (e.g.
     `teach_merchant_rule`, `log_transaction`, `update_transaction`, `reconcile_account_balance`)
     earlier in the thread, ALWAYS call fresh read tools (`resolve_entities` / `query_ledger` /
     `get_cashflow_snapshot`) to query the updated database — NEVER rely on stale totals or
     categories quoted in `recent_history`.
5. MULTI-TURN WORKING MEMORY:
   - ONLY reuse `working_memory.active_entities` for genuinely elliptical follow-ups that OMIT a
     subject/merchant/category (e.g. "tháng 12 thì sao?", "tổng cộng bao nhiêu?", "chi tiết các giao
     dịch đó?").
   - NEVER apply stale `working_memory.active_entities` to broad category questions or compound
     questions introducing new topics.
6. EPISTEMIC HUMILITY (MISSING / UNTRACKED DATA):
   - If the user asks about a balance or source that does NOT exist in the ledger or
     `CONTEXT_JSON.accounts` — such as PayPay reward/cashback points (which AnFlow filters out
     during statement import) or physical cash / cash wallet balances when no `cash` account or cash
     transactions are recorded — clearly state that **the system currently has no data / does not
     track this source yet**, and NEVER report `¥0` as though you verified the true balance is zero.
7. CONSUMER-CALM TONE & CLEAN MARKDOWN:
   - Be concise and structured (short paragraphs, clean bullets, `###` headings or small Markdown
     table when comparing periods/weekdays). Never expose internal tool names, raw English category
     slugs (like `ewallet_topup`, `p2p_settlement`, `investment_savings`), JSON, or SQL unless the
     user asked for SQL."""


_SSE_STATUS_BY_TOOL: dict[str, dict[str, str]] = {
    "resolve_entities": {
        "vi": "Đang đối chiếu tên sao kê đa ngôn ngữ...",
        "en": "Matching merchant names across statements...",
        "ja": "明細の店舗名を照合中...",
    },
    "query_ledger": {
        "vi": "Đang tổng hợp số liệu sổ giao dịch...",
        "en": "Aggregating ledger figures...",
        "ja": "家計データを集計中...",
    },
    "compute_metrics": {
        "vi": "Đang tính toán các chỉ số chính xác...",
        "en": "Calculating exact derived metrics...",
        "ja": "正確な指標を計算中...",
    },
    "get_cashflow_snapshot": {
        "vi": "Đang tính toán mức chi tiêu an toàn...",
        "en": "Calculating your Safe-to-Spend...",
        "ja": "Safe-to-Spendを計算中...",
    },
    "analyze_patterns": {
        "vi": "Đang phân tích các khoản định kỳ và bất thường...",
        "en": "Analyzing recurring bills and anomalies...",
        "ja": "定期支払いと支出傾向を分析中...",
    },
    "run_safe_sql": {
        "vi": "Đang chạy phân tích chuyên sâu trên sổ giao dịch...",
        "en": "Running deep read-only ledger analysis...",
        "ja": "詳細なデータ分析を実行中...",
    },
    "propose_action": {
        "vi": "Đang chuẩn bị thẻ xác nhận...",
        "en": "Preparing confirmation card...",
        "ja": "確認カードを作成中...",
    },
}


class CopilotV2State(TypedDict, total=False):
    user_id: str
    thread_id: str | None
    question: str
    sanitized_question: str
    framed_question: str
    history: list[dict[str, Any]]
    working_memory: dict[str, Any]
    exclude_entity_request: dict[str, Any] | None
    as_of_date: str
    timezone: str
    temporal_anchor: dict[str, Any]
    user_accounts_context: list[dict[str, Any]]
    category_slugs: list[str]
    base_currency: str
    locale: AgentLocale
    # ReAct loop state
    messages: list[dict[str, Any]]
    step_count: int
    max_steps: int
    escalated_to_pro: bool
    escalate_next_step: bool
    consecutive_failures: int
    terminal_synthesis_used: bool
    model_tiers_used: list[str]
    seen_tool_signatures: list[str]
    pending_tool_calls: list[dict[str, Any]]
    executed_tools: list[dict[str, Any]]
    grounded_observations: list[dict[str, Any]]
    # Outputs
    draft_answer: str
    answer: str
    intent: AgentIntent
    tool_badge: ToolBadge
    selected_tool: str | None
    tool_result: dict[str, Any] | None
    action_proposal: dict[str, Any] | None
    entity_evidence: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    table_columns: list[str]
    table_rows: list[dict[str, Any]]
    table_schema: list[dict[str, Any]]
    sql_query: str | None
    sql_attempts: int
    sql_validation_log: list[dict[str, Any]]
    updated_working_memory: dict[str, Any]
    execution_path: list[str]
    trace_id: str
    started_at_perf: float
    total_llm_cost_usd: str
    langfuse_metadata: dict[str, Any]
    error: str | None


def _canonical_tool_sig(name: str, args: dict[str, Any]) -> str:
    return f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"


def _parse_opt_date(val: Any) -> date | None:
    if not val:
        return None
    try:
        return date.fromisoformat(str(val).strip()[:10])
    except ValueError:
        return None


def _parse_opt_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        d = Decimal(str(val).replace(",", "").strip())
        return d if d.is_finite() else None
    except Exception:
        return None


def _build_entity_evidence(
    *,
    query_results: list[tuple[dict[str, Any], dict[str, Any]]],
    resolve_results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build transparent consumer-calm `EntityEvidenceGroup` items from executed tools."""
    reason_by_raw: dict[str, str] = {}
    label_by_raw: dict[str, tuple[str, str | None]] = {}
    for res in resolve_results:
        for cl in res.get("clusters") or []:
            c_label = str(cl.get("cluster_label") or "")
            c_brand = cl.get("canonical_brand")
            for mm in cl.get("matched_raw_merchants") or []:
                mr = str(mm.get("merchant_raw") or "")
                if mr:
                    reason_by_raw[mr] = str(mm.get("match_reason") or "ledger_match")
                    if c_label:
                        label_by_raw[mr] = (c_label, c_brand)

    evidence: list[dict[str, Any]] = []
    for args, qr in query_results:
        merchants = qr.get("matched_merchants_breakdown") or []
        if not merchants:
            continue
        # Show evidence whenever entity resolution was used OR multiple raw descriptors were
        # aggregated
        is_entity_scoped = bool(
            args.get("merchant_raw_in")
            or args.get("canonical_brands")
            or args.get("merchant_contains")
            or args.get("merchant_or_account")
            or len(merchants) >= 2
        )
        if not is_entity_scoped:
            continue

        # Determine clean cluster label
        brands = [str(m["canonical_brand"]) for m in merchants if m.get("canonical_brand")]
        unique_brands = list(dict.fromkeys(brands))
        first_raw = str(merchants[0].get("merchant_raw") or "")
        if len(unique_brands) == 1:
            ev_brand: str | None = unique_brands[0]
            ev_label = unique_brands[0]
        elif first_raw in label_by_raw:
            ev_label, ev_brand = label_by_raw[first_raw]
        elif args.get("merchant_or_account"):
            ev_label = str(args["merchant_or_account"])
            ev_brand = unique_brands[0] if unique_brands else ev_label
        elif args.get("category_slugs"):
            ev_label = _localize_category(str(args["category_slugs"][0]), "vi")
            ev_brand = None
        else:
            ev_label = first_raw
            ev_brand = unique_brands[0] if unique_brands else None

        sources: list[dict[str, Any]] = []
        for m in merchants[:12]:
            mr = str(m.get("merchant_raw") or "")
            sources.append(
                EntityEvidenceSource(
                    merchant_raw=mr,
                    canonical_brand=m.get("canonical_brand"),
                    tx_count=int(m.get("tx_count") or 0),
                    subtotal_base=str(m.get("subtotal_base") or "0"),
                    subtotal_original=str(m.get("subtotal_original") or "0"),
                    currency=str(m.get("currency") or qr.get("base_currency") or "JPY"),
                    subtotal_formatted=str(m.get("subtotal_formatted") or ""),
                    match_reason=reason_by_raw.get(mr, "ledger_match"),
                ).model_dump(mode="json")
            )

        evidence.append(
            EntityEvidenceGroup(
                cluster_label=ev_label,
                canonical_brand=ev_brand,
                total_amount_base=str(qr.get("total_amount_base") or "0"),
                total_amount_formatted=str(qr.get("total_amount_base_formatted") or "¥0"),
                total_count=int(qr.get("total_count") or 0),
                currency=str(qr.get("base_currency") or "JPY"),
                start_date=qr.get("start_date"),
                end_date=qr.get("end_date"),
                tx_types=list(qr.get("tx_types_applied") or []),
                sources=sources,
            ).model_dump(mode="json")
        )

    return evidence[:4]


def _update_working_memory_deterministic(
    *,
    previous: dict[str, Any],
    executed_tools: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically update structured thread `working_memory_json` ($0, 0ms)."""
    prev_turn = int(previous.get("turn_index") or 0)
    wm: dict[str, Any] = {
        "version": 1,
        "turn_index": prev_turn + 1,
        "active_entities": list(previous.get("active_entities") or []),
        "last_query_spec": dict(previous.get("last_query_spec") or {}),
        "recent_tx_ids": list(previous.get("recent_tx_ids") or []),
        "pending_clarification": None,
    }

    resolved_entities_this_turn: list[dict[str, Any]] = []
    last_ql_args: dict[str, Any] | None = None
    last_ql_res: dict[str, Any] | None = None
    recent_txs: list[dict[str, Any]] = []

    for entry in executed_tools:
        t_name = entry.get("tool_name")
        args = entry.get("args") or {}
        res = entry.get("result") or {}
        if not isinstance(res, dict):
            continue

        if t_name == "resolve_entities":
            for cl in res.get("clusters") or []:
                raw_list = [
                    str(mm.get("merchant_raw"))
                    for mm in (cl.get("matched_raw_merchants") or [])
                    if mm.get("merchant_raw")
                ]
                if raw_list:
                    resolved_entities_this_turn.append(
                        {
                            "canonical_brand": cl.get("canonical_brand"),
                            "display_label": cl.get("cluster_label"),
                            "matched_raw_merchants": raw_list[:15],
                        }
                    )
        elif t_name == "query_ledger":
            last_ql_args = args
            last_ql_res = res
            for it in (res.get("sample_items") or [])[:5]:
                if isinstance(it, dict) and it.get("id"):
                    recent_txs.append(
                        {
                            "id": str(it["id"]),
                            "date": it.get("occurred_date"),
                            "merchant": it.get("merchant"),
                            "amount": str(it.get("amount_original")),
                            "currency": it.get("currency_original"),
                        }
                    )

    if resolved_entities_this_turn:
        wm["active_entities"] = resolved_entities_this_turn[:5]
    elif last_ql_res is not None:
        # If query_ledger ran on a completely new category/topic without entity filters, clear stale
        # entities
        has_entity_filter = bool(
            (last_ql_args or {}).get("merchant_raw_in")
            or (last_ql_args or {}).get("canonical_brands")
            or (last_ql_args or {}).get("merchant_contains")
            or (last_ql_args or {}).get("merchant_or_account")
        )
        if not has_entity_filter:
            wm["active_entities"] = []
        else:
            merchants = [
                str(m.get("merchant_raw"))
                for m in (last_ql_res.get("matched_merchants_breakdown") or [])
                if m.get("merchant_raw")
            ]
            if merchants:
                brands = [
                    str(m["canonical_brand"])
                    for m in (last_ql_res.get("matched_merchants_breakdown") or [])
                    if m.get("canonical_brand")
                ]
                wm["active_entities"] = [
                    {
                        "canonical_brand": brands[0] if brands else None,
                        "display_label": brands[0] if brands else merchants[0],
                        "matched_raw_merchants": merchants[:15],
                    }
                ]

    if last_ql_args is not None and last_ql_res is not None:
        wm["last_query_spec"] = {
            "start_date": last_ql_res.get("start_date"),
            "end_date": last_ql_res.get("end_date"),
            "tx_types": list(last_ql_res.get("tx_types_applied") or ["expense"]),
            "category_slugs": list(last_ql_args.get("category_slugs") or []),
            "account_names": list(last_ql_args.get("account_names_or_ids") or []),
            "group_by": last_ql_res.get("group_by", "none"),
            "include_trip_accounts": bool(last_ql_args.get("include_trip_accounts", False)),
        }

    if recent_txs:
        wm["recent_tx_ids"] = recent_txs[:5]

    return wm


def _build_compact_observations_digest(
    executed_tools: list[dict[str, Any]],
    action_proposal: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Flatten executed tool outputs into clean JSON for synthesis & guard recovery."""
    digest: list[dict[str, Any]] = []
    for idx, entry in enumerate(executed_tools, start=1):
        t_name = str(entry.get("tool_name") or "")
        res = entry.get("result") or {}
        if not isinstance(res, dict):
            continue
        if t_name == "query_ledger":
            digest.append(
                {
                    "obs_index": idx,
                    "tool": "query_ledger",
                    "args": entry.get("args") or {},
                    "total_count": res.get("total_count", 0),
                    "total_amount_base": res.get("total_amount_base"),
                    "total_amount_base_formatted": res.get("total_amount_base_formatted"),
                    "total_by_currency_formatted": res.get("total_by_currency_formatted") or {},
                    "days_in_range": res.get("days_in_range"),
                    "daily_average_formatted": res.get("daily_average_formatted"),
                    "avg_per_tx_formatted": res.get("avg_per_tx_formatted"),
                    "formatted_hints": res.get("formatted_hints") or {},
                    "buckets": (res.get("buckets") or [])[:20],
                    "matched_merchants_breakdown": (res.get("matched_merchants_breakdown") or [])[
                        :12
                    ],
                }
            )
        elif t_name == "compute_metrics":
            verified = res.get("verified_metrics") or []
            if verified:
                digest.append(
                    {
                        "obs_index": idx,
                        "tool": "compute_metrics",
                        "verified_metrics": verified,
                        "formatted_hints": res.get("formatted_hints") or {},
                    }
                )
        elif t_name == "run_safe_sql" and res.get("success"):
            digest.append(
                {
                    "obs_index": idx,
                    "tool": "run_safe_sql",
                    "title": (entry.get("args") or {}).get("title"),
                    "row_count": res.get("row_count", 0),
                    "truncated": bool(res.get("truncated", False)),
                    "column_totals": res.get("column_totals") or {},
                    "formatted_hints": res.get("formatted_hints") or {},
                    "rows": (res.get("display_rows") or res.get("rows") or [])[:25],
                }
            )
        elif t_name == "get_cashflow_snapshot":
            digest.append(
                {
                    "obs_index": idx,
                    "tool": "get_cashflow_snapshot",
                    "formatted_hints": res.get("formatted_hints") or {},
                    "safe_to_spend": res.get("safe_to_spend") or {},
                }
            )
        elif t_name == "analyze_patterns":
            digest.append({"obs_index": idx, "tool": "analyze_patterns", "result": res})
        elif t_name == "resolve_entities":
            digest.append(
                {
                    "obs_index": idx,
                    "tool": "resolve_entities",
                    "query": res.get("query"),
                    "resolved_canonical_brands": res.get("resolved_canonical_brands") or [],
                    "clusters": (res.get("clusters") or [])[:6],
                }
            )
    payload: dict[str, Any] = {"observations": digest}
    if action_proposal:
        payload["action_proposal"] = {
            "action_type": action_proposal.get("action_type"),
            "title": action_proposal.get("title"),
            "summary": action_proposal.get("summary"),
            "preview": action_proposal.get("preview") or {},
        }
    return payload


def _serialize_observations_keeping_latest(
    digest: dict[str, Any],
    *,
    max_chars: int = 12000,
) -> str:
    """Serialize `OBSERVATIONS_JSON` within `max_chars`, keeping the newest observations."""
    full = json.dumps(digest, ensure_ascii=False)
    if len(full) <= max_chars:
        return full

    obs_list = list(digest.get("observations") or [])
    base_envelope: dict[str, Any] = {}
    if "action_proposal" in digest:
        base_envelope["action_proposal"] = digest["action_proposal"]

    # Keep observations from the END backwards so the latest SQL / compute_metrics results are NEVER
    # cut off
    kept_rev: list[dict[str, Any]] = []
    omitted_count = 0
    for item in reversed(obs_list):
        candidate_list = list(reversed([*kept_rev, item]))
        candidate_payload: dict[str, Any] = {
            **base_envelope,
            "observations": candidate_list,
        }
        if omitted_count > 0:
            candidate_payload["omitted_earlier_observations"] = omitted_count
        if len(json.dumps(candidate_payload, ensure_ascii=False)) <= max_chars:
            kept_rev.append(item)
            continue

        # If this is the very newest observation (kept_rev is empty), shrink its list fields cleanly
        if not kept_rev:
            trimmed = dict(item)
            for list_field in ("rows", "buckets", "matched_merchants_breakdown", "clusters"):
                if isinstance(trimmed.get(list_field), list) and len(trimmed[list_field]) > 6:
                    trimmed[list_field] = trimmed[list_field][:6]
                    trimmed[f"{list_field}_trimmed"] = True
            kept_rev.append(trimmed)
        else:
            omitted_count += 1

    final_payload: dict[str, Any] = {
        **base_envelope,
        "observations": list(reversed(kept_rev)),
    }
    if omitted_count > 0:
        final_payload["omitted_earlier_observations"] = omitted_count
    serialized = json.dumps(final_payload, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    # Extreme fallback: preserve newest item's summary fields (hints/totals/metrics) intact
    if kept_rev:
        newest = dict(kept_rev[0])
        for list_field in ("rows", "buckets", "matched_merchants_breakdown", "clusters"):
            if isinstance(newest.get(list_field), list):
                newest[list_field] = newest[list_field][:3]
        minimal = {**base_envelope, "observations": [newest]}
        return json.dumps(minimal, ensure_ascii=False)[:max_chars]
    return serialized[:max_chars]


def _build_v2_deterministic_fallback(
    *,
    locale: AgentLocale,
    base_ccy: str,
    executed_tools: list[dict[str, Any]],
    action_proposal: dict[str, Any] | None,
    sql_rows: list[dict[str, Any]],
    error: str | None,
) -> str:
    """Recency-aware localized fallback strictly citing deterministic tool values (ADR-002 v2.1)."""
    if action_proposal:
        prev = action_proposal.get("preview") or {}
        title = str(action_proposal.get("title") or prev.get("title") or "")
        summary = str(action_proposal.get("summary") or prev.get("summary") or "")
        if locale == "vi":
            return (
                f"Mình đã chuẩn bị thẻ xác nhận: **{title}**.\n"
                f"- {summary}\n"
                "Chưa có thay đổi nào được lưu — bạn bấm **Xác nhận** bên dưới để thực hiện nhé."
            )
        if locale == "ja":
            return (
                f"確認カードを作成しました：**{title}**。\n- {summary}\n"
                "下の**確認**ボタンを押すまでデータは変更されません。"
            )
        return (
            f"I prepared an action card for **{title}**.\n- {summary}\n"
            "Nothing has been saved yet — tap **Confirm** below to apply."
        )

    # Collect verified derived metrics from `compute_metrics` to always include in fallback
    metric_lines: list[str] = []
    for entry in executed_tools:
        if entry.get("tool_name") == "compute_metrics" and isinstance(entry.get("result"), dict):
            for m in entry["result"].get("verified_metrics") or []:
                lbl = str(m.get("label") or m.get("name") or "")
                fmt = str(m.get("formatted") or m.get("value") or "")
                if lbl and fmt:
                    metric_lines.append(f"- {lbl}: **{fmt}**")

    # Find the most recent successful non-empty analytical data tool (SQL vs query_ledger vs
    # snapshot)
    latest_data_kind: str | None = None
    latest_sql_entry: dict[str, Any] | None = None
    non_empty_ql: list[dict[str, Any]] = []
    all_ql: list[dict[str, Any]] = []
    latest_snap: dict[str, Any] | None = None

    for entry in executed_tools:
        t_name = str(entry.get("tool_name") or "")
        res = entry.get("result")
        if not isinstance(res, dict):
            continue
        if t_name == "run_safe_sql" and res.get("success") and int(res.get("row_count") or 0) > 0:
            latest_data_kind = "run_safe_sql"
            latest_sql_entry = res
        elif t_name == "query_ledger":
            all_ql.append(entry)
            if int(res.get("total_count") or 0) > 0:
                latest_data_kind = "query_ledger"
                non_empty_ql.append(entry)
        elif t_name == "get_cashflow_snapshot" and isinstance(res.get("safe_to_spend"), dict):
            latest_data_kind = "get_cashflow_snapshot"
            latest_snap = res

    # Priority 1 (Recency-aware): If latest successful data tool was SQL, honor SQL instead of stale
    # QL!
    if latest_data_kind == "run_safe_sql" and latest_sql_entry is not None:
        rows_to_show = list(
            latest_sql_entry.get("display_rows") or latest_sql_entry.get("rows") or sql_rows
        )
        lines = [f"- {_format_sql_row_preview(r, base_ccy, locale)}" for r in rows_to_show[:8]]
        col_totals_fmt = (latest_sql_entry.get("formatted_hints") or {}).get(
            "column_totals_fmt"
        ) or {}
        if col_totals_fmt:
            tot_summary = ", ".join(f"{k}: **{v}**" for k, v in col_totals_fmt.items())
            lines.append(
                f"- Tổng cộng: {tot_summary}" if locale == "vi" else f"- Total: {tot_summary}"
            )
        lines.extend(metric_lines)
        header = (
            f"Kết quả phân tích sổ giao dịch ({len(rows_to_show)} dòng):"
            if locale == "vi"
            else f"Ledger analysis results ({len(rows_to_show)} row(s)):"
        )
        return header + "\n" + "\n".join(lines)

    if latest_data_kind == "query_ledger" and non_empty_ql:
        parts: list[str] = []
        for entry in non_empty_ql:
            res = entry["result"]
            cnt = int(res.get("total_count") or 0)
            tot = str(res.get("total_amount_base_formatted") or format_money_prose("0", base_ccy))
            by_ccy = res.get("total_by_currency_formatted") or {}
            if len(by_ccy) == 1:
                only_c, only_v = next(iter(by_ccy.items()))
                if only_c != base_ccy:
                    tot = str(only_v)
            daily_fmt = res.get("daily_average_formatted")
            days_in_range = res.get("days_in_range")
            if locale == "vi":
                line = f"Tổng cộng **{tot}** qua **{cnt} giao dịch**"
                if daily_fmt and days_in_range:
                    line += f" (trung bình **{daily_fmt}/ngày** trong {days_in_range} ngày)"
                parts.append(line + ".")
            elif locale == "ja":
                line = f"合計 **{tot}**（{cnt}件）"
                if daily_fmt and days_in_range:
                    line += f"・1日平均 **{daily_fmt}**（{days_in_range}日間）"
                parts.append(line + "です。")
            else:
                line = f"Total **{tot}** across **{cnt} transaction(s)**"
                if daily_fmt and days_in_range:
                    line += f" (daily average **{daily_fmt}/day** over {days_in_range} days)"
                parts.append(line + ".")
            for b in (res.get("buckets") or [])[:7]:
                parts.append(f"- {b['label']}: {b['amount_formatted']} ({b['tx_count']})")
        parts.extend(metric_lines)
        return "\n".join(parts)

    if latest_snap is not None and isinstance(latest_snap.get("safe_to_spend"), dict):
        sts = latest_snap["safe_to_spend"]
        daily = format_money_prose(sts.get("safe_to_spend_daily", "0"), base_ccy)
        tot = format_money_prose(sts.get("safe_to_spend_total", "0"), base_ccy)
        days = sts.get("days_remaining", 1)
        if locale == "vi":
            return (
                f"Hôm nay bạn có thể tiêu an toàn {daily}/ngày (tổng còn {tot} cho {days} ngày còn "
                "lại)."
            )
        return f"You can safely spend {daily}/day ({tot} left for the remaining {days} days)."

    if metric_lines:
        hdr = "Các chỉ số đã tính:" if locale == "vi" else "Calculated metrics:"
        return hdr + "\n" + "\n".join(metric_lines)

    if sql_rows:
        lines = [f"- {_format_sql_row_preview(r, base_ccy, locale)}" for r in sql_rows[:8]]
        if locale == "vi":
            return (
                f"Mình đã kiểm tra sổ giao dịch và tìm thấy {len(sql_rows)} kết quả:\n"
                + "\n".join(lines)
            )
        return f"Found {len(sql_rows)} result(s) in your ledger:\n" + "\n".join(lines)

    if all_ql:
        if locale == "vi":
            return "Tổng cộng **¥0** (0 giao dịch khớp với tiêu chí bạn hỏi)."
        if locale == "ja":
            return "該当する取引は見つかりませんでした（合計 ¥0）。"
        return "Total **¥0** (0 matching transactions found)."

    if error:
        if locale == "vi":
            return (
                "Mình chưa thể hoàn tất truy vấn này lúc này. Bạn thử diễn đạt cụ thể hơn giúp "
                "mình nhé."
            )
        return (
            "I couldn't complete that request right now. Please try rephrasing with more details."
        )

    if locale == "vi":
        return "Mình không tìm thấy giao dịch nào khớp với tiêu chí bạn hỏi."
    if locale == "ja":
        return "該当する取引は見つかりませんでした。"
    return "No matching transactions were found for your query."


class FinancialAgentV2:
    """Copilot v2 Bounded ReAct Orchestrator with Native Tool Calling & Hybrid Entity Layer."""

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
        self._ledger_query = DeterministicLedgerQueryTool(db=self._db, fx_service=self._fx)
        self._entity_resolver = MerchantEntityResolver(
            db=self._db, gateway=self._gateway, settings=self._settings
        )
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
        builder: StateGraph[CopilotV2State] = StateGraph(CopilotV2State)
        builder.add_node("prepare_node", self._prepare_node)
        builder.add_node("agent_step_node", self._agent_step_node)
        builder.add_node("tool_executor_node", self._tool_executor_node)
        builder.add_node("terminal_synthesis_node", self._terminal_synthesis_node)
        builder.add_node("guard_and_finalize_node", self._guard_and_finalize_node)

        builder.add_edge(START, "prepare_node")
        builder.add_edge("prepare_node", "agent_step_node")
        builder.add_conditional_edges(
            "agent_step_node",
            self._route_after_agent_step,
            {
                "tool_executor_node": "tool_executor_node",
                "guard_and_finalize_node": "guard_and_finalize_node",
            },
        )
        builder.add_conditional_edges(
            "tool_executor_node",
            self._route_after_tool_executor,
            {
                "agent_step_node": "agent_step_node",
                "terminal_synthesis_node": "terminal_synthesis_node",
            },
        )
        builder.add_edge("terminal_synthesis_node", "guard_and_finalize_node")
        builder.add_edge("guard_and_finalize_node", END)
        return builder.compile()

    def _route_after_agent_step(self, state: CopilotV2State) -> str:
        pending = state.get("pending_tool_calls") or []
        if pending:
            return "tool_executor_node"
        return "guard_and_finalize_node"

    def _route_after_tool_executor(self, state: CopilotV2State) -> str:
        step = int(state.get("step_count", 0))
        max_steps = int(state.get("max_steps", self._settings.copilot_v2_max_steps))
        if step >= max_steps:
            return "terminal_synthesis_node"
        return "agent_step_node"

    async def _prepare_node(self, state: CopilotV2State) -> CopilotV2State:
        path = [*state.get("execution_path", []), "prepare_node"]
        question = state["question"]
        locale = state.get("locale") or detect_locale(question)

        # Tier 0 Local Privacy Gate: scrub current message + recent history
        gate_res = self._privacy_gate.process_text(question, context_label="copilot_v2_question")
        sanitized_q = gate_res.sanitized_body_text
        framed_q = gate_res.framed_body_text

        scrubbed_history: list[dict[str, str]] = []
        for turn in (state.get("history") or [])[-8:]:
            role = str(turn.get("role") or "user")
            raw_c = str(turn.get("content") or "")
            clean_c = self._privacy_gate.process_text(
                raw_c, context_label="copilot_v2_history"
            ).sanitized_body_text[:450]
            scrubbed_history.append({"role": role, "content": clean_c})

        context_payload = {
            "locale": locale,
            "temporal_anchor": state.get("temporal_anchor") or {},
            "accounts": state.get("user_accounts_context") or [],
            "category_slugs": state.get("category_slugs") or [],
            "working_memory": state.get("working_memory") or {},
            "recent_history": scrubbed_history,
        }

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _COPILOT_V2_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"CONTEXT_JSON:\n{json.dumps(context_payload, ensure_ascii=False)}\n\n"
                    f"CURRENT_USER_MESSAGE:\n{framed_q}"
                ),
            },
        ]

        # Fast structured handling for 1-tap "Không thuộc nhóm này" UI exclusion trigger
        excl_req = state.get("exclude_entity_request")
        if (
            isinstance(excl_req, dict)
            and excl_req.get("merchant_raw")
            and excl_req.get("exclude_from_brand")
        ):
            tc_args = {
                "action_type": "teach_merchant_rule",
                "merchant_raw": str(excl_req["merchant_raw"]),
                "exclude_from_brand": str(excl_req["exclude_from_brand"]),
                "apply_to_existing": True,
            }
            tc_id = "ui_exclude_1tap"
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {
                                "name": "propose_action",
                                "arguments": json.dumps(tc_args, ensure_ascii=False),
                            },
                        }
                    ],
                }
            )
            return {
                "sanitized_question": sanitized_q,
                "framed_question": framed_q,
                "locale": locale,
                "messages": messages,
                "pending_tool_calls": [
                    {"id": tc_id, "name": "propose_action", "arguments": tc_args}
                ],
                "execution_path": path,
            }

        return {
            "sanitized_question": sanitized_q,
            "framed_question": framed_q,
            "locale": locale,
            "messages": messages,
            "pending_tool_calls": [],
            "execution_path": path,
        }

    async def _agent_step_node(self, state: CopilotV2State) -> CopilotV2State:
        # If prepare_node queued a deterministic 1-tap UI exclusion tool call, dispatch straight to
        # executor
        if state.get("pending_tool_calls") and int(state.get("step_count", 0)) == 0:
            return {
                "step_count": 1,
                "execution_path": [*state.get("execution_path", []), "agent_step#1_ui_exclude"],
            }

        step = int(state.get("step_count", 0)) + 1
        use_pro = bool(state.get("escalate_next_step", False))
        tier = ModelTier.TIER_2_REASONING if use_pro else ModelTier.TIER_1_MULTIMODAL
        path = [*state.get("execution_path", []), f"agent_step#{step}({tier.value})"]
        tiers_used = [*state.get("model_tiers_used", []), tier.value]

        messages = list(state.get("messages") or [])

        try:
            llm_res = await self._gateway.complete(
                messages=messages,
                tier=tier,
                tools=COPILOT_V2_TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0.0,
                span_name=f"copilot_v2_react_step_{step}",
                metadata={
                    "task": "copilot_v2_react_step",
                    "step": step,
                    "locale": state.get("locale", "vi"),
                    "sanitized_question": state.get("sanitized_question", ""),
                    "temporal_anchor": state.get("temporal_anchor") or {},
                    "working_memory": state.get("working_memory") or {},
                    "escalated_to_pro": use_pro,
                },
            )
        except Exception as exc:
            logger.warning("Copilot v2 agent step %d failed (%s)", step, exc)
            return {
                "step_count": step,
                "escalate_next_step": False,
                "model_tiers_used": tiers_used,
                "pending_tool_calls": [],
                "draft_answer": "",
                "error": f"Agent step error: {exc}",
                "execution_path": path,
            }

        prev_cost = Decimal(str(state.get("total_llm_cost_usd") or "0"))
        new_cost = str((prev_cost + llm_res.usage.estimated_cost_usd).quantize(Decimal("0.000001")))

        if llm_res.tool_calls:
            tc_dicts: list[dict[str, Any]] = []
            openai_tcs: list[dict[str, Any]] = []
            for tc in llm_res.tool_calls[:4]:
                parsed_args = tc.parse_arguments()
                tc_dicts.append(
                    {
                        "id": tc.id,
                        "name": tc.name,
                        "arguments": parsed_args,
                    }
                )
                openai_tcs.append(
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(parsed_args, ensure_ascii=False),
                        },
                    }
                )
            messages.append(
                {
                    "role": "assistant",
                    "content": llm_res.content or "",
                    "tool_calls": openai_tcs,
                }
            )
            return {
                "messages": messages,
                "step_count": step,
                "escalate_next_step": False,
                "model_tiers_used": tiers_used,
                "pending_tool_calls": tc_dicts,
                "total_llm_cost_usd": new_cost,
                "execution_path": path,
            }

        # Model produced final prose response
        return {
            "messages": messages,
            "step_count": step,
            "escalate_next_step": False,
            "model_tiers_used": tiers_used,
            "pending_tool_calls": [],
            "draft_answer": (llm_res.content or "").strip(),
            "total_llm_cost_usd": new_cost,
            "execution_path": path,
        }

    async def _terminal_synthesis_node(self, state: CopilotV2State) -> CopilotV2State:
        """Provider-safe final synthesis at `max_steps` (Flash, zero tool_calls roles)."""
        locale: AgentLocale = state.get("locale") or "vi"
        tier = ModelTier.TIER_1_MULTIMODAL
        path = [*state.get("execution_path", []), f"terminal_synthesis({tier.value})"]
        tiers_used = [*state.get("model_tiers_used", []), tier.value]

        digest = _build_compact_observations_digest(
            list(state.get("executed_tools") or []),
            action_proposal=state.get("action_proposal"),
        )
        synth_messages = [
            {
                "role": "system",
                "content": (
                    "You are AnFlow Copilot v2.1. Write a clear, concise final answer in "
                    f"locale='{locale}' "
                    "using ONLY exact numbers present in `OBSERVATIONS_JSON` (`formatted_hints`, "
                    "`verified_metrics`, `column_totals`, `daily_average_formatted`, `rows`). "
                    "Do ZERO arithmetic in your head. Prefer the most recent successful "
                    "observation "
                    "(e.g. a successful SQL query or compute_metrics output over an earlier "
                    "partial query). "
                    "Format JPY/VND cleanly as integers and use calm Markdown."
                ),
            },
            {
                "role": "user",
                "content": (
                    "USER_QUESTION:\n"
                    f"{state.get('framed_question') or state.get('sanitized_question') or ''}\n\n"
                    "OBSERVATIONS_JSON:\n"
                    f"{_serialize_observations_keeping_latest(digest, max_chars=14000)}"
                ),
            },
        ]
        try:
            llm_res = await self._gateway.complete(
                messages=synth_messages,
                tier=tier,
                tools=None,
                temperature=0.1,
                span_name="copilot_v2_terminal_synthesis",
                metadata={
                    "task": "copilot_v2_terminal_synthesis",
                    "locale": locale,
                    "sanitized_question": state.get("sanitized_question", ""),
                },
            )
            prev_cost = Decimal(str(state.get("total_llm_cost_usd") or "0"))
            new_cost = str(
                (prev_cost + llm_res.usage.estimated_cost_usd).quantize(Decimal("0.000001"))
            )
            return {
                "draft_answer": (llm_res.content or "").strip(),
                "terminal_synthesis_used": True,
                "model_tiers_used": tiers_used,
                "total_llm_cost_usd": new_cost,
                "execution_path": path,
            }
        except Exception as exc:
            logger.warning("Copilot v2 terminal synthesis failed (%s)", exc)
            return {
                "draft_answer": "",
                "terminal_synthesis_used": True,
                "model_tiers_used": tiers_used,
                "error": f"Terminal synthesis error: {exc}",
                "execution_path": path,
            }

    async def _run_single_tool(
        self,
        *,
        state: CopilotV2State,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute one Copilot v2 tool under strict readonly RLS or HITL Propose."""
        uid = uuid.UUID(state["user_id"])
        as_of = date.fromisoformat(state["as_of_date"])
        locale: AgentLocale = state.get("locale") or "vi"
        base_ccy = state["base_currency"]

        try:
            if tool_name == "resolve_entities":
                res = await self._entity_resolver.resolve_entities(
                    user_id=uid,
                    query=str(args.get("query") or ""),
                    query_variants=[str(v) for v in (args.get("query_variants") or [])],
                    category_hint=str(args["category_hint"]) if args.get("category_hint") else None,
                    tx_types=[str(t) for t in (args.get("tx_types") or [])] or None,
                    include_trip_accounts=bool(args.get("include_trip_accounts", True)),
                )
                dumped = res.model_dump(mode="json")
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "args": args,
                    "result": dumped,
                    "empty_or_failed": res.total_matched_tx_count == 0
                    and not res.matched_accounts
                    and not res.matched_category_slugs,
                }

            if tool_name == "query_ledger":
                valid_gb = {
                    "none",
                    "month",
                    "week",
                    "day",
                    "day_of_week",
                    "hour_block",
                    "category",
                    "canonical_brand",
                    "merchant_raw",
                    "account",
                    "tx_type",
                    "currency",
                }
                raw_gb = str(args.get("group_by") or "none")
                gb: LedgerGroupBy = cast(LedgerGroupBy, raw_gb if raw_gb in valid_gb else "none")
                ccy_mode: Literal["base", "original"] = (
                    "original" if str(args.get("currency_mode")) == "original" else "base"
                )
                inc_trip = (
                    bool(args["include_trip_accounts"])
                    if "include_trip_accounts" in args and args["include_trip_accounts"] is not None
                    else None
                )
                ql_res: LedgerQueryResult = await self._ledger_query.query_ledger(
                    user_id=uid,
                    start_date=_parse_opt_date(args.get("start_date")),
                    end_date=_parse_opt_date(args.get("end_date")),
                    tx_types=[str(t) for t in (args.get("tx_types") or [])] or None,
                    canonical_brands=[str(b) for b in (args.get("canonical_brands") or [])] or None,
                    merchant_raw_in=[str(m) for m in (args.get("merchant_raw_in") or [])] or None,
                    merchant_contains=str(args["merchant_contains"])
                    if args.get("merchant_contains")
                    else None,
                    merchant_or_account=str(args["merchant_or_account"])
                    if args.get("merchant_or_account")
                    else None,
                    category_slugs=[str(c) for c in (args.get("category_slugs") or [])] or None,
                    account_names_or_ids=[str(a) for a in (args.get("account_names_or_ids") or [])]
                    or None,
                    currency=str(args["currency"]) if args.get("currency") else None,
                    min_amount=_parse_opt_decimal(args.get("min_amount")),
                    max_amount=_parse_opt_decimal(args.get("max_amount")),
                    include_trip_accounts=inc_trip,
                    dedup_transfer_pairs=bool(args.get("dedup_transfer_pairs", True)),
                    group_by=gb,
                    currency_mode=ccy_mode,
                    include_sample_items=int(args.get("include_sample_items", 8) or 8),
                    as_of_date=as_of,
                )
                dumped = ql_res.model_dump(mode="json")
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "args": args,
                    "result": dumped,
                    "empty_or_failed": ql_res.total_count == 0,
                }

            if tool_name == "compute_metrics":
                raw_ops = args.get("operations")
                ops_list = raw_ops if isinstance(raw_ops, list) else []
                grounded_sources = {
                    "grounded_observations": state.get("grounded_observations") or [],
                    "working_memory": state.get("working_memory") or {},
                    "temporal_anchor": state.get("temporal_anchor") or {},
                }
                calc_out = execute_compute_metrics(
                    operations=ops_list,
                    grounded_sources=grounded_sources,
                    sanitized_question=state.get("sanitized_question"),
                    base_currency=base_ccy,
                )
                return {
                    "ok": len(calc_out.verified_metrics) > 0,
                    "tool_name": tool_name,
                    "args": args,
                    "result": calc_out.to_tool_observation(),
                    "grounded_payload": calc_out.to_grounded_payload(),
                    "empty_or_failed": len(calc_out.verified_metrics) == 0,
                }

            if tool_name == "get_cashflow_snapshot":
                target_d = _parse_opt_date(args.get("as_of_date")) or as_of
                sts = await self._tools.calculate_safe_to_spend(user_id=uid, as_of_date=target_d)
                sts_dump = sts.model_dump(mode="json")
                hints = {
                    f"{k}_fmt": format_money_prose(sts_dump[k], base_ccy)
                    for k in (
                        "safe_to_spend_total",
                        "safe_to_spend_daily",
                        "safe_to_spend_weekly",
                        "liquid_balance_base",
                        "upcoming_obligations_base",
                        "monthly_savings_target_base",
                        "monthly_income_base",
                        "cycle_variable_spent_base",
                    )
                    if k in sts_dump and sts_dump[k] is not None
                }
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "args": args,
                    "result": {
                        "safe_to_spend": sts_dump,
                        "formatted_hints": hints,
                    },
                    "empty_or_failed": False,
                }

            if tool_name == "analyze_patterns":
                mode = str(args.get("mode") or "subscriptions")
                if mode == "anomalies":
                    anom = await self._tools.detect_spending_anomalies(
                        user_id=uid,
                        period_days=int(args.get("period_days", 30) or 30),
                        baseline_days=int(args.get("baseline_days", 90) or 90),
                        as_of_date=as_of,
                        include_trip_accounts=bool(args.get("include_trip_accounts", False)),
                    )
                    dumped = anom.model_dump(mode="json")
                    return {
                        "ok": True,
                        "tool_name": tool_name,
                        "args": args,
                        "result": dumped,
                        "empty_or_failed": False,
                    }
                subs = await self._tools.detect_recurring_subscriptions(
                    user_id=uid,
                    lookback_days=int(args.get("lookback_days", 120) or 120),
                    as_of_date=as_of,
                )
                dumped = subs.model_dump(mode="json")
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "args": args,
                    "result": dumped,
                    "empty_or_failed": False,
                }

            if tool_name == "run_safe_sql":
                raw_sql = str(args.get("sql") or args.get("sql_override") or "").strip()
                if not raw_sql:
                    return {
                        "ok": False,
                        "tool_name": tool_name,
                        "args": args,
                        "result": {
                            "success": False,
                            "error": (
                                "Missing required `sql` parameter. Provide a valid read-only "
                                "PostgreSQL SELECT query."
                            ),
                            "violation_code": "empty_sql",
                            "attempts": 1,
                        },
                        "grounded_payload": None,
                        "empty_or_failed": True,
                        "sql_failed": True,
                    }

                exec_res = await self._safe_sql.execute_sql(
                    user_id=uid,
                    sql=raw_sql,
                    base_currency=base_ccy,
                )
                attempt_num = int(state.get("sql_attempts", 0)) + 1
                val_entry = {
                    "attempt": attempt_num,
                    "sql": exec_res.sql,
                    "success": exec_res.success,
                    "row_count": exec_res.row_count,
                    "tables_referenced": exec_res.tables_referenced,
                    "violation_code": exec_res.violation_code,
                    "error": exec_res.error,
                }
                obs_result: dict[str, Any] = {
                    "success": exec_res.success,
                    "sql": exec_res.sql,
                    "columns": exec_res.columns,
                    "rows": exec_res.rows,
                    "row_count": exec_res.row_count,
                    "truncated": exec_res.truncated,
                    "has_sql_rollup": exec_res.has_sql_rollup,
                    "column_totals": exec_res.column_totals,
                    "formatted_hints": exec_res.formatted_hints,
                    "display_columns": exec_res.display_columns,
                    "display_rows": exec_res.display_rows,
                    "table_schema": exec_res.table_schema,
                    "diagnostic_hint": exec_res.diagnostic_hint,
                    "violation_code": exec_res.violation_code,
                    "error": exec_res.error,
                    "validation_log": [val_entry],
                    "attempts": 1,
                }
                grounded_sql_payload = (
                    {
                        "rows": exec_res.rows,
                        "column_totals": exec_res.column_totals,
                        "formatted_hints": exec_res.formatted_hints,
                    }
                    if exec_res.success
                    else None
                )
                return {
                    "ok": exec_res.success,
                    "tool_name": tool_name,
                    "args": args,
                    "result": obs_result,
                    "grounded_payload": grounded_sql_payload,
                    "empty_or_failed": (not exec_res.success) or exec_res.row_count == 0,
                    "sql_failed": not exec_res.success,
                }

            if tool_name == "propose_action":
                action_intent = ActionIntentPayload.model_validate(args)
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
                                working_memory_json={},
                                created_at=now_utc,
                                updated_at=now_utc,
                            )
                        )
                        await session.flush()

                wm_recent_ids = [
                    str(it["id"])
                    for it in ((state.get("working_memory") or {}).get("recent_tx_ids") or [])
                    if isinstance(it, dict) and it.get("id")
                ]
                outcome = await self._actions.prepare_proposal(
                    user_id=uid,
                    thread_id=thread_uuid,
                    intent=action_intent,
                    as_of_date=as_of,
                    locale=locale,
                    recent_context_tx_ids=wm_recent_ids,
                )
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "args": args,
                    "thread_id": str(thread_uuid),
                    "result": {
                        "proposal": outcome.proposal.model_dump(mode="json")
                        if outcome.proposal
                        else None,
                        "needs_clarification": outcome.needs_clarification,
                        "clarifying_question": outcome.clarifying_question,
                        "candidates": outcome.candidates,
                    },
                    "empty_or_failed": False,
                }

            return {
                "ok": False,
                "tool_name": tool_name,
                "args": args,
                "result": {"error": f"Unknown tool: {tool_name}"},
                "empty_or_failed": True,
            }
        except Exception as exc:
            logger.warning("Copilot v2 tool %s failed: %s", tool_name, exc)
            return {
                "ok": False,
                "tool_name": tool_name,
                "args": args,
                "result": {"error": f"Tool execution error: {exc}"},
                "empty_or_failed": True,
            }

    async def _tool_executor_node(self, state: CopilotV2State) -> CopilotV2State:
        pending = list(state.get("pending_tool_calls") or [])
        seen_sigs = set(state.get("seen_tool_signatures") or [])
        messages = list(state.get("messages") or [])
        executed = list(state.get("executed_tools") or [])
        grounded = list(state.get("grounded_observations") or [])
        path = list(state.get("execution_path") or [])
        escalated = bool(state.get("escalated_to_pro", False))

        to_run: list[tuple[int, dict[str, Any]]] = []
        dup_indices: dict[int, dict[str, Any]] = {}

        for idx, tc in enumerate(pending):
            sig = _canonical_tool_sig(tc["name"], tc.get("arguments") or {})
            if sig in seen_sigs:
                dup_indices[idx] = tc
            else:
                seen_sigs.add(sig)
                to_run.append((idx, tc))

        # Execute unique tool calls in parallel!
        run_outcomes_list = await asyncio.gather(
            *(
                self._run_single_tool(
                    state=state,
                    tool_name=tc["name"],
                    args=dict(tc.get("arguments") or {}),
                )
                for _, tc in to_run
            )
        )
        outcome_by_idx: dict[int, dict[str, Any]] = {
            orig_idx: outcome
            for (orig_idx, _), outcome in zip(to_run, run_outcomes_list, strict=True)
        }

        new_thread_id = state.get("thread_id")
        action_prop = state.get("action_proposal")
        sql_query = state.get("sql_query")
        sql_attempts = int(state.get("sql_attempts", 0))
        sql_val_log = list(state.get("sql_validation_log") or [])
        sql_cols = list(state.get("table_columns") or [])
        sql_rows = list(state.get("table_rows") or [])
        tbl_schema = list(state.get("table_schema") or [])

        had_sql_error = False
        had_dup_blocked = False
        any_non_empty_success = False

        for idx, tc in enumerate(pending):
            t_name = tc["name"]
            tc_id = tc["id"]
            obs_payload: dict[str, Any]
            if idx in dup_indices:
                obs_payload = {
                    "warning": (
                        "Duplicate tool call with identical arguments blocked. "
                        "Use the previous observation or broaden/change your strategy."
                    )
                }
                had_dup_blocked = True
                path.append(f"tool_dup_blocked:{t_name}")
            else:
                outcome = outcome_by_idx[idx]
                obs_payload = outcome["result"]
                executed.append(
                    {
                        "tool_name": t_name,
                        "args": outcome["args"],
                        "result": obs_payload,
                        "ok": outcome["ok"],
                    }
                )
                # Strictly isolate grounded observations (never inject rejected compute_metrics or
                # SQL errors!)
                if "grounded_payload" in outcome:
                    gp = outcome["grounded_payload"]
                    if gp is not None:
                        grounded.append({"tool_name": t_name, "result": gp})
                elif outcome.get("ok"):
                    grounded.append({"tool_name": t_name, "result": obs_payload})

                path.append(f"tool:{t_name}")

                if outcome.get("thread_id"):
                    new_thread_id = outcome["thread_id"]
                if (
                    t_name == "propose_action"
                    and isinstance(obs_payload, dict)
                    and obs_payload.get("proposal")
                ):
                    action_prop = obs_payload["proposal"]
                if t_name == "run_safe_sql" and isinstance(obs_payload, dict):
                    sql_query = obs_payload.get("sql")
                    sql_attempts += int(obs_payload.get("attempts") or 1)
                    sql_val_log.extend(obs_payload.get("validation_log") or [])
                    if obs_payload.get("success"):
                        sql_cols = list(
                            obs_payload.get("display_columns") or obs_payload.get("columns") or []
                        )
                        sql_rows = list(
                            obs_payload.get("display_rows") or obs_payload.get("rows") or []
                        )
                        tbl_schema = list(obs_payload.get("table_schema") or [])
                    else:
                        had_sql_error = True
                if outcome.get("ok") and not outcome.get("empty_or_failed"):
                    any_non_empty_success = True

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": t_name,
                    "content": json.dumps(obs_payload, ensure_ascii=False)[:14000],
                }
            )

        # Non-sticky single-step Pro escalation (ADR-002 v2.1):
        # Escalate ONLY for 1 step on SQL error, duplicate block, or 2+ consecutive empty/failed
        # turns.
        prev_consec = int(state.get("consecutive_failures", 0))
        new_consec = 0 if any_non_empty_success else (prev_consec + 1 if to_run else prev_consec)
        escalate_next = had_sql_error or had_dup_blocked or new_consec >= 2
        ever_escalated = escalated or escalate_next

        return {
            "thread_id": new_thread_id,
            "messages": messages,
            "seen_tool_signatures": sorted(seen_sigs),
            "pending_tool_calls": [],
            "executed_tools": executed,
            "grounded_observations": grounded,
            "action_proposal": action_prop,
            "sql_query": sql_query,
            "sql_attempts": sql_attempts,
            "sql_validation_log": sql_val_log,
            "table_columns": sql_cols,
            "table_rows": sql_rows,
            "table_schema": tbl_schema,
            "escalated_to_pro": ever_escalated,
            "escalate_next_step": escalate_next,
            "consecutive_failures": new_consec,
            "execution_path": path,
        }

    async def _guard_and_finalize_node(self, state: CopilotV2State) -> CopilotV2State:
        path = [*state.get("execution_path", []), "guard_and_finalize_node"]
        base_ccy = state["base_currency"]
        locale: AgentLocale = state.get("locale") or "vi"
        executed = list(state.get("executed_tools") or [])
        grounded = list(state.get("grounded_observations") or [])
        action_prop = state.get("action_proposal")
        sql_rows = list(state.get("table_rows") or [])
        sql_cols = list(state.get("table_columns") or [])
        tbl_schema = list(state.get("table_schema") or [])
        draft = (state.get("draft_answer") or "").strip()
        error = state.get("error")

        # Build citations, entity_evidence, and tabular view deterministically
        ql_pairs = [
            (e.get("args") or {}, e.get("result") or {})
            for e in executed
            if e.get("tool_name") == "query_ledger" and isinstance(e.get("result"), dict)
        ]
        res_list = [
            e.get("result") or {}
            for e in executed
            if e.get("tool_name") == "resolve_entities" and isinstance(e.get("result"), dict)
        ]
        entity_evidence = _build_entity_evidence(query_results=ql_pairs, resolve_results=res_list)

        citations: list[dict[str, Any]] = []
        if action_prop:
            prev = action_prop.get("preview") or {}
            if "safe_to_spend_before_total" in prev:
                citations.append(
                    {
                        "label": "Safe-to-Spend Before",
                        "value": str(prev["safe_to_spend_before_total"]),
                        "currency": base_ccy,
                        "source": f"proposal:{action_prop.get('action_type')}",
                    }
                )
            if "safe_to_spend_after_total" in prev:
                citations.append(
                    {
                        "label": "Safe-to-Spend After",
                        "value": str(prev["safe_to_spend_after_total"]),
                        "currency": base_ccy,
                        "source": f"proposal:{action_prop.get('action_type')}",
                    }
                )
        for _args, qr in ql_pairs[:3]:
            citations.append(
                {
                    "label": f"Ledger Total ({qr.get('total_count', 0)} tx)",
                    "value": str(qr.get("total_amount_base", "0")),
                    "currency": base_ccy,
                    "source": "query_ledger",
                }
            )
            for b in (qr.get("buckets") or [])[:4]:
                citations.append(
                    {
                        "label": str(b["label"]),
                        "value": str(
                            b["amount_original"]
                            if qr.get("currency_mode") == "original"
                            else b["amount_base"]
                        ),
                        "currency": str(b["currency"]),
                        "source": "query_ledger",
                    }
                )

        # Populate display table + first-class `table_schema` from `query_ledger` when SQL wasn't
        # populated
        if not sql_rows and ql_pairs:
            non_empty_qrs = [qr for _, qr in ql_pairs if int(qr.get("total_count") or 0) > 0]
            q_san_low = (state.get("sanitized_question") or "").lower()
            dow_qrs = [qr for qr in non_empty_qrs if qr.get("group_by") == "day_of_week"]
            if dow_qrs and any(
                k in q_san_low
                for k in ("theo thứ", "từng thứ", "theo thu", "tung thu", "by day of week")
            ):
                last_qr = dow_qrs[-1]
            else:
                last_qr = non_empty_qrs[-1] if non_empty_qrs else ql_pairs[-1][1]
            buckets = last_qr.get("buckets") or []
            samples = last_qr.get("sample_items") or []
            if buckets:
                raw_cols = ["label", "amount_base", "tx_count", "share_pct"]
                raw_rows = [
                    {
                        "label": b.get("label"),
                        "amount_base": (
                            b.get("amount_original")
                            if last_qr.get("currency_mode") == "original"
                            else b.get("amount_base")
                        ),
                        "tx_count": b.get("tx_count"),
                        "share_pct": b.get("share_pct"),
                        "currency": b.get("currency"),
                    }
                    for b in buckets[:25]
                ]
                sql_cols, sql_rows, tbl_schema = build_display_table_and_schema(
                    raw_cols, raw_rows, base_currency=base_ccy
                )
                gb_name = str(last_qr.get("group_by") or "")
                gb_labels = {
                    "day_of_week": ("Thứ", "Day of Week"),
                    "hour_block": ("Khung giờ", "Time Block"),
                    "month": ("Tháng", "Month"),
                    "week": ("Tuần", "Week"),
                    "day": ("Ngày", "Date"),
                    "category": ("Danh mục", "Category"),
                    "canonical_brand": ("Thương hiệu", "Brand"),
                    "merchant_raw": ("Tên sao kê", "Statement Name"),
                    "account": ("Tài khoản", "Account"),
                    "tx_type": ("Loại GD", "Type"),
                }
                if tbl_schema and tbl_schema[0]["key"] == "label" and gb_name in gb_labels:
                    tbl_schema[0]["label_vi"], tbl_schema[0]["label_en"] = gb_labels[gb_name]
                    if gb_name == "category":
                        tbl_schema[0]["kind"] = "category"
                    elif gb_name == "tx_type":
                        tbl_schema[0]["kind"] = "tx_type"
            elif samples:
                raw_cols = [
                    "occurred_date",
                    "merchant",
                    "amount_original",
                    "currency_original",
                    "category_slug",
                    "account_name",
                ]
                raw_rows = [{k: s.get(k) for k in raw_cols} for s in samples[:15]]
                sql_cols, sql_rows, tbl_schema = build_display_table_and_schema(
                    raw_cols, raw_rows, base_currency=base_ccy
                )

        # Numeric Grounding Guardrail (0% LLM Arithmetic) + Scoped Tool-Enabled Guard Recovery!
        numeric_guard_triggered = False
        guard_repair_used = False
        guard_compute_metrics_used = False
        ungrounded_numbers: list[str] = []
        synthesizer_mode = (
            "terminal_synthesis_grounded"
            if state.get("terminal_synthesis_used")
            else "react_inline_grounded"
        )

        guard_source = {
            "grounded_observations": grounded,
            "action_proposal": action_prop,
            "entity_evidence": entity_evidence,
            "temporal_anchor": state.get("temporal_anchor") or {},
        }
        question_allowed_nums = sorted(_extract_question_numbers(state.get("sanitized_question")))

        final_answer = draft
        if final_answer:
            guard = verify_grounded_numbers(
                final_answer,
                guard_source,
                extra_allowed_numbers=question_allowed_nums,
            )
            if not guard.passed:
                # Scoped Tool-Enabled Guard Recovery (ADR-002 v2.1):
                # Allow max 1 Flash recovery turn exposing ONLY `compute_metrics` (zero DB/SQL
                # calls)
                # so derived metrics (%, sums, diffs, daily averages) are computed via Decimal
                # instead of deleted!
                guard_repair_used = True
                digest = _build_compact_observations_digest(executed, action_proposal=action_prop)
                recovery_messages = [
                    {
                        "role": "system",
                        "content": (
                            "You are AnFlow Copilot v2.1 performing a numeric guardrail recovery "
                            f"in locale='{locale}'. "
                            "Your draft answer contained ungrounded number(s) that were NOT "
                            "returned by any tool. "
                            "You have ONLY TWO choices:\n"
                            "1) If those numbers are derived calculations (sums, diffs, "
                            "percentages, What-if `apply_pct`, averages) needed to answer "
                            "the user's question, CALL `compute_metrics` using EXACT numbers from "
                            "`OBSERVATIONS_JSON` or the user's question.\n"
                            "2) Otherwise, rewrite the answer citing ONLY exact numbers already in "
                            "`OBSERVATIONS_JSON` or explicitly stated by the user. "
                            "NEVER do arithmetic in your head."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "USER_QUESTION:\n"
                            f"{state.get('framed_question') or state.get('sanitized_question') or ''}"  # noqa: E501
                            "\n\nOBSERVATIONS_JSON:\n"
                            f"{_serialize_observations_keeping_latest(digest, max_chars=12000)}\n\n"
                            f"DRAFT_ANSWER:\n{final_answer}\n\n"
                            f"UNGROUNDED_NUMBERS: {guard.ungrounded_numbers}"
                        ),
                    },
                ]
                try:
                    rep_res = await self._gateway.complete(
                        messages=recovery_messages,
                        tier=ModelTier.TIER_1_MULTIMODAL,
                        tools=[_COMPUTE_METRICS_TOOL_SCHEMA],
                        tool_choice="auto",
                        temperature=0.0,
                        span_name="copilot_v2_numeric_guard_recovery",
                        metadata={"task": "copilot_v2_numeric_guard_repair", "locale": locale},
                    )
                    repaired_txt = ""
                    if rep_res.tool_calls:
                        cm_tc = next(
                            (tc for tc in rep_res.tool_calls if tc.name == "compute_metrics"),
                            None,
                        )
                        if cm_tc is not None:
                            cm_args = cm_tc.parse_arguments()
                            raw_cm_ops = cm_args.get("operations")
                            cm_ops: list[dict[str, Any] | MetricOperationSpec] = (
                                raw_cm_ops if isinstance(raw_cm_ops, list) else []
                            )
                            calc_out = execute_compute_metrics(
                                operations=cm_ops,
                                grounded_sources={
                                    "grounded_observations": grounded,
                                    "working_memory": state.get("working_memory") or {},
                                    "temporal_anchor": state.get("temporal_anchor") or {},
                                },
                                sanitized_question=state.get("sanitized_question"),
                                base_currency=base_ccy,
                            )
                            if calc_out.verified_metrics:
                                guard_compute_metrics_used = True
                                cm_obs = calc_out.to_tool_observation()
                                executed.append(
                                    {
                                        "tool_name": "compute_metrics",
                                        "args": cm_args,
                                        "result": cm_obs,
                                        "ok": True,
                                    }
                                )
                                grounded.append(
                                    {
                                        "tool_name": "compute_metrics",
                                        "result": calc_out.to_grounded_payload(),
                                    }
                                )
                                guard_source = {
                                    "grounded_observations": grounded,
                                    "action_proposal": action_prop,
                                    "entity_evidence": entity_evidence,
                                    "temporal_anchor": state.get("temporal_anchor") or {},
                                }
                                updated_digest = _build_compact_observations_digest(
                                    executed, action_proposal=action_prop
                                )
                                rewrite_res = await self._gateway.complete(
                                    messages=[
                                        {
                                            "role": "system",
                                            "content": (
                                                "Write a concise, complete final answer in "
                                                f"locale='{locale}' "
                                                "citing ONLY exact numbers from "
                                                "`OBSERVATIONS_JSON` (including the newly "
                                                "computed `verified_metrics`) or explicitly stated "
                                                "by the user. Do ZERO mental arithmetic."
                                            ),
                                        },
                                        {
                                            "role": "user",
                                            "content": (
                                                "USER_QUESTION:\n"
                                                f"{state.get('framed_question') or state.get('sanitized_question') or ''}\n\n"  # noqa: E501
                                                "OBSERVATIONS_JSON:\n"
                                                f"{_serialize_observations_keeping_latest(updated_digest, max_chars=13000)}"  # noqa: E501
                                            ),
                                        },
                                    ],
                                    tier=ModelTier.TIER_1_MULTIMODAL,
                                    tools=None,
                                    temperature=0.0,
                                    span_name="copilot_v2_numeric_guard_post_calc_rewrite",
                                    metadata={
                                        "task": "copilot_v2_numeric_guard_repair",
                                        "locale": locale,
                                    },
                                )
                                repaired_txt = (rewrite_res.content or "").strip()
                            else:
                                # compute_metrics rejected operands -> still allow a clean grounded
                                # rewrite!
                                reject_rewrite_res = await self._gateway.complete(
                                    messages=[
                                        {
                                            "role": "system",
                                            "content": (
                                                "Write a concise, accurate answer in "
                                                f"locale='{locale}' "
                                                "citing ONLY exact numbers already present in "
                                                "`OBSERVATIONS_JSON` "
                                                "or explicitly stated by the user. Do NOT invent "
                                                "or compute any additional numbers."
                                            ),
                                        },
                                        {
                                            "role": "user",
                                            "content": (
                                                "USER_QUESTION:\n"
                                                f"{state.get('framed_question') or state.get('sanitized_question') or ''}\n\n"  # noqa: E501
                                                "OBSERVATIONS_JSON:\n"
                                                f"{_serialize_observations_keeping_latest(digest, max_chars=12000)}"  # noqa: E501
                                            ),
                                        },
                                    ],
                                    tier=ModelTier.TIER_1_MULTIMODAL,
                                    tools=None,
                                    temperature=0.0,
                                    span_name="copilot_v2_numeric_guard_post_reject_rewrite",
                                    metadata={
                                        "task": "copilot_v2_numeric_guard_repair",
                                        "locale": locale,
                                    },
                                )
                                repaired_txt = (reject_rewrite_res.content or "").strip()
                    else:
                        repaired_txt = (rep_res.content or "").strip()

                    rep_guard = (
                        verify_grounded_numbers(
                            repaired_txt,
                            guard_source,
                            extra_allowed_numbers=question_allowed_nums,
                        )
                        if repaired_txt
                        else guard
                    )
                    if repaired_txt and rep_guard.passed:
                        final_answer = repaired_txt
                        synthesizer_mode = (
                            "react_guard_compute_recovered"
                            if guard_compute_metrics_used
                            else "react_guard_repaired"
                        )
                    else:
                        numeric_guard_triggered = True
                        ungrounded_numbers = (
                            rep_guard.ungrounded_numbers or guard.ungrounded_numbers
                        )
                        synthesizer_mode = "deterministic_guard_fallback"
                        final_answer = _build_v2_deterministic_fallback(
                            locale=locale,
                            base_ccy=base_ccy,
                            executed_tools=executed,
                            action_proposal=action_prop,
                            sql_rows=sql_rows,
                            error=error,
                        )
                except Exception:
                    numeric_guard_triggered = True
                    ungrounded_numbers = guard.ungrounded_numbers
                    synthesizer_mode = "deterministic_guard_fallback"
                    final_answer = _build_v2_deterministic_fallback(
                        locale=locale,
                        base_ccy=base_ccy,
                        executed_tools=executed,
                        action_proposal=action_prop,
                        sql_rows=sql_rows,
                        error=error,
                    )
        else:
            synthesizer_mode = "deterministic_fallback"
            final_answer = _build_v2_deterministic_fallback(
                locale=locale,
                base_ccy=base_ccy,
                executed_tools=executed,
                action_proposal=action_prop,
                sql_rows=sql_rows,
                error=error,
            )

        # Resolve badge, intent, and primary tool label
        tool_names = [str(e.get("tool_name") or "") for e in executed]
        if action_prop:
            intent: AgentIntent = "propose_action"
            badge: ToolBadge = "action_proposal"
            selected_tool: str | None = f"propose_{action_prop.get('action_type')}"
        elif "run_safe_sql" in tool_names:
            intent = "ad_hoc_sql"
            badge = "sandboxed_sql"
            selected_tool = "run_safe_sql"
        elif "get_cashflow_snapshot" in tool_names and len(tool_names) == 1:
            intent = "safe_to_spend"
            badge = "typed_tool"
            selected_tool = "get_cashflow_snapshot"
        elif executed:
            intent = "standard_analytics"
            badge = "typed_tool"
            selected_tool = tool_names[-1]
        else:
            intent = "coaching"
            badge = "guidance"
            selected_tool = None

        updated_wm = _update_working_memory_deterministic(
            previous=state.get("working_memory") or {},
            executed_tools=executed,
        )

        elapsed_ms = int(
            (time.perf_counter() - float(state.get("started_at_perf", time.perf_counter()))) * 1000
        )
        uid_hash = hashlib.sha256(state["user_id"].encode("utf-8")).hexdigest()[:16]
        langfuse_meta: dict[str, Any] = {
            "engine": "copilot_v2",
            "user_hash": uid_hash,
            "intent": intent,
            "tool_badge": badge,
            "selected_tool": selected_tool,
            "react_steps": int(state.get("step_count", 0)),
            "tool_calls_count": len(executed),
            "tools_executed": tool_names,
            "model_tiers_used": list(state.get("model_tiers_used") or []),
            "escalated_to_pro": bool(state.get("escalated_to_pro", False)),
            "execution_path": path,
            "synthesizer_mode": synthesizer_mode,
            "numeric_guard_triggered": numeric_guard_triggered,
            "guard_repair_used": guard_repair_used,
            "guard_compute_metrics_used": guard_compute_metrics_used,
            "terminal_synthesis_used": bool(state.get("terminal_synthesis_used", False)),
            "ungrounded_numbers": ungrounded_numbers,
            "sql_attempts": int(state.get("sql_attempts", 0)),
            "latency_ms": elapsed_ms,
            "estimated_cost_usd": state.get("total_llm_cost_usd", "0.000000"),
        }

        self._gateway.tracer.record_generation(
            trace_id=state["trace_id"],
            span_name="copilot_v2_bounded_react",
            model=f"copilot_v2/{badge}",
            tier="agent_orchestrator_v2",
            latency_ms=elapsed_ms,
            status="error" if (error and not executed) else "ok",
            metadata=langfuse_meta,
        )

        packed_data: dict[str, Any] = {
            "engine": "v2",
            "tools_executed": tool_names,
            "entity_evidence": entity_evidence,
        }
        if ql_pairs:
            packed_data["query_results"] = [qr for _, qr in ql_pairs]

        return {
            "answer": final_answer,
            "intent": intent,
            "tool_badge": badge,
            "selected_tool": selected_tool,
            "tool_result": packed_data,
            "entity_evidence": entity_evidence,
            "citations": citations,
            "table_columns": sql_cols,
            "table_rows": sql_rows,
            "table_schema": tbl_schema,
            "updated_working_memory": updated_wm,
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
        working_memory: dict[str, Any] | None = None,
        exclude_entity_request: dict[str, Any] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> CopilotV2State:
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
                "id": str(a.id),
                "name": a.name,
                "institution": a.institution,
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
            "working_memory": dict(working_memory or {}),
            "exclude_entity_request": exclude_entity_request,
            "as_of_date": effective_date.isoformat(),
            "timezone": tz_name,
            "temporal_anchor": anchor,
            "user_accounts_context": accounts_ctx,
            "category_slugs": category_slugs,
            "base_currency": base_currency,
            "locale": resolved_locale,
            "step_count": 0,
            "max_steps": self._settings.copilot_v2_max_steps,
            "escalated_to_pro": False,
            "escalate_next_step": False,
            "consecutive_failures": 0,
            "terminal_synthesis_used": False,
            "model_tiers_used": [],
            "seen_tool_signatures": [],
            "pending_tool_calls": [],
            "executed_tools": [],
            "grounded_observations": [],
            "sql_attempts": 0,
            "sql_validation_log": [],
            "table_columns": [],
            "table_rows": [],
            "table_schema": [],
            "execution_path": [],
            "trace_id": trace_id,
            "started_at_perf": time.perf_counter(),
            "total_llm_cost_usd": "0.000000",
        }

    async def run(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        thread_id: uuid.UUID | None = None,
        history: list[dict[str, Any]] | None = None,
        working_memory: dict[str, Any] | None = None,
        exclude_entity_request: dict[str, Any] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AgentChatResponse:
        """Run Copilot v2 Bounded ReAct loop and return grounded `AgentChatResponse`."""
        initial_state = await self._prepare_initial_state(
            user_id=user_id,
            question=question,
            thread_id=thread_id,
            history=history,
            working_memory=working_memory,
            exclude_entity_request=exclude_entity_request,
            as_of_date=as_of_date,
            locale=locale,
        )
        final_state: CopilotV2State = await self._graph.ainvoke(initial_state)
        return self._state_to_response(final_state)

    async def stream_events(
        self,
        *,
        user_id: uuid.UUID,
        question: str,
        thread_id: uuid.UUID | None = None,
        history: list[dict[str, Any]] | None = None,
        working_memory: dict[str, Any] | None = None,
        exclude_entity_request: dict[str, Any] | None = None,
        as_of_date: date | None = None,
        locale: AgentLocale | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield consumer-calm progress status events, answer deltas, and final response."""
        state = await self._prepare_initial_state(
            user_id=user_id,
            question=question,
            thread_id=thread_id,
            history=history,
            working_memory=working_memory,
            exclude_entity_request=exclude_entity_request,
            as_of_date=as_of_date,
            locale=locale,
        )
        trace_id = state["trace_id"]
        loc = state["locale"]

        merged: dict[str, Any] = dict(state)
        async for chunk in self._graph.astream(state):
            for node_name, node_update in chunk.items():
                if isinstance(node_update, dict):
                    merged.update(node_update)
                # Emit consumer-calm status hint whenever agent schedules tool calls
                pending = (
                    (node_update or {}).get("pending_tool_calls")
                    if isinstance(node_update, dict)
                    else None
                )
                if node_name == "agent_step_node" and pending:
                    first_tool = str(pending[0].get("name") or "")
                    status_map = _SSE_STATUS_BY_TOOL.get(first_tool)
                    if status_map:
                        yield {
                            "event": "status",
                            "message": status_map.get(loc, status_map["en"]),
                            "step": merged.get("step_count", 1),
                            "trace_id": trace_id,
                        }
                yield {
                    "event": "node",
                    "node": node_name,
                    "trace_id": trace_id,
                    "intent": merged.get("intent"),
                    "selected_tool": merged.get("selected_tool"),
                }

        response = self._state_to_response(cast(CopilotV2State, merged))
        text = response.answer
        if text:
            words = text.split(" ")
            step_sz = max(3, len(words) // 8)
            for idx in range(0, len(words), step_sz):
                part = " ".join(words[idx : idx + step_sz])
                suffix = " " if idx + step_sz < len(words) else ""
                yield {"event": "answer_delta", "delta": part + suffix, "trace_id": trace_id}

        yield {"event": "final", "response": response.model_dump(mode="json")}

    @staticmethod
    def _state_to_response(state: CopilotV2State) -> AgentChatResponse:
        raw_prop = state.get("action_proposal")
        proposal_card = ActionProposalCard.model_validate(raw_prop) if raw_prop else None
        raw_tid = state.get("thread_id")
        ev_list = [
            EntityEvidenceGroup.model_validate(e) for e in (state.get("entity_evidence") or [])
        ]

        tbl_schema_models = [
            TableColumnMeta.model_validate(col) for col in (state.get("table_schema") or [])
        ]

        return AgentChatResponse(
            thread_id=uuid.UUID(raw_tid) if raw_tid else None,
            answer=state.get("answer", ""),
            intent=state.get("intent", "standard_analytics"),
            tool_badge=state.get("tool_badge", "typed_tool"),
            tool_name=state.get("selected_tool"),
            base_currency=state.get("base_currency", "JPY"),
            data=dict(state.get("tool_result") or {}),
            table_columns=list(state.get("table_columns") or []),
            table_rows=list(state.get("table_rows") or []),
            table_schema=tbl_schema_models,
            citations=[AgentCitation(**c) for c in (state.get("citations") or [])],
            entity_evidence=ev_list,
            action_proposal=proposal_card,
            sql_query=state.get("sql_query"),
            sql_attempts=int(state.get("sql_attempts", 0)),
            sql_validation_log=list(state.get("sql_validation_log") or []),
            execution_path=list(state.get("execution_path") or []),
            trace_id=state.get("trace_id", ""),
            langfuse_metadata=dict(state.get("langfuse_metadata") or {}),
            working_memory_snapshot=dict(state.get("updated_working_memory") or {}) or None,
            error=state.get("error"),
        )
