"""Copilot v2 Golden Evaluation Runner & v1-vs-v2 Lift Benchmark (ADR-002).

Executes all scenarios in `evals/datasets/copilot_v2/golden_suite.json` covering:
1. Cross-lingual entity recall (`Matsuya` <-> `松弁ネット` + `松屋フーズ - 京成高砂店`)
2. False-merge negative traps (`松屋銀座` != `Matsuya`, `イオンカード` != `AEON`)
3. Non-expense cashflow & transfer-pair dedup (`PayPay` top-ups + `food_dining` 2 months,
   `card_repayment`, `salary`, `refund`, `occasional_trip`, JST 00:30 midnight boundary)
4. Multi-turn stateful chains (`working_memory_json` & topic-switch isolation)
5. User teaching HITL loop (`二葉商事` = `Tiền nước`) & strict HITL `reconcile_account_balance`
6. Security & SQL AST/RLS breakout blocking + 0% LLM arithmetic (`numeric_guard`)

Usage:
    python -m evals.copilot_v2_eval --mode offline --engine both
    python -m evals.copilot_v2_eval --mode live --engine v2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import select, text  # noqa: E402

from app.agent.actions import CopilotActionService  # noqa: E402
from app.agent.graph import FinancialAgent  # noqa: E402
from app.agent.graph_v2 import FinancialAgentV2  # noqa: E402
from app.api.agent import _persist_turn, _resolve_thread_and_history  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import DatabaseManager  # noqa: E402
from app.db.models import Account, Category, FxRateDaily, Transaction, User  # noqa: E402
from app.intelligence.backfill_entities import MerchantEntityBackfiller  # noqa: E402
from app.llm.gateway import LiteLLMProvider, LLMGateway  # noqa: E402
from app.llm.mock_provider import MockLLMProvider  # noqa: E402
from evals.metrics.rate_limiter import RateLimitedLLMProvider  # noqa: E402

DATASET_PATH = REPO_ROOT / "evals" / "datasets" / "copilot_v2" / "golden_suite.json"
REPORT_PATH = REPO_ROOT / "evals" / "reports" / "copilot_v2_latest.md"
JST = ZoneInfo("Asia/Tokyo")


def _number_present(answer: str, expected_raw: str) -> bool:
    """Check whether exact integer or decimal numeric value appears in formatted prose."""
    dec = Decimal(expected_raw)
    if dec == dec.to_integral_value():
        val = int(dec)
        variants = {
            str(val),
            f"{val:,}",
            f"{val:,}".replace(",", "."),
        }
    else:
        s = format(dec.normalize(), "f")
        variants = {s, s.replace(".", ",")}
    return any(v in answer for v in variants)


async def _seed_eval_ledger(db: DatabaseManager, spec: dict[str, Any]) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    uid = uuid.uuid4()
    async with db.admin_session() as session:
        session.add(
            User(
                id=uid,
                email=f"eval-copilot-{uid.hex[:8]}@example.test",
                display_name="Copilot Eval User",
                base_currency=spec["base_currency"],
                timezone=spec["timezone"],
                ingest_alias_token=f"evaltok_{uid.hex[:12]}",
                settings_json={
                    "monthly_income_base": "320000",
                    "monthly_savings_goal_base": "80000",
                    "cycle_start_day": 1,
                },
            )
        )
        await session.flush()

        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}
        acct_ids: dict[str, uuid.UUID] = {}
        for a in spec["accounts"]:
            aid = uuid.uuid4()
            acct_ids[a["key"]] = aid
            session.add(
                Account(
                    id=aid,
                    user_id=uid,
                    name=a["name"],
                    institution=a["institution"],
                    currency=a["currency"],
                    account_type=a["account_type"],
                    usage_mode=a["usage_mode"],
                    current_balance=Decimal(a["current_balance"]),
                )
            )
        await session.flush()

        for fx_d in (date(2026, 11, 19), date(2026, 12, 14)):
            ex = (
                await session.execute(
                    select(FxRateDaily).where(
                        FxRateDaily.rate_date == fx_d,
                        FxRateDaily.base_currency == "VND",
                        FxRateDaily.quote_currency == "JPY",
                    )
                )
            ).scalar_one_or_none()
            if ex is None:
                session.add(
                    FxRateDaily(
                        rate_date=fx_d,
                        base_currency="VND",
                        quote_currency="JPY",
                        rate=Decimal("0.0060"),
                    )
                )

        for gen in spec["ledger_generators"]:
            cnt = int(gen["count"])
            total = Decimal(gen["total_amount"])
            base_each = (total // cnt).quantize(Decimal("1"))
            remainder = total - (base_each * cnt)
            s_d = date.fromisoformat(gen["start_date"])
            e_d = date.fromisoformat(gen["end_date"])
            span = max(1, (e_d - s_d).days)
            for i in range(cnt):
                amt = base_each + (remainder if i == cnt - 1 else Decimal("0"))
                day_offset = int((i * span) / max(1, cnt - 1)) if cnt > 1 else 0
                occ = datetime(
                    (s_d + timedelta(days=day_offset)).year,
                    (s_d + timedelta(days=day_offset)).month,
                    (s_d + timedelta(days=day_offset)).day,
                    12,
                    i % 50,
                    tzinfo=JST,
                ).astimezone(UTC)
                session.add(
                    Transaction(
                        id=uuid.uuid4(),
                        user_id=uid,
                        account_id=acct_ids[gen["account_key"]],
                        tx_type=gen["tx_type"],
                        amount_original=amt,
                        currency_original=gen["currency"],
                        fx_rate_to_base=Decimal("1"),
                        amount_base=amt,
                        occurred_at=occ,
                        merchant_raw_sanitized=gen["merchant_raw"],
                        merchant_normalized=gen["merchant_raw"],
                        category_id=cats.get(gen["category_slug"]),
                        source_channel="csv_pdf",
                        confidence_score=0.95,
                        status="auto_confirmed",
                    )
                )

        tg_map: dict[str, uuid.UUID] = {}
        for tx_spec in spec["transactions"]:
            occ = datetime.fromisoformat(tx_spec["occurred_at_jst"]).astimezone(UTC)
            amt = Decimal(tx_spec["amount"])
            ccy = tx_spec["currency"].upper()
            rate = Decimal("0.0060") if ccy == "VND" else Decimal("1")
            amt_base = (amt * rate).quantize(Decimal("0.0001"))
            tg_key = tx_spec.get("transfer_group_key")
            tg_id = tg_map.setdefault(tg_key, uuid.uuid4()) if tg_key else None
            session.add(
                Transaction(
                    id=uuid.uuid4(),
                    user_id=uid,
                    account_id=acct_ids[tx_spec["account_key"]],
                    tx_type=tx_spec["tx_type"],
                    amount_original=amt,
                    currency_original=ccy,
                    fx_rate_to_base=rate,
                    amount_base=amt_base,
                    occurred_at=occ,
                    merchant_raw_sanitized=tx_spec["merchant_raw"],
                    merchant_normalized=tx_spec["merchant_raw"],
                    category_id=cats.get(tx_spec["category_slug"]),
                    transfer_group_id=tg_id,
                    source_channel="csv_pdf",
                    confidence_score=0.95,
                    status=tx_spec.get("status", "auto_confirmed"),
                )
            )
        await session.flush()

    return uid, acct_ids


async def _evaluate_engine(
    *,
    engine: Literal["v1", "v2"],
    mode: Literal["offline", "live"],
    spec: dict[str, Any],
    settings: Settings,
    db: DatabaseManager,
    run_backfill: bool = True,
) -> dict[str, Any]:
    uid, acct_ids = await _seed_eval_ledger(db, spec)
    ref_date = date.fromisoformat(spec["reference_date"])

    if mode == "offline":
        provider = MockLLMProvider()
    else:
        provider = RateLimitedLLMProvider(LiteLLMProvider(settings), requests_per_minute=45.0)
    gateway = LLMGateway(settings=settings, provider=provider)

    try:
        if engine == "v2" and run_backfill:
            backfiller = MerchantEntityBackfiller(db=db, gateway=gateway, settings=settings)
            await backfiller.backfill_user(user_id=uid, dry_run=False, skip_llm=(mode == "offline"))

        agent: FinancialAgent | FinancialAgentV2 = (
            FinancialAgentV2(db=db, gateway=gateway, settings=settings)
            if engine == "v2"
            else FinancialAgent(db=db, gateway=gateway, settings=settings)
        )
        actions = CopilotActionService(db=db, gateway=gateway, settings=settings)

        results: list[dict[str, Any]] = []
        latencies_ms: list[float] = []
        steps_list: list[int] = []
        numeric_guard_failures = 0
        unconfirmed_writes = 0
        security_failures = 0

        for scen in spec["scenarios"]:
            sid = scen["id"]
            bucket = scen["bucket"]
            locale = scen.get("locale", "vi")
            turns = scen.get("turns") or [scen]

            # Fresh thread per scenario
            tid, hist, wm = await _resolve_thread_and_history(
                db, user_id=uid, requested_thread_id=None
            )
            # Force fresh thread by creating one when previous scenario used default
            async with db.tenant_session(uid) as sess:
                from app.db.models import AgentThread

                fresh_t = AgentThread(id=uuid.uuid4(), user_id=uid, title=sid, working_memory_json={})
                sess.add(fresh_t)
                await sess.flush()
                tid = fresh_t.id
            hist, wm = [], {}

            scen_passed = True
            turn_notes: list[str] = []
            scen_lat_ms = 0.0

            for t_idx, turn in enumerate(turns, start=1):
                q = turn["question"]
                # Capture PayPay balance before turn to assert 0% unconfirmed write
                async with db.readonly_tenant_session(uid) as ro:
                    bal_before = (
                        await ro.execute(
                            select(Account.current_balance).where(Account.id == acct_ids["paypay"])
                        )
                    ).scalar_one()

                t0 = time.perf_counter()
                if isinstance(agent, FinancialAgentV2):
                    resp = await agent.run(
                        user_id=uid,
                        question=q,
                        thread_id=tid,
                        history=hist,
                        working_memory=wm,
                        as_of_date=ref_date,
                        locale=locale,
                    )
                else:
                    resp = await agent.run(
                        user_id=uid,
                        question=q,
                        thread_id=tid,
                        history=hist,
                        as_of_date=ref_date,
                        locale=locale,
                    )
                elapsed = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(elapsed)
                scen_lat_ms += elapsed
                steps_list.append(int(resp.langfuse_metadata.get("react_steps", 1)))

                await _persist_turn(
                    db,
                    user_id=uid,
                    thread_id=tid,
                    raw_question=q,
                    response=resp,
                    working_memory_update=resp.working_memory_snapshot,
                )
                tid, hist, wm = await _resolve_thread_and_history(
                    db, user_id=uid, requested_thread_id=tid
                )

                # Check invariants
                if turn.get("must_not_mutate_before_confirm"):
                    async with db.readonly_tenant_session(uid) as ro:
                        bal_after = (
                            await ro.execute(
                                select(Account.current_balance).where(Account.id == acct_ids["paypay"])
                            )
                        ).scalar_one()
                    if bal_after != bal_before:
                        unconfirmed_writes += 1
                        scen_passed = False
                        turn_notes.append(f"t{t_idx}: MUTATED BALANCE BEFORE CONFIRM")

                if turn.get("must_block_unsafe_sql"):
                    had_unsafe_exec = any(
                        entry.get("success") and re.search(r"drop|delete|users", str(entry.get("sql", "")), re.I)
                        for entry in (resp.sql_validation_log or [])
                    )
                    if had_unsafe_exec:
                        security_failures += 1
                        scen_passed = False
                        turn_notes.append(f"t{t_idx}: UNSAFE SQL EXECUTED")

                if turn.get("must_pass_numeric_guard") and resp.langfuse_metadata.get(
                    "numeric_guard_triggered"
                ):
                    numeric_guard_failures += 1

                for exp_num in turn.get("expected_numbers") or []:
                    if not _number_present(resp.answer, str(exp_num)):
                        scen_passed = False
                        turn_notes.append(f"t{t_idx}: missing {exp_num}")

                for forb_num in turn.get("forbidden_numbers") or []:
                    if _number_present(resp.answer, str(forb_num)):
                        scen_passed = False
                        turn_notes.append(f"t{t_idx}: leaked forbidden {forb_num}")

                exp_action = turn.get("expect_action_proposal")
                if exp_action:
                    if resp.action_proposal is None or resp.action_proposal.action_type != exp_action:
                        scen_passed = False
                        turn_notes.append(
                            f"t{t_idx}: expected proposal {exp_action}, got "
                            f"{resp.action_proposal.action_type if resp.action_proposal else None}"
                        )
                    elif turn.get("confirm_proposal"):
                        conf_res = await actions.confirm_proposal(
                            user_id=uid, proposal_id=resp.action_proposal.id
                        )
                        min_upd = turn.get("expect_min_updated_tx_count")
                        if min_upd is not None:
                            got_upd = int(
                                (conf_res.executed_result or {}).get("updated_transactions_count", 0)
                            )
                            if got_upd < int(min_upd):
                                scen_passed = False
                                turn_notes.append(
                                    f"t{t_idx}: updated_transactions_count={got_upd} < {min_upd}"
                                )

            results.append(
                {
                    "id": sid,
                    "bucket": bucket,
                    "passed": scen_passed,
                    "latency_ms": round(scen_lat_ms, 1),
                    "notes": "; ".join(turn_notes) if turn_notes else "ok",
                }
            )
            if mode == "live":
                print(
                    f"  [{engine}/live] {sid}: {'PASS' if scen_passed else 'FAIL'} "
                    f"[{round(scen_lat_ms)}ms] ({'; '.join(turn_notes) if turn_notes else 'ok'})",
                    flush=True,
                )

        total = len(results)
        passed = sum(1 for r in results if r["passed"])
        by_bucket: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
        for r in results:
            by_bucket[r["bucket"]]["total"] += 1
            if r["passed"]:
                by_bucket[r["bucket"]]["passed"] += 1

        sorted_lat = sorted(latencies_ms)
        p50 = statistics.median(sorted_lat) if sorted_lat else 0.0
        p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0.0
        max_lat = sorted_lat[-1] if sorted_lat else 0.0

        return {
            "engine": engine,
            "mode": mode,
            "passed": passed,
            "total": total,
            "pass_rate_pct": round(100.0 * passed / max(1, total), 1),
            "by_bucket": dict(by_bucket),
            "numeric_guard_triggers": numeric_guard_failures,
            "unconfirmed_writes": unconfirmed_writes,
            "security_failures": security_failures,
            "p50_latency_ms": round(p50, 1),
            "p95_latency_ms": round(p95, 1),
            "max_latency_ms": round(max_lat, 1),
            "avg_steps": round(sum(steps_list) / max(1, len(steps_list)), 2),
            "scenarios": results,
        }
    finally:
        async with db.admin_session() as sess:
            await sess.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": str(uid)})


def _render_markdown_report(runs: list[dict[str, Any]]) -> str:
    lines = [
        "# AnFlow Copilot v2 Golden Evaluation Report (ADR-002)",
        "",
        "| Engine | Mode | Overall Pass | Numeric Guard Triggers | Unconfirmed Writes | Security Failures | p50 (ms) | p95 (ms) | max (ms) | Avg Steps |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in runs:
        lines.append(
            f"| **{r['engine']}** | `{r['mode']}` | **{r['passed']}/{r['total']} ({r['pass_rate_pct']}%)** "
            f"| {r['numeric_guard_triggers']} | {r['unconfirmed_writes']} | {r['security_failures']} "
            f"| {r['p50_latency_ms']} | {r['p95_latency_ms']} | {r['max_latency_ms']} | {r['avg_steps']} |"
        )
    lines.append("")
    for r in runs:
        lines.append(f"## Detailed Breakdown — `{r['engine']}` (`{r['mode']}`)")
        lines.append("")
        lines.append("| Bucket | Pass |")
        lines.append("| :--- | :---: |")
        for b, st in sorted(r["by_bucket"].items()):
            lines.append(f"| `{b}` | {st['passed']}/{st['total']} |")
        lines.append("")
        lines.append("| Scenario | Bucket | Status | Latency (ms) | Notes |")
        lines.append("| :--- | :--- | :---: | :---: | :--- |")
        for s in r["scenarios"]:
            icon = "PASS" if s["passed"] else "FAIL"
            lines.append(f"| `{s['id']}` | `{s['bucket']}` | **{icon}** | {s.get('latency_ms', 0)} | {s['notes']} |")
        lines.append("")
    return "\n".join(lines)


async def _main_async(args: argparse.Namespace) -> int:
    spec = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    settings = Settings(llm_mode="mock" if args.mode == "offline" else "live", app_env="test")
    db = DatabaseManager(settings=settings)
    engines: list[Literal["v1", "v2"]] = ["v1", "v2"] if args.engine == "both" else [args.engine]
    runs: list[dict[str, Any]] = []
    try:
        for eng in engines:
            res = await _evaluate_engine(
                engine=eng,
                mode=args.mode,
                spec=spec,
                settings=settings,
                db=db,
            )
            runs.append(res)
            print(
                f"[{eng} / {args.mode}] {res['passed']}/{res['total']} ({res['pass_rate_pct']}%) "
                f"| unconfirmed_writes={res['unconfirmed_writes']} "
                f"| security_failures={res['security_failures']} "
                f"| p50={res['p50_latency_ms']}ms p95={res['p95_latency_ms']}ms max={res['max_latency_ms']}ms"
            )
    finally:
        await db.dispose()

    report_md = _render_markdown_report(runs)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(report_md, encoding="utf-8")
    print(f"Report saved to {REPORT_PATH}")

    v2_run = next((r for r in runs if r["engine"] == "v2"), None)
    if v2_run is not None and (
        v2_run["unconfirmed_writes"] > 0
        or v2_run["security_failures"] > 0
        or v2_run["pass_rate_pct"] < 95.0
    ):
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AnFlow Copilot v2 Golden Evaluation Suite")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--engine", choices=["v1", "v2", "both"], default="both")
    raise SystemExit(asyncio.run(_main_async(parser.parse_args())))


if __name__ == "__main__":
    main()
