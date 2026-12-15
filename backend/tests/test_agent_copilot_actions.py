"""Comprehensive tests for Full Action Copilot (Part B DoD):

1. Strict PostgreSQL RLS isolation on `agent_threads`, `agent_messages`, `agent_action_proposals`
   + Safe SQL AST whitelist blocks all 3 tables.
2. Multi-turn follow-up memory ("tháng này" -> "còn tháng trước thì sao?") + thread reset.
3. Parallel 2-month comparison with deterministic Python Decimal `comparison_delta`.
4. `Asia/Tokyo` timezone boundary (2026-03-31T16:00:00Z == 2026-04-01T01:00:00+09:00 JST)
   + `occasional_trip` account exclusion by default & opt-in inclusion.
5. Deterministic Numeric Grounding Guardrail (`verify_grounded_numbers`) catching hallucinated
   numbers from a mocked bad LLM synthesizer and safely falling back with telemetry flag.
6. All 4 Write Tools under Strict Propose-then-Confirm:
   - `log_transaction` (propose -> DB untouched -> confirm -> DB updated -> repeat idempotent)
   - `update_transaction` (single match + merchant memory learned; multi-match clarifies!)
   - `upsert_fixed_obligation` (propose -> confirm -> Safe-to-Spend updated)
   - `update_budget_profile` (propose -> confirm -> `settings_json` & Safe-to-Spend match preview)
   - Cancel leaves DB untouched + rejects confirm (409)
   - Expired (>30m TTL) rejects confirm (410) & auto-marks expired on thread load
7. Voice question transcription endpoint (`/api/v1/agent/transcribe`) with zero raw retention & PII
   scrub.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.agent.graph import FinancialAgent
from app.agent.numeric_guard import verify_grounded_numbers
from app.agent.safe_sql import validate_and_rewrite_sql
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import (
    Account,
    AgentActionProposal,
    AgentMessage,
    AgentThread,
    Category,
    CategoryMemory,
    RecurringObligation,
    Transaction,
    User,
)
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider


async def _auth_headers(api_client: AsyncClient, user_id: uuid.UUID) -> dict[str, str]:
    resp = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_id)})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ---------------------------------------------------------------------------
# 1. Safe SQL AST & Strict RLS Isolation on New Copilot Tables
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked_table",
    ["agent_threads", "agent_messages", "agent_action_proposals"],
)
def test_safe_sql_blocks_all_new_agent_tables(blocked_table: str) -> None:
    """Safe SQL MUST NOT whitelist `agent_threads`, `agent_messages`, or action proposals."""
    res = validate_and_rewrite_sql(f"SELECT * FROM {blocked_table} LIMIT 5")  # noqa: S608
    assert res.valid is False
    assert res.violation_code == "table_not_whitelisted"


@pytest.mark.asyncio
async def test_rls_isolation_on_threads_messages_and_proposals(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Tenant B MUST NOT read, chat into, confirm, or cancel Tenant A's thread or proposal."""
    user_a, user_b = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)
    headers_b = await _auth_headers(api_client, user_b.id)

    # Tenant A creates an account and proposes a log_transaction action
    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers_a,
        json={
            "name": "PayPay",
            "institution": "PayPay",
            "currency": "JPY",
            "account_type": "e_wallet",
            "current_balance": "50000",
        },
    )
    assert acct_resp.status_code == 201

    chat_a = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={
            "question": "Ghi giúp mình bữa trưa 1.200 yên ở Yoshinoya",
            "as_of_date": "2026-04-10",
        },
    )
    assert chat_a.status_code == 200
    body_a = chat_a.json()
    thread_a_id = body_a["thread_id"]
    proposal_a_id = body_a["action_proposal"]["id"]
    assert thread_a_id
    assert proposal_a_id

    # Direct DB RLS check under Tenant B's readonly session -> 0 rows across all 3 tables!
    async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
        assert len((await ro_b.execute(select(AgentThread))).scalars().all()) == 0
        assert len((await ro_b.execute(select(AgentMessage))).scalars().all()) == 0
        assert len((await ro_b.execute(select(AgentActionProposal))).scalars().all()) == 0

    # REST checks: Tenant B cannot see Tenant A's thread or chat into it
    thread_b = await api_client.get("/api/v1/agent/threads/current", headers=headers_b)
    assert thread_b.status_code == 200
    assert thread_b.json()["id"] != thread_a_id
    assert thread_b.json()["messages"] == []

    hijack_chat = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers_b,
        json={"question": "Hello", "thread_id": thread_a_id},
    )
    assert hijack_chat.status_code == 404

    # Tenant B cannot confirm or cancel Tenant A's proposal
    hijack_confirm = await api_client.post(
        f"/api/v1/agent/actions/{proposal_a_id}/confirm",
        headers=headers_b,
    )
    assert hijack_confirm.status_code == 404

    hijack_cancel = await api_client.post(
        f"/api/v1/agent/actions/{proposal_a_id}/cancel",
        headers=headers_b,
    )
    assert hijack_cancel.status_code == 404

    # Verify Tenant A's proposal is still untouched (`pending`)
    thread_a_check = await api_client.get("/api/v1/agent/threads/current", headers=headers_a)
    assert thread_a_check.status_code == 200
    msgs_a = thread_a_check.json()["messages"]
    assert len(msgs_a) == 2
    assert msgs_a[1]["action_proposal"]["status"] == "pending"


# ---------------------------------------------------------------------------
# 2. Multi-Turn Follow-up, Parallel 2-Month Comparison, Reset Thread
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_turn_followup_and_parallel_two_month_comparison(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Multi-turn follow-up ('tháng này' -> 'còn tháng trước?') + parallel comparison delta."""
    user_a, _ = two_test_users
    headers = await _auth_headers(api_client, user_a.id)

    async with db_manager.tenant_session(user_a.id) as session:
        food_cat = (
            await session.execute(select(Category).where(Category.slug == "food_dining"))
        ).scalar_one()
        shop_cat = (
            await session.execute(select(Category).where(Category.slug == "shopping"))
        ).scalar_one()

        # March 2026 spending: ¥9,000 (food ¥6,000 + shopping ¥3,000)
        session.add_all(
            [
                Transaction(
                    user_id=user_a.id,
                    tx_type="expense",
                    amount_original=Decimal("6000.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("6000.0000"),
                    occurred_at=datetime(2026, 3, 12, 3, 0, tzinfo=UTC),  # 12:00 JST
                    merchant_raw_sanitized="ICHIRAN RAMEN",
                    merchant_normalized="Ichiran Ramen",
                    category_id=food_cat.id,
                    source_channel="quick_text",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    tx_type="expense",
                    amount_original=Decimal("3000.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("3000.0000"),
                    occurred_at=datetime(2026, 3, 20, 5, 0, tzinfo=UTC),
                    merchant_raw_sanitized="UNIQLO TOKYO",
                    merchant_normalized="Uniqlo",
                    category_id=shop_cat.id,
                    source_channel="quick_text",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                # April 2026 spending: ¥3,500 (food ¥3,500)
                Transaction(
                    user_id=user_a.id,
                    tx_type="expense",
                    amount_original=Decimal("3500.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("3500.0000"),
                    occurred_at=datetime(2026, 4, 8, 4, 0, tzinfo=UTC),
                    merchant_raw_sanitized="YOSHINOYA SHINJUKU",
                    merchant_normalized="Yoshinoya",
                    category_id=food_cat.id,
                    source_channel="quick_text",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
            ]
        )

    # Turn 1: Current month (April 2026)
    turn1 = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "Chi tiêu tháng này của mình bao nhiêu?", "as_of_date": "2026-04-15"},
    )
    assert turn1.status_code == 200
    t1 = turn1.json()
    assert t1["tool_name"] == "get_spending_breakdown"
    assert t1["data"]["total_net_spending_base"] == "3500.0000"
    assert "¥3,500" in t1["answer"]
    tid = t1["thread_id"]

    # Turn 2: Follow-up ("còn tháng trước thì sao?") uses conversation memory!
    turn2 = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Còn tháng trước thì sao?",
            "thread_id": tid,
            "as_of_date": "2026-04-15",
        },
    )
    assert turn2.status_code == 200
    t2 = turn2.json()
    assert t2["tool_name"] == "get_spending_breakdown"
    assert t2["data"]["start_date"] == "2026-03-01"
    assert t2["data"]["end_date"] == "2026-03-31"
    assert t2["data"]["total_net_spending_base"] == "9000.0000"
    assert "¥9,000" in t2["answer"]

    # Turn 3: Parallel 2-month comparison -> deterministic Python Decimal delta
    turn3 = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "So sánh chi tiêu tháng này với tháng trước",
            "thread_id": tid,
            "as_of_date": "2026-04-15",
        },
    )
    assert turn3.status_code == 200
    t3 = turn3.json()
    assert t3["tool_name"] == "compare_spending_periods"
    delta = t3["data"]["comparison_delta"]
    assert delta["current_period"]["total_net_spending_base"] == "3500.0000"
    assert delta["baseline_period"]["total_net_spending_base"] == "9000.0000"
    assert delta["diff_amount"] == "-5500.0000"
    assert delta["diff_pct"] == "-61.1"
    assert delta["direction"] == "lower"
    assert "¥3,500" in t3["answer"]
    assert "¥9,000" in t3["answer"]
    assert "-¥5,500" in t3["answer"]

    # Thread persistence + Reset thread
    cur = await api_client.get("/api/v1/agent/threads/current", headers=headers)
    assert cur.status_code == 200
    assert cur.json()["id"] == tid
    assert len(cur.json()["messages"]) == 6  # 3 turns x (user + assistant)

    reset_resp = await api_client.post("/api/v1/agent/threads/reset", headers=headers)
    assert reset_resp.status_code == 200
    assert reset_resp.json()["id"] != tid
    assert reset_resp.json()["messages"] == []


# ---------------------------------------------------------------------------
# 3. Asia/Tokyo 01:00 JST Boundary & `occasional_trip` Account Filtering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_asia_tokyo_midnight_boundary_and_trip_account_filtering(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """01:00 JST on Apr 1 (2026-03-31T16:00Z) counts in April; trip accounts excluded by default."""
    user_a, _ = two_test_users
    headers = await _auth_headers(api_client, user_a.id)

    async with db_manager.tenant_session(user_a.id) as session:
        # Ensure user timezone is Asia/Tokyo
        u_row = (await session.execute(select(User).where(User.id == user_a.id))).scalar_one()
        u_row.timezone = "Asia/Tokyo"

        daily_acct = Account(
            user_id=user_a.id,
            name="MUFG Daily",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            usage_mode="daily",
            current_balance=Decimal("100000.0000"),
        )
        trip_acct = Account(
            user_id=user_a.id,
            name="TPBank VN Trip",
            institution="TPBank",
            currency="VND",
            account_type="bank",
            usage_mode="occasional_trip",
            current_balance=Decimal("5000000.0000"),
        )
        session.add_all([daily_acct, trip_acct])
        await session.flush()

        # Tx 1: 2026-03-31 16:00 UTC == 2026-04-01 01:00 JST (MUST belong to April, NOT March!)
        session.add(
            Transaction(
                user_id=user_a.id,
                account_id=daily_acct.id,
                tx_type="expense",
                amount_original=Decimal("2400.0000"),
                currency_original="JPY",
                fx_rate_to_base=Decimal("1.00000000"),
                amount_base=Decimal("2400.0000"),
                occurred_at=datetime(2026, 3, 31, 16, 0, tzinfo=UTC),
                merchant_raw_sanitized="MIDNIGHT RAMEN JST",
                merchant_normalized="Midnight Ramen",
                source_channel="quick_text",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )
        # Tx 2: Trip account expense in April (excluded by default, included when asked about VN
        # trip!)
        session.add(
            Transaction(
                user_id=user_a.id,
                account_id=trip_acct.id,
                tx_type="expense",
                amount_original=Decimal("168000.0000"),
                currency_original="VND",
                fx_rate_to_base=Decimal("0.00595238"),
                amount_base=Decimal("1000.0000"),
                occurred_at=datetime(2026, 4, 5, 3, 0, tzinfo=UTC),
                merchant_raw_sanitized="PHO 24 HANOI",
                merchant_normalized="Pho 24 Hanoi",
                source_channel="quick_text",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )

    # March 2026 must NOT contain the 01:00 JST April 1 transaction!
    mar_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "Chi tiêu tháng 3 bao nhiêu?", "as_of_date": "2026-04-15"},
    )
    assert mar_resp.status_code == 200
    assert mar_resp.json()["data"]["total_net_spending_base"] == "0.0000"

    # April 2026 daily view: includes ¥2,400 JST midnight tx, EXCLUDES ¥1,000 TPBank trip tx!
    apr_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "Chi tiêu tháng này bao nhiêu?", "as_of_date": "2026-04-15"},
    )
    assert apr_resp.status_code == 200
    apr_data = apr_resp.json()["data"]
    assert apr_data["total_net_spending_base"] == "2400.0000"
    assert apr_data["excluded_trip_accounts_count"] == 1

    # Explicitly asking about VN trip / TPBank includes occasional_trip account -> ¥3,400!
    trip_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Chi tiêu tháng này tính cả chuyến đi VN và TPBank bao nhiêu?",
            "as_of_date": "2026-04-15",
        },
    )
    assert trip_resp.status_code == 200
    assert trip_resp.json()["data"]["total_net_spending_base"] == "3400.0000"


# ---------------------------------------------------------------------------
# 4. Numeric Grounding Guardrail (Unit + Live Hallucination Catch & Fallback)
# ---------------------------------------------------------------------------


def test_numeric_grounding_guardrail_unit_checks() -> None:
    """Guardrail accepts exact/rounded grounded equivalents and flags hallucinated amounts."""
    grounded = {
        "safe_to_spend_total": "148500.0000",
        "safe_to_spend_daily": "9900.0000",
        "share_pct": "34.2",
        "amount_vnd": "50887000.0000",
    }
    ok = verify_grounded_numbers(
        "Bạn còn ¥148,500 (khoảng 14.9 man, tương đương ¥9,900/ngày, chiếm 34.2%) và ₫50,887,000.",
        grounded,
    )
    assert ok.passed is True
    assert ok.ungrounded_numbers == []

    bad = verify_grounded_numbers(
        "Bạn còn ¥999,999 và có thể tiêu ¥50,000/ngày (88.5%).",
        grounded,
    )
    assert bad.passed is False
    assert "¥999,999" in bad.ungrounded_numbers
    assert "¥50,000" in bad.ungrounded_numbers
    assert "88.5%" in bad.ungrounded_numbers


@pytest.mark.asyncio
async def test_numeric_guardrail_catches_hallucinated_synthesizer_and_falls_back(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """When LLM Synthesizer hallucinates a number, guardrail catches it & falls back safely."""
    user_a, _ = two_test_users
    async with db_manager.tenant_session(user_a.id) as session:
        session.add(
            Account(
                user_id=user_a.id,
                name="MUFG Main",
                institution="MUFG",
                currency="JPY",
                account_type="bank",
                current_balance=Decimal("100000.0000"),
            )
        )

    # Intercept ONLY `agent_synthesizer` to inject a blatant numeric hallucination
    def _hallucinate_synthesizer(
        _messages: list[dict[str, object]],
        meta: dict[str, object] | None,
    ) -> str | None:
        if meta and meta.get("task") == "agent_synthesizer":
            return "Hôm nay bạn có thể tiêu an toàn ¥888,888/ngày (tổng còn ¥7,777,777)!"
        return None

    mock_provider.register_handler(_hallucinate_synthesizer)
    try:
        agent = FinancialAgent(db=db_manager, gateway=llm_gateway, settings=test_settings)
        resp = await agent.run(
            user_id=user_a.id,
            question="Hôm nay tiêu an toàn được bao nhiêu?",
            as_of_date=date(2026, 4, 21),  # 10 days left in April -> ¥10,000/day, ¥100,000 total
        )
    finally:
        mock_provider.reset()

    assert resp.langfuse_metadata["numeric_guard_triggered"] is True
    assert resp.langfuse_metadata["synthesizer_mode"] == "deterministic_guard_fallback"
    assert "¥888,888" in resp.langfuse_metadata["ungrounded_numbers"]
    assert "¥888,888" not in resp.answer
    assert "¥7,777,777" not in resp.answer
    assert "¥100,000" in resp.answer
    assert "¥10,000" in resp.answer


# ---------------------------------------------------------------------------
# 5. All 4 Write Tools under Strict Propose-then-Confirm (100% HITL)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_four_write_tools_propose_confirm_idempotency_cancel_and_ttl(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify all 4 write tools: DB untouched on propose, exact Decimal on confirm, idempotent,
    cancel,
    TTL.
    """
    user_a, _ = two_test_users
    headers = await _auth_headers(api_client, user_a.id)

    # Seed MUFG liquid account with ¥200,000
    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers,
        json={
            "name": "PayPay Wallet",
            "institution": "PayPay",
            "currency": "JPY",
            "account_type": "e_wallet",
            "current_balance": "200000",
        },
    )
    assert acct_resp.status_code == 201
    acct_id = uuid.UUID(acct_resp.json()["id"])

    # ---- TOOL 1: log_transaction ----
    p1_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Ghi giúp mình bữa trưa 1.200 yên ở Yoshinoya bằng PayPay",
            "as_of_date": "2026-04-21",
        },
    )
    assert p1_resp.status_code == 200
    p1_body = p1_resp.json()
    assert p1_body["tool_badge"] == "action_proposal"
    prop1 = p1_body["action_proposal"]
    assert prop1 is not None
    assert prop1["action_type"] == "log_transaction"
    assert prop1["status"] == "pending"
    assert Decimal(prop1["preview"]["amount_original"]) == Decimal("1200.0000")
    assert Decimal(prop1["preview"]["safe_to_spend_before_total"]) == Decimal("200000.0000")
    assert Decimal(prop1["preview"]["safe_to_spend_after_total"]) == Decimal("198800.0000")

    # CRITICAL INVARIANT: DB MUST BE UNTOUCHED before Confirm!
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
        acct_row = (await ro.execute(select(Account).where(Account.id == acct_id))).scalar_one()
        assert Decimal(acct_row.current_balance) == Decimal("200000.0000")

    # Confirm #1 -> executes transaction & updates balance + Safe-to-Spend!
    c1 = await api_client.post(
        f"/api/v1/agent/actions/{prop1['id']}/confirm",
        headers=headers,
    )
    assert c1.status_code == 200
    c1_body = c1.json()
    assert c1_body["already_confirmed"] is False
    assert c1_body["proposal"]["status"] == "confirmed"
    assert Decimal(c1_body["safe_to_spend"]["safe_to_spend_total"]) == Decimal("198800.0000")

    # Confirm #2 (double-click / retry) -> 100% IDEMPOTENT, ZERO DUPLICATE!
    c1_repeat = await api_client.post(
        f"/api/v1/agent/actions/{prop1['id']}/confirm",
        headers=headers,
    )
    assert c1_repeat.status_code == 200
    assert c1_repeat.json()["already_confirmed"] is True

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        txs = (await ro.execute(select(Transaction))).scalars().all()
        assert len(txs) == 1
        assert Decimal(txs[0].amount_original) == Decimal("1200.0000")
        assert txs[0].merchant_normalized == "Yoshinoya"
        acct_row = (await ro.execute(select(Account).where(Account.id == acct_id))).scalar_one()
        assert Decimal(acct_row.current_balance) == Decimal("198800.0000")

    # ---- TOOL 2: update_transaction (single match + merchant memory + ambiguous clarify) ----
    p2_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Đổi giao dịch Yoshinoya sang danh mục đi chợ",
            "as_of_date": "2026-04-21",
        },
    )
    assert p2_resp.status_code == 200
    prop2 = p2_resp.json()["action_proposal"]
    assert prop2 is not None
    assert prop2["action_type"] == "update_transaction"
    assert prop2["preview"]["after"]["category_slug"] == "groceries"
    assert prop2["preview"]["learn_merchant_memory"] is True

    # Confirm update -> category changes + MerchantMemory recorded!
    c2 = await api_client.post(
        f"/api/v1/agent/actions/{prop2['id']}/confirm",
        headers=headers,
    )
    assert c2.status_code == 200
    assert c2.json()["executed_result"]["category_slug"] == "groceries"
    assert c2.json()["executed_result"]["memory_learned"] is True

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        groceries_cat = (
            await ro.execute(select(Category).where(Category.slug == "groceries"))
        ).scalar_one()
        tx_updated = (await ro.execute(select(Transaction))).scalar_one()
        assert tx_updated.category_id == groceries_cat.id
        memories = (await ro.execute(select(CategoryMemory))).scalars().all()
        assert len(memories) >= 1

    # Ambiguous multi-match clarification check (seed 2 Starbucks txs -> MUST clarify, NOT guess!)
    async with db_manager.tenant_session(user_a.id) as session:
        for day in (10, 12):
            session.add(
                Transaction(
                    user_id=user_a.id,
                    account_id=acct_id,
                    tx_type="expense",
                    amount_original=Decimal("550.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("550.0000"),
                    occurred_at=datetime(2026, 4, day, 3, 0, tzinfo=UTC),
                    merchant_raw_sanitized="STARBUCKS TOKYO",
                    merchant_normalized="Starbucks",
                    source_channel="quick_text",
                    confidence_score=0.95,
                    status="auto_confirmed",
                )
            )
    ambig_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Đổi giao dịch Starbucks sang mua sắm",
            "as_of_date": "2026-04-21",
        },
    )
    assert ambig_resp.status_code == 200
    ambig_body = ambig_resp.json()
    assert ambig_body["intent"] == "clarify"
    assert ambig_body["action_proposal"] is None
    assert len(ambig_body["data"]["candidates"]) == 2

    # ---- TOOL 3: upsert_fixed_obligation ----
    p3_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Thêm tiền nhà 8.5 man mỗi tháng ngày 25",
            "as_of_date": "2026-04-21",
        },
    )
    assert p3_resp.status_code == 200
    prop3 = p3_resp.json()["action_proposal"]
    assert prop3 is not None
    assert prop3["action_type"] == "upsert_fixed_obligation"
    assert Decimal(prop3["preview"]["amount"]) == Decimal("85000.0000")
    assert Decimal(prop3["preview"]["safe_to_spend_after_total"]) == Decimal("113800.0000")

    # DB has 0 obligations before confirm
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(RecurringObligation))).scalars().all()) == 0

    c3 = await api_client.post(
        f"/api/v1/agent/actions/{prop3['id']}/confirm",
        headers=headers,
    )
    assert c3.status_code == 200
    assert Decimal(c3.json()["safe_to_spend"]["safe_to_spend_total"]) == Decimal("113800.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        obs = (await ro.execute(select(RecurringObligation))).scalars().all()
        assert len(obs) == 1
        assert Decimal(obs[0].amount) == Decimal("85000.0000")

    # ---- TOOL 4: update_budget_profile ----
    p4_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Cập nhật lương tháng 30 man ngày 25 và mục tiêu tiết kiệm 5 man",
            "as_of_date": "2026-04-21",
        },
    )
    assert p4_resp.status_code == 200
    prop4 = p4_resp.json()["action_proposal"]
    assert prop4 is not None
    assert prop4["action_type"] == "update_budget_profile"
    expected_after_sts = Decimal(prop4["preview"]["safe_to_spend_after_total"])

    # User settings untouched before confirm
    me_before = (await api_client.get("/api/v1/auth/me", headers=headers)).json()
    assert str(me_before["settings_json"].get("monthly_savings_target", "0")) != "50000.0000"

    c4 = await api_client.post(
        f"/api/v1/agent/actions/{prop4['id']}/confirm",
        headers=headers,
    )
    assert c4.status_code == 200
    assert Decimal(c4.json()["safe_to_spend"]["safe_to_spend_total"]) == expected_after_sts
    me_after = (await api_client.get("/api/v1/auth/me", headers=headers)).json()
    assert Decimal(str(me_after["settings_json"]["monthly_income"])) == Decimal("300000.0000")
    assert Decimal(str(me_after["settings_json"]["monthly_savings_target"])) == Decimal(
        "50000.0000"
    )
    assert int(me_after["settings_json"]["cycle_start_day"]) == 25

    # ---- CANCEL FLOW ----
    p_cancel_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Ghi giúp mình 900 yên ở Lawson",
            "as_of_date": "2026-04-21",
        },
    )
    prop_cancel = p_cancel_resp.json()["action_proposal"]
    assert prop_cancel is not None

    cancel_out = await api_client.post(
        f"/api/v1/agent/actions/{prop_cancel['id']}/cancel",
        headers=headers,
    )
    assert cancel_out.status_code == 200
    assert cancel_out.json()["status"] == "cancelled"

    # Confirming a cancelled proposal MUST fail with 409 Conflict!
    bad_confirm = await api_client.post(
        f"/api/v1/agent/actions/{prop_cancel['id']}/confirm",
        headers=headers,
    )
    assert bad_confirm.status_code == 409

    # ---- EXPIRED TTL (30m) FLOW ----
    p_exp_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Ghi giúp mình 750 yên ở FamilyMart",
            "as_of_date": "2026-04-21",
        },
    )
    prop_exp = p_exp_resp.json()["action_proposal"]
    assert prop_exp is not None
    exp_uuid = uuid.UUID(prop_exp["id"])

    # Backdate expires_at by 35 minutes
    async with db_manager.tenant_session(user_a.id) as session:
        await session.execute(
            update(AgentActionProposal)
            .where(AgentActionProposal.id == exp_uuid)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=35))
        )

    exp_confirm = await api_client.post(
        f"/api/v1/agent/actions/{exp_uuid}/confirm",
        headers=headers,
    )
    assert exp_confirm.status_code == 410

    # Verify expired pending proposal auto-marks as 'expired' when hydrating thread
    p_exp2 = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "Ghi giúp mình 450 yên ở Seven-Eleven", "as_of_date": "2026-04-21"},
    )
    prop_exp2_id = uuid.UUID(p_exp2.json()["action_proposal"]["id"])
    async with db_manager.tenant_session(user_a.id) as session:
        await session.execute(
            update(AgentActionProposal)
            .where(AgentActionProposal.id == prop_exp2_id)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=31))
        )
    hydrated = (await api_client.get("/api/v1/agent/threads/current", headers=headers)).json()
    exp2_msg = next(
        m
        for m in hydrated["messages"]
        if m.get("action_proposal") and m["action_proposal"]["id"] == str(prop_exp2_id)
    )
    assert exp2_msg["action_proposal"]["status"] == "expired"

    # Verify search_transactions & coaching mode via chat
    search_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"question": "Tìm giao dịch ở Yoshinoya", "as_of_date": "2026-04-21"},
    )
    assert search_resp.status_code == 200
    assert search_resp.json()["tool_name"] == "search_transactions"
    assert search_resp.json()["data"]["total_matched"] == 1

    coach_resp = await api_client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={
            "question": "Làm sao để mình tiết kiệm tốt hơn tháng này?",
            "as_of_date": "2026-04-21",
        },
    )
    assert coach_resp.status_code == 200
    coach_body = coach_resp.json()
    assert coach_body["intent"] == "coaching"
    assert "4 việc" not in coach_body["answer"]
    assert "¥" in coach_body["answer"]

    # Verify DB still only has the 3 previously committed txs (Yoshinoya + 2 Starbucks; neither
    # cancelled nor expired!)
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        final_txs = (await ro.execute(select(Transaction))).scalars().all()
        assert len(final_txs) == 3


# ---------------------------------------------------------------------------
# 6. Voice Question Transcription Endpoint (Zero Raw Retention + PII Scrub)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_voice_transcribe_endpoint(
    api_client: AsyncClient,
    two_test_users: tuple[User, User],
) -> None:
    """`/api/v1/agent/transcribe` transcribes voice in RAM and scrubs PII via PrivacyGate."""
    user_a, _ = two_test_users
    headers = await _auth_headers(api_client, user_a.id)

    mock_marker = b"ANFLOW_MOCK_JSON:" + json.dumps(
        {"transcript": "Ghi giúp mình 500 yên ở Lawson thẻ 4532-0151-1283-0366"},
        ensure_ascii=False,
    ).encode("utf-8")

    resp = await api_client.post(
        "/api/v1/agent/transcribe",
        headers=headers,
        files={"file": ("voice.webm", b"RIFF0000" + mock_marker, "audio/webm")},
    )
    assert resp.status_code == 200
    transcript = resp.json()["transcript"]
    assert "Lawson" in transcript
    assert "4532-0151-1283" not in transcript
    assert "[CARD_0366]" in transcript
