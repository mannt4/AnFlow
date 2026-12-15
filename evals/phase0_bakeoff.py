"""Phase 0 A/B Bake-Off Runner: Baseline Regex vs Hybrid vs LLM-First on Seen & Unseen Banks.

Runs 3 repeated trials (temperature=0) on `evals/datasets/unseen_banks/resolution_bakeoff_v1.json`
using AnFlow's real `LLMGateway` (Gemini Live) and outputs a quantitative Markdown report to
`evals/reports/phase0_bakeoff_report.md`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.config import Settings  # noqa: E402
from app.ingestion.tabular import _BANK_INTEREST_RE, _CARD_CASHBACK_RE  # noqa: E402
from app.ingestion.zengin import normalize_zengin_descriptor  # noqa: E402
from app.intelligence.brand_lexicon import lookup_brand_lexicon  # noqa: E402
from app.intelligence.resolution import (  # noqa: E402
    _SALARY_GUARD_RE,
    classify_rail_and_counterparty,
    resolve_single_leg_semantics,
)
from app.llm.gateway import LLMGateway  # noqa: E402
from app.llm.types import ModelTier  # noqa: E402

DATASET_PATH = REPO_ROOT / "evals" / "datasets" / "unseen_banks" / "resolution_bakeoff_v1.json"
REPORT_PATH = REPO_ROOT / "evals" / "reports" / "phase0_bakeoff_report.md"

SemanticRole = Literal[
    "true_expense",
    "card_repayment",
    "ewallet_topup",
    "investment_savings",
    "internal_transfer",
    "remittance",
    "p2p_settlement",
    "income",
    "refund",
]


class SemanticPredictionItem(BaseModel):
    case_id: str = Field(min_length=1, max_length=64)
    semantic_role: SemanticRole
    category_slug: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    short_reason: str = Field(default="", max_length=160)


class BatchedSemanticResponse(BaseModel):
    predictions: list[SemanticPredictionItem] = Field(default_factory=list)


# Strictly domain-general accounting prompt (ZERO unseen bank/card/wallet names hardcoded!)
_SEMANTIC_SYSTEM_PROMPT = """\
You are AnFlow's financial transaction semantic role & category classifier for cross-border
Japan (JPY), Vietnam (VND), and international personal finance statements.

Given a JSON list of sanitized transactions AND the user's list of tracked accounts,
classify EACH item's `semantic_role` and `category_slug` using general financial accounting rules.

SEMANTIC ROLE DEFINITIONS:
1. `card_repayment` (NOT a real expense — prevents double-counting):
   - Bank direct debit or bank transfer paying off a credit card issuer / card finance statement.
   - CRITICAL GUARD: Telecom/utility/rent/insurance/leasing/gym direct debits are `true_expense`,
     NEVER `card_repayment` (e.g., electricity, gas, water, phone/internet billing affiliates,
     housing management / rent guarantors, life/auto insurance are ALL `true_expense`).
2. `investment_savings` (NOT a real expense — wealth allocation):
   - Outflow into a brokerage/securities firm, robo-advisor, mutual fund, stock account,
     term deposit / fixed savings, foreign-currency deposit transfer, or goal savings pocket.
3. `ewallet_topup` (NOT a real expense ONLY when the target wallet is tracked):
   - Loading/charging an e-wallet or multi-currency balance listed in `user_tracked_accounts`
     (account_type == 'e_wallet'), OR an incoming `Top-Up` credit on an e-wallet itself.
   - CRITICAL GUARD: If the user tops up an UNTRACKED transit IC card (e.g. an IC card NOT in
     `user_tracked_accounts`), classify as `true_expense` (`transport`) so transit spending is counted!
   - CRITICAL GUARD: Contactless POS retail payments via card/mobile tap at a store/drugstore/konbini
     are `true_expense`, NEVER `ewallet_topup`.
4. `internal_transfer` (NOT a real expense):
   - Explicit transfer between the user's own bank accounts.
5. `remittance` (COUNTED as expense / `family_support`):
   - Outgoing cross-border family remittance via an international money transfer provider
     (unless funding a tracked e-wallet in `user_tracked_accounts`).
6. `p2p_settlement` (NOT income — `refund`):
   - Small non-salary incoming peer-to-peer split-bill repayment (<= 30,000 JPY / <= 5,000,000 VND).
7. `income`:
   - Salary, payroll, wages, bank interest, or other genuine incoming earnings.
8. `refund`:
   - Merchant refund, card cashback, or error reversal credit.
9. `true_expense`:
   - All genuine consumption spending: food/dining, groceries, convenience store, utilities,
     telecom/internet bills, rent/housing/guarantor, insurance, clinics/pharmacies, shopping,
     transport/taxi, subscriptions, tuition/education, travel/lodging.

ALLOWED `category_slug` VALUES:
food_dining, groceries, convenience_store, shopping, transport, housing_rent, utilities,
health_medical, subscriptions, family_support, entertainment, other_expense,
salary, other_income, refund_cashback, p2p_settlement,
card_repayment, ewallet_topup, investment_savings, internal_transfer.

Return ONLY valid JSON matching `BatchedSemanticResponse` with EVERY input `case_id` present.
"""


def _role_is_true_expense(role: SemanticRole) -> bool:
    return role in ("true_expense", "remittance")


def _make_mock_accounts(acct_dicts: list[dict[str, Any]]) -> list[Any]:
    return [
        SimpleNamespace(
            id=uuid.uuid5(uuid.NAMESPACE_DNS, f"anflow.acct.{a['name']}"),
            name=a["name"],
            institution=a.get("institution"),
            account_type=a["account_type"],
            currency=a["currency"],
        )
        for a in acct_dicts
    ]


def _predict_baseline_regex(
    case: dict[str, Any],
    user_accounts: list[Any],
) -> tuple[SemanticRole, str, float, str]:
    """Current production deterministic single-leg resolution (`resolution.py` + `tabular.py`)."""
    tx_type = case["tx_type_raw"]
    merchant = case["merchant"]
    amount = Decimal(str(case["amount"]))
    currency = case["currency"]
    meta = dict(case.get("metadata") or {})

    # Replicate tabular interest/cashback check
    if tx_type == "income":
        if _CARD_CASHBACK_RE.search(merchant):
            return "refund", "refund_cashback", 0.95, "baseline_cashback"
        if _BANK_INTEREST_RE.search(merchant):
            return "income", "other_income", 0.95, "baseline_interest"
        if _SALARY_GUARD_RE.search(merchant):
            return "income", "salary", 0.95, "baseline_salary"

    outcome = resolve_single_leg_semantics(
        tx_type=tx_type,
        amount=amount,
        currency=currency,
        merchant=merchant,
        merchant_normalized=merchant,
        metadata=meta,
        user_accounts=user_accounts,
    )
    if outcome is not None:
        cat = outcome.override_category_slug or "other_expense"
        eff_type = outcome.override_tx_type or tx_type
        if eff_type == "transfer":
            if cat in ("card_repayment", "ewallet_topup", "investment_savings", "internal_transfer"):
                return cat, cat, outcome.confidence, outcome.reason  # type: ignore[return-value]
            return "internal_transfer", "internal_transfer", outcome.confidence, outcome.reason
        if eff_type == "refund":
            role: SemanticRole = "p2p_settlement" if cat == "p2p_settlement" else "refund"
            return role, cat, outcome.confidence, outcome.reason
        if cat == "family_support":
            return "remittance", "family_support", outcome.confidence, outcome.reason
        if eff_type == "expense":
            return "true_expense", cat, outcome.confidence, outcome.reason

    if tx_type == "income":
        return "income", "other_income", 0.70, "baseline_default_income"
    lex = lookup_brand_lexicon(merchant, currency=currency, tx_type=tx_type)
    if lex is not None:
        return "true_expense", lex.category_slug, lex.confidence, f"baseline_lexicon:{lex.category_slug}"
    return "true_expense", "other_expense", 0.55, "baseline_fallback_expense"


def _try_hybrid_tier0(
    case: dict[str, Any],
    user_accounts: list[Any],
) -> tuple[SemanticRole, str, float, str] | None:
    """High-precision $0 Tier 0 Guardrails for Hybrid mode (escalates UNKNOWN to Batched LLM)."""
    tx_type = case["tx_type_raw"]
    merchant = case["merchant"]
    amount = Decimal(str(case["amount"]))
    currency = case["currency"]
    meta = dict(case.get("metadata") or {})

    # 1. Clear income subtypes
    if tx_type == "income":
        if _CARD_CASHBACK_RE.search(merchant):
            return "refund", "refund_cashback", 0.96, "tier0_cashback"
        if _BANK_INTEREST_RE.search(merchant):
            return "income", "other_income", 0.96, "tier0_interest"
        if _SALARY_GUARD_RE.search(merchant):
            return "income", "salary", 0.97, "tier0_salary"

    # 2. High-precision 2-Axis Rail x Counterparty (only trust NON-UNKNOWN explicit matches!)
    analysis = classify_rail_and_counterparty(
        merchant=merchant,
        merchant_normalized=merchant,
        metadata=meta,
        user_accounts=user_accounts,
    )
    if analysis.counterparty != "UNKNOWN":
        outcome = resolve_single_leg_semantics(
            tx_type=tx_type,
            amount=amount,
            currency=currency,
            merchant=merchant,
            merchant_normalized=merchant,
            metadata=meta,
            user_accounts=user_accounts,
        )
        if outcome is not None:
            cat = outcome.override_category_slug or "other_expense"
            eff_type = outcome.override_tx_type or tx_type
            if eff_type == "transfer":
                if cat in ("card_repayment", "ewallet_topup", "investment_savings", "internal_transfer"):
                    return cat, cat, outcome.confidence, f"tier0_{outcome.reason}"  # type: ignore[return-value]
                return "internal_transfer", "internal_transfer", outcome.confidence, f"tier0_{outcome.reason}"
            if eff_type == "refund":
                role: SemanticRole = "p2p_settlement" if cat == "p2p_settlement" else "refund"
                return role, cat, outcome.confidence, f"tier0_{outcome.reason}"
            if cat == "family_support":
                # Check if Wise is tracked as e_wallet -> let Wise top-up route to LLM or ewallet!
                if analysis.remittance_provider == "Wise" and any(
                    a.account_type == "e_wallet" and "wise" in (a.institution or a.name).lower()
                    for a in user_accounts
                ):
                    return "ewallet_topup", "ewallet_topup", 0.93, "tier0_tracked_wise_ewallet"
                return "remittance", "family_support", outcome.confidence, f"tier0_{outcome.reason}"
            if eff_type == "expense":
                return "true_expense", cat, outcome.confidence, f"tier0_{outcome.reason}"
        elif analysis.counterparty == "BILLER_UTILITY_HOUSING_PUBLIC" and tx_type == "expense":
            return "true_expense", "utilities", 0.95, "tier0_public_utility_guardrail"

    # 3. P2P small inflows already cleanly matched by rail
    if tx_type == "income" and analysis.rail == "p2p":
        outcome = resolve_single_leg_semantics(
            tx_type=tx_type,
            amount=amount,
            currency=currency,
            merchant=merchant,
            merchant_normalized=merchant,
            metadata=meta,
            user_accounts=user_accounts,
        )
        if outcome is not None and outcome.override_tx_type == "refund":
            return "p2p_settlement", "p2p_settlement", outcome.confidence, f"tier0_{outcome.reason}"

    # 4. High-precision known retail brand on POS / card_debit rail ($0)
    if tx_type == "expense" and analysis.rail in ("pos_purchase", "card_debit"):
        lex = lookup_brand_lexicon(merchant, currency=currency, tx_type=tx_type)
        if lex is not None and lex.confidence >= 0.90:
            return "true_expense", lex.category_slug, lex.confidence, f"tier0_lexicon:{lex.category_slug}"

    # Everything else (including ALL direct_debit/bank_transfer UNKNOWN!) escalates to Batched LLM!
    return None


async def _run_batched_llm_classifier(
    *,
    gateway: LLMGateway,
    items: list[dict[str, Any]],
    tracked_accounts: list[dict[str, Any]],
    batch_size: int = 20,
    max_concurrency: int = 3,
    mode_label: str = "hybrid",
) -> tuple[dict[str, SemanticPredictionItem], dict[str, Any]]:
    if not items:
        return {}, {
            "llm_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": Decimal("0.000000"),
            "call_latencies_ms": [],
        }

    acct_summary = [
        f"{a['account_type']}:{a['institution']} ({a['currency']})"
        for a in tracked_accounts
    ]
    chunks = [items[i : i + batch_size] for i in range(0, len(items), batch_size)]
    sem = asyncio.Semaphore(max_concurrency)

    async def _call_chunk(
        idx: int, chunk: list[dict[str, Any]]
    ) -> tuple[list[SemanticPredictionItem], int, int, Decimal, int]:
        payload_items = []
        for c in chunk:
            z = normalize_zengin_descriptor(c["merchant"])
            payload_items.append(
                {
                    "case_id": c["id"],
                    "tx_type_raw": c["tx_type_raw"],
                    "amount": c["amount"],
                    "currency": c["currency"],
                    "source_bank": c["bank"],
                    "merchant_raw": c["merchant"],
                    "merchant_normalized": z.normalized_for_matching,
                    "rail_prefix": z.rail_prefix,
                    "metadata": c.get("metadata") or {},
                }
            )
        user_msg = (
            f"user_tracked_accounts = {json.dumps(acct_summary, ensure_ascii=False)}\n\n"
            f"Transactions to classify ({len(payload_items)} items):\n"
            f"{json.dumps(payload_items, ensure_ascii=False)}"
        )
        messages = [
            {"role": "system", "content": _SEMANTIC_SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ]
        async with sem:
            t0 = time.perf_counter()
            parsed, res = await gateway.complete_structured(
                messages=messages,
                response_model=BatchedSemanticResponse,
                tier=ModelTier.TIER_1_MULTIMODAL,
                temperature=0.0,
                span_name=f"phase0_bakeoff_{mode_label}_b{idx}",
                metadata={"task": "phase0_bakeoff", "mode": mode_label, "batch_size": len(chunk)},
            )
            lat = int((time.perf_counter() - t0) * 1000)
            return (
                parsed.predictions,
                res.usage.prompt_tokens,
                res.usage.completion_tokens,
                res.usage.estimated_cost_usd,
                lat,
            )

    chunk_results = await asyncio.gather(*(_call_chunk(i, ch) for i, ch in enumerate(chunks)))
    pred_map: dict[str, SemanticPredictionItem] = {}
    total_prompt = 0
    total_comp = 0
    total_cost = Decimal("0.000000")
    latencies: list[int] = []
    for preds, pt, ct, cost, lat in chunk_results:
        total_prompt += pt
        total_comp += ct
        total_cost += cost
        latencies.append(lat)
        for p in preds:
            pred_map[p.case_id] = p

    return pred_map, {
        "llm_calls": len(chunks),
        "prompt_tokens": total_prompt,
        "completion_tokens": total_comp,
        "cost_usd": total_cost,
        "call_latencies_ms": latencies,
    }


async def run_single_trial(
    *,
    mode: Literal["baseline_regex", "hybrid", "llm_first"],
    cases: list[dict[str, Any]],
    acct_dicts: list[dict[str, Any]],
    gateway: LLMGateway,
) -> dict[str, Any]:
    user_accounts = _make_mock_accounts(acct_dicts)
    t_start = time.perf_counter()

    preds: dict[str, dict[str, Any]] = {}
    llm_queue: list[dict[str, Any]] = []
    tier0_hits = 0

    for c in cases:
        if mode == "baseline_regex":
            role, cat, conf, reason = _predict_baseline_regex(c, user_accounts)
            preds[c["id"]] = {
                "role": role,
                "is_true_expense": _role_is_true_expense(role),
                "category": cat,
                "confidence": conf,
                "source": "tier0",
                "reason": reason,
            }
            tier0_hits += 1
        elif mode == "hybrid":
            hit = _try_hybrid_tier0(c, user_accounts)
            if hit is not None:
                role, cat, conf, reason = hit
                preds[c["id"]] = {
                    "role": role,
                    "is_true_expense": _role_is_true_expense(role),
                    "category": cat,
                    "confidence": conf,
                    "source": "tier0",
                    "reason": reason,
                }
                tier0_hits += 1
            else:
                llm_queue.append(c)
        else:
            # llm_first: 0 bank/card regex bypasses (Day-1 user with no user_rules yet)
            llm_queue.append(c)

    llm_preds, llm_stats = await _run_batched_llm_classifier(
        gateway=gateway,
        items=llm_queue,
        tracked_accounts=acct_dicts,
        batch_size=20,
        max_concurrency=3,
        mode_label=mode,
    )

    for c in llm_queue:
        p = llm_preds.get(c["id"])
        if p is not None:
            role = p.semantic_role
            cat = p.category_slug
            # Hard safety post-guardrail (shared by both hybrid and llm_first):
            # Never flip explicit salary income into p2p_settlement
            if c["tx_type_raw"] == "income" and _SALARY_GUARD_RE.search(c["merchant"]) and role == "p2p_settlement":
                role = "income"
                cat = "salary"
            preds[c["id"]] = {
                "role": role,
                "is_true_expense": _role_is_true_expense(role),
                "category": cat,
                "confidence": p.confidence,
                "source": "llm",
                "reason": p.short_reason,
            }
        else:
            fallback_role: SemanticRole = "income" if c["tx_type_raw"] == "income" else "true_expense"
            preds[c["id"]] = {
                "role": fallback_role,
                "is_true_expense": _role_is_true_expense(fallback_role),
                "category": "other_income" if fallback_role == "income" else "other_expense",
                "confidence": 0.50,
                "source": "fallback_missing",
                "reason": "missing_from_batch_response",
            }

    wall_ms = int((time.perf_counter() - t_start) * 1000)
    return {
        "mode": mode,
        "predictions": preds,
        "tier0_hits": tier0_hits,
        "llm_sent": len(llm_queue),
        "wall_ms": wall_ms,
        "llm_stats": {
            **llm_stats,
            "cost_usd": str(llm_stats["cost_usd"]),
        },
    }


def _compute_metrics(cases: list[dict[str, Any]], preds: dict[str, dict[str, Any]], split_filter: str | None = None, region_filter: str | None = None) -> dict[str, Any]:
    subset = [
        c
        for c in cases
        if (split_filter is None or c["split"] == split_filter)
        and (region_filter is None or c["region"] == region_filter)
    ]
    tp = fp = fn = tn = 0
    role_exact = 0
    errors: list[dict[str, Any]] = []
    for c in subset:
        exp_te = bool(c["expected_is_true_expense"])
        exp_role = c["expected_role"]
        pr = preds[c["id"]]
        got_te = bool(pr["is_true_expense"])
        got_role = pr["role"]

        if exp_te and got_te:
            tp += 1
        elif not exp_te and got_te:
            fp += 1
        elif exp_te and not got_te:
            fn += 1
        else:
            tn += 1

        if got_role == exp_role:
            role_exact += 1
        if got_te != exp_te or got_role != exp_role:
            errors.append(
                {
                    "id": c["id"],
                    "split": c["split"],
                    "region": c["region"],
                    "merchant": c["merchant"],
                    "expected": f"{exp_role} (true_exp={exp_te})",
                    "got": f"{got_role} (true_exp={got_te}, src={pr['source']}, conf={pr['confidence']:.2f})",
                    "reason": pr["reason"],
                }
            )

    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    te_acc = (tp + tn) / len(subset) if subset else 1.0
    role_acc = role_exact / len(subset) if subset else 1.0
    return {
        "n": len(subset),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(prec * 100, 2),
        "recall": round(rec * 100, 2),
        "f1": round(f1 * 100, 2),
        "true_expense_acc": round(te_acc * 100, 2),
        "role_exact_acc": round(role_acc * 100, 2),
        "errors": errors,
    }


def _compute_jitter(trials: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    if len(trials) < 2:
        return {"role_jitter_pct": 0.0, "true_expense_jitter_pct": 0.0, "unstable_cases": []}
    role_flips = 0
    te_flips = 0
    unstable: list[dict[str, Any]] = []
    for c in cases:
        cid = c["id"]
        roles = [t["predictions"][cid]["role"] for t in trials]
        tes = [t["predictions"][cid]["is_true_expense"] for t in trials]
        if len(set(roles)) > 1:
            role_flips += 1
            unstable.append({"id": cid, "merchant": c["merchant"], "roles": roles})
        if len(set(tes)) > 1:
            te_flips += 1
    return {
        "role_jitter_pct": round((role_flips / len(cases)) * 100, 2),
        "true_expense_jitter_pct": round((te_flips / len(cases)) * 100, 2),
        "role_flip_count": role_flips,
        "te_flip_count": te_flips,
        "unstable_cases": unstable,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()

    data = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = data["cases"]
    acct_dicts: list[dict[str, Any]] = data["user_accounts_context"]

    settings = Settings()
    print(
        f"[Phase 0 Bake-Off] mode={settings.llm_mode} model={settings.llm_tier1_model} "
        f"cases={len(cases)} (seen={sum(1 for c in cases if c['split']=='seen')}, "
        f"unseen={sum(1 for c in cases if c['split']=='unseen')}) trials={args.trials}",
        flush=True,
    )
    gateway = LLMGateway(settings=settings)

    all_runs: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # 1. Baseline Regex (1 trial is deterministic -> duplicate or run 1x)
    base_res = await run_single_trial(
        mode="baseline_regex", cases=cases, acct_dicts=acct_dicts, gateway=gateway
    )
    all_runs["baseline_regex"].append(base_res)
    print(f"  baseline_regex done in {base_res['wall_ms']}ms", flush=True)

    # 2. Hybrid x N trials
    for t_i in range(args.trials):
        res = await run_single_trial(
            mode="hybrid", cases=cases, acct_dicts=acct_dicts, gateway=gateway
        )
        all_runs["hybrid"].append(res)
        print(
            f"  hybrid trial {t_i+1}/{args.trials}: wall={res['wall_ms']}ms "
            f"tier0={res['tier0_hits']} llm_sent={res['llm_sent']} "
            f"calls={res['llm_stats']['llm_calls']} cost=${res['llm_stats']['cost_usd']}",
            flush=True,
        )

    # 3. LLM-First x N trials
    for t_i in range(args.trials):
        res = await run_single_trial(
            mode="llm_first", cases=cases, acct_dicts=acct_dicts, gateway=gateway
        )
        all_runs["llm_first"].append(res)
        print(
            f"  llm_first trial {t_i+1}/{args.trials}: wall={res['wall_ms']}ms "
            f"tier0={res['tier0_hits']} llm_sent={res['llm_sent']} "
            f"calls={res['llm_stats']['llm_calls']} cost=${res['llm_stats']['cost_usd']}",
            flush=True,
        )

    # Aggregate summaries
    summary: dict[str, Any] = {}
    for mode_name, trials in all_runs.items():
        seen_f1s = [_compute_metrics(cases, tr["predictions"], split_filter="seen")["f1"] for tr in trials]
        unseen_f1s = [_compute_metrics(cases, tr["predictions"], split_filter="unseen")["f1"] for tr in trials]
        all_f1s = [_compute_metrics(cases, tr["predictions"])["f1"] for tr in trials]
        seen_roles = [_compute_metrics(cases, tr["predictions"], split_filter="seen")["role_exact_acc"] for tr in trials]
        unseen_roles = [_compute_metrics(cases, tr["predictions"], split_filter="unseen")["role_exact_acc"] for tr in trials]
        walls = [tr["wall_ms"] for tr in trials]
        costs = [Decimal(tr["llm_stats"]["cost_usd"]) for tr in trials]
        avg_cost = sum(costs) / Decimal(len(costs))
        cost_per_100 = (avg_cost / Decimal(len(cases))) * Decimal("100")
        cost_per_1000 = cost_per_100 * Decimal("10")
        jitter = _compute_jitter(trials, cases)

        # Region breakdown on Trial 1
        t0_preds = trials[0]["predictions"]
        regions = {
            "JP_seen": _compute_metrics(cases, t0_preds, split_filter="seen", region_filter="JP"),
            "VN_seen": _compute_metrics(cases, t0_preds, split_filter="seen", region_filter="VN"),
            "JP_unseen": _compute_metrics(cases, t0_preds, split_filter="unseen", region_filter="JP"),
            "VN_unseen": _compute_metrics(cases, t0_preds, split_filter="unseen", region_filter="VN"),
            "GLOBAL_unseen": _compute_metrics(cases, t0_preds, split_filter="unseen", region_filter="GLOBAL"),
        }

        summary[mode_name] = {
            "trials": len(trials),
            "tier0_hits": trials[0]["tier0_hits"],
            "llm_sent": trials[0]["llm_sent"],
            "llm_calls_per_trial": trials[0]["llm_stats"]["llm_calls"],
            "seen_f1_mean": round(statistics.mean(seen_f1s), 2),
            "unseen_f1_mean": round(statistics.mean(unseen_f1s), 2),
            "overall_f1_mean": round(statistics.mean(all_f1s), 2),
            "seen_role_acc_mean": round(statistics.mean(seen_roles), 2),
            "unseen_role_acc_mean": round(statistics.mean(unseen_roles), 2),
            "wall_ms_p50": int(statistics.median(walls)),
            "wall_ms_max": max(walls),
            "avg_prompt_tokens": int(statistics.mean(tr["llm_stats"]["prompt_tokens"] for tr in trials)),
            "avg_completion_tokens": int(statistics.mean(tr["llm_stats"]["completion_tokens"] for tr in trials)),
            "avg_cost_usd": f"{avg_cost:.6f}",
            "cost_per_100_rows_usd": f"{cost_per_100:.6f}",
            "cost_per_1000_rows_usd": f"{cost_per_1000:.6f}",
            "jitter": jitter,
            "regions_trial1": {
                k: {
                    "n": v["n"],
                    "f1": v["f1"],
                    "role_acc": v["role_exact_acc"],
                    "fp": v["fp"],
                    "fn": v["fn"],
                }
                for k, v in regions.items()
            },
            "errors_trial1": _compute_metrics(cases, t0_preds)["errors"],
        }

    # Save raw JSON summary for exact inspection
    raw_out = REPO_ROOT / "evals" / "reports" / "phase0_bakeoff_raw.json"
    raw_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    for m, s in summary.items():
        print(
            f"{m:15s} | Seen F1={s['seen_f1_mean']:6.2f}% | Unseen F1={s['unseen_f1_mean']:6.2f}% "
            f"| Unseen Role={s['unseen_role_acc_mean']:6.2f}% | Jitter(TE/Role)={s['jitter']['true_expense_jitter_pct']}%/{s['jitter']['role_jitter_pct']}% "
            f"| P50={s['wall_ms_p50']}ms | Cost/100=${s['cost_per_100_rows_usd']} | Tier0={s['tier0_hits']}/95"
        )


if __name__ == "__main__":
    asyncio.run(main())
