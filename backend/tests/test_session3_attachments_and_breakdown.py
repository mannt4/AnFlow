"""Session 3 Backend DoD Tests:
1. `POST /api/v1/agent/attachments/propose` — single receipt image (Propose -> DB untouched ->
   Confirm -> DB saved & idempotent; `non_financial` cleanly rejected; >1 image & Excel rejected).
2. `POST /api/v1/agent/attachments/propose` — PayPay CSV statement (Propose returns exact
   Decimal real expenses, filtered non-expense/points count & ambiguous merchants -> DB untouched ->
   Confirm with `category_overrides` saves transactions + learns into `user_rules` &
   `category_memory`
   + idempotent; Cancel deletes staging job & leaves DB untouched).
3. `GET /api/v1/ledger/spending-breakdown?period=current_cycle|previous_cycle` — exact `Asia/Tokyo`
   + `payday_day` cycle bounds, Decimal-exact `categories`, strict exclusion of transfers, top-ups,
   card repayments, investment savings, P2P settlements, and `occasional_trip` accounts.
4. Strict PostgreSQL RLS isolation: Tenant B cannot confirm/cancel Tenant A's attachment proposals
   or read Tenant A's staged `IngestJob`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.agent.actions import CHAT_STATEMENT_STAGING_JOB_TYPE
from app.core.database import DatabaseManager
from app.db.models import (
    Account,
    AgentActionProposal,
    Category,
    CategoryMemory,
    IngestJob,
    Transaction,
    User,
    UserRule,
)


async def _auth_headers(api_client: AsyncClient, user_id: uuid.UUID) -> dict[str, str]:
    resp = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_id)})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _make_mock_jpeg(payload: dict[str, object]) -> bytes:
    return b"\xff\xd8\xff\xe0ANFLOW_MOCK_JSON:" + json.dumps(payload).encode("utf-8")


# ---------------------------------------------------------------------------
# 1. Single Receipt Image Attachment Propose-then-Confirm
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_attachment_single_receipt_propose_confirm_idempotent_and_non_financial(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Create a liquid wallet so Safe-to-Spend & balance updates deterministically
    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers_a,
        json={
            "name": "PayPay Wallet",
            "institution": "PayPay",
            "currency": "JPY",
            "account_type": "e_wallet",
            "current_balance": "30000",
        },
    )
    assert acct_resp.status_code == 201

    # 1a. Non-financial image -> cleanly rejected, 0 proposals & 0 transactions!
    non_fin_jpg = _make_mock_jpeg(
        {
            "source_channel": "receipt_photo",
            "is_financial_document": False,
            "extraction_notes": "non_financial",
            "items": [],
        }
    )
    rej_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi"},
        files=[("files", ("selfie.jpg", non_fin_jpg, "image/jpeg"))],
    )
    assert rej_resp.status_code == 200
    rej_body = rej_resp.json()
    assert rej_body["action_proposal"] is None
    assert rej_body["tool_name"] == "attachment_receipt_non_financial"
    assert "không phải hóa đơn" in rej_body["answer"].lower()

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
        assert len((await ro.execute(select(AgentActionProposal))).scalars().all()) == 0

    # 1b. Multi-image upload -> HTTP 422 (strictly 1 image = 1 receipt)
    multi_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        files=[
            ("files", ("r1.jpg", non_fin_jpg, "image/jpeg")),
            ("files", ("r2.jpg", non_fin_jpg, "image/jpeg")),
        ],
    )
    assert multi_resp.status_code == 422

    # 1c. Excel (.xlsx) upload -> HTTP 422
    xlsx_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        files=[
            (
                "files",
                (
                    "bank.xlsx",
                    b"PK\x03\x04fake-excel-payload",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            )
        ],
    )
    assert xlsx_resp.status_code == 422

    # 1d. Valid single receipt image -> Propose ONLY (DB untouched!)
    receipt_jpg = _make_mock_jpeg(
        {
            "source_channel": "receipt_photo",
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "1480",
                    "currency": "JPY",
                    "occurred_at": "2026-04-08T12:30:00+09:00",
                    "merchant": "7-ELEVEN SHIBUYA",
                    "category_hint": "convenience_store",
                    "confidence": 0.96,
                }
            ],
        }
    )
    prop_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "caption": "Bữa trưa ở konbini", "as_of_date": "2026-04-10"},
        files=[("files", ("konbini.jpg", receipt_jpg, "image/jpeg"))],
    )
    assert prop_resp.status_code == 200
    prop_body = prop_resp.json()
    proposal = prop_body["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "log_transaction"
    assert proposal["status"] == "pending"
    assert Decimal(proposal["preview"]["amount_original"]) == Decimal("1480.0000")
    assert proposal["preview"]["merchant"] == "7-ELEVEN SHIBUYA"
    assert proposal["preview"]["category_slug"] == "convenience_store"
    # Safe-to-Spend before -> after reflects -1480 JPY
    assert Decimal(proposal["preview"]["safe_to_spend_after_total"]) == (
        Decimal(proposal["preview"]["safe_to_spend_before_total"]) - Decimal("1480.0000")
    )

    # Verify DB transactions table is STILL empty before Confirm!
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0

    # 1e. Confirm -> transaction persisted with source_channel='receipt_photo'
    conf_1 = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_1.status_code == 200
    c1_body = conf_1.json()
    assert c1_body["already_confirmed"] is False
    assert c1_body["proposal"]["status"] == "confirmed"

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        txs = list((await ro.execute(select(Transaction))).scalars().all())
        assert len(txs) == 1
        assert txs[0].merchant_raw_sanitized == "7-ELEVEN SHIBUYA"
        assert txs[0].amount_original == Decimal("1480.0000")
        assert txs[0].source_channel == "receipt_photo"

    # 1f. Repeat Confirm -> 100% idempotent (0 duplicate rows!)
    conf_2 = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_2.status_code == 200
    assert conf_2.json()["already_confirmed"] is True

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 1


# ---------------------------------------------------------------------------
# 2. PayPay CSV Statement Propose -> Confirm with Category Overrides & Cancel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_attachment_paypay_csv_propose_confirm_overrides_and_cancel(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Seed PayPay wallet account so PayPay top-ups resolve cleanly as ewallet_topup
    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers_a,
        json={
            "name": "PayPay",
            "institution": "PayPay",
            "currency": "JPY",
            "account_type": "e_wallet",
            "current_balance": "20000",
        },
    )
    assert acct_resp.status_code == 201

    paypay_csv = (
        b"Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),Amount Outgoing Overseas,"
        b"Currency,Exchange Rate (Yen),Transaction Type,Business Name,Method,Transaction ID\n"
        b"2026/04/02 12:15:00,680,-,-,-,-,Payment,Seven-Eleven Shibuya,PayPay Balance,PP001\n"
        b"2026/04/03 18:40:00,1200,-,-,-,-,Payment,KOBAYASHI SHOTEN SHIBUYA,PayPay Balance,PP002\n"
        b"2026/04/04 19:10:00,950,-,-,-,-,Payment,KOBAYASHI SHOTEN SHIBUYA,PayPay Balance,PP003\n"
        b"2026/04/05 09:00:00,-,10000,-,-,-,Top-Up,MUFG Bank Top-Up,Bank Account,PP004\n"
        b"2026/04/05 09:01:00,-,15,-,-,-,Points Balance earned,PayPay Points,PayPay Points,PP005\n"
    )

    # 2a. Propose CSV import -> check exact Decimal counts & ambiguous merchants; DB untouched!
    prop_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-04-10"},
        files=[("files", ("paypay_202604.csv", paypay_csv, "text/csv"))],
    )
    assert prop_resp.status_code == 200
    body = prop_resp.json()
    proposal = body["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "import_statement"
    assert proposal["status"] == "pending"

    preview = proposal["preview"]
    # Real expenses: 680 + 1200 + 950 = 2830 JPY (3 rows)
    assert preview["true_expense_count"] == 3
    assert Decimal(preview["true_expense_total_base"]) == Decimal("2830.0000")
    # Filtered non-expense rows: Top-Up (1) + Points earned (1) = 2
    assert preview["filtered_non_expense_count"] >= 2
    assert preview["skipped_points_count"] == 1

    ambig = preview["ambiguous_merchants"]
    assert len(ambig) >= 1
    assert ambig[0]["merchant_key"] == "kobayashi shoten shibuya"
    assert ambig[0]["tx_count"] == 2
    assert Decimal(ambig[0]["total_amount_base"]) == Decimal("2150.0000")

    # Transactions table MUST still have 0 rows prior to Confirm!
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
        staged_jobs = list(
            (
                await ro.execute(
                    select(IngestJob).where(IngestJob.job_type == CHAT_STATEMENT_STAGING_JOB_TYPE)
                )
            )
            .scalars()
            .all()
        )
        assert len(staged_jobs) == 1

    # 2b. Confirm with category_overrides -> DB imports rows & learns into UserRule + CategoryMemory
    conf_resp = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
        json={"category_overrides": {"kobayashi shoten shibuya": "groceries"}},
    )
    assert conf_resp.status_code == 200
    conf_body = conf_resp.json()
    assert conf_body["already_confirmed"] is False
    assert conf_body["proposal"]["status"] == "confirmed"
    assert conf_body["executed_result"]["imported_transactions_count"] == 4  # 3 expenses + 1 top-up
    assert conf_body["executed_result"]["category_overrides_applied"] == 2
    assert conf_body["executed_result"]["rules_learned_count"] == 1
    assert conf_body["executed_result"]["memories_learned_count"] == 1

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
        txs = list((await ro.execute(select(Transaction))).scalars().all())
        assert len(txs) == 4
        koba_txs = [t for t in txs if "KOBAYASHI SHOTEN" in t.merchant_raw_sanitized.upper()]
        assert len(koba_txs) == 2
        assert all(
            t.category_id is not None and cats.get(t.category_id) == "groceries" for t in koba_txs
        )

        # Verify UserRule & CategoryMemory learned!
        rules = list((await ro.execute(select(UserRule))).scalars().all())
        assert any(
            "kobayashi shoten" in str(r.match_condition_json.get("merchant_contains", "")).lower()
            and r.target_category_id is not None
            and cats.get(r.target_category_id) == "groceries"
            for r in rules
        )
        mems = list((await ro.execute(select(CategoryMemory))).scalars().all())
        assert any(
            "kobayashi shoten" in m.merchant_text.lower() and cats.get(m.category_id) == "groceries"
            for m in mems
        )

    # Repeat confirm is idempotent
    conf_repeat = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_repeat.status_code == 200
    assert conf_repeat.json()["already_confirmed"] is True

    # 2c. Cancel on a second statement proposal -> deletes staging job & writes 0 new transactions
    csv_2 = (
        b"Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),Amount Outgoing Overseas,"
        b"Currency,Exchange Rate (Yen),Transaction Type,Business Name,Method,Transaction ID\n"
        b"2026/04/06 13:00:00,2500,-,-,-,-,Payment,UNCONFIRMED STORE,PayPay Balance,PP099\n"
    )
    p2_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-04-10"},
        files=[("files", ("paypay_cancel_test.csv", csv_2, "text/csv"))],
    )
    assert p2_resp.status_code == 200
    p2_id = p2_resp.json()["action_proposal"]["id"]
    p2_staging_id = p2_resp.json()["action_proposal"]["payload"]["staging_job_id"]

    cancel_resp = await api_client.post(
        f"/api/v1/agent/actions/{p2_id}/cancel",
        headers=headers_a,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Staging job was deleted and transaction count did NOT change (still 4)
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 4
        deleted_job = (
            await ro.execute(select(IngestJob).where(IngestJob.id == uuid.UUID(p2_staging_id)))
        ).scalar_one_or_none()
        assert deleted_job is None

    # Confirming cancelled proposal returns 409 Conflict
    conf_cancelled = await api_client.post(
        f"/api/v1/agent/actions/{p2_id}/confirm",
        headers=headers_a,
    )
    assert conf_cancelled.status_code == 409


# ---------------------------------------------------------------------------
# 3. Cycle-Aware Spending Breakdown (Asia/Tokyo + payday_day + Exclusions)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_spending_breakdown_cycle_periods_tokyo_boundary_and_exclusions(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    async with db_manager.tenant_session(user_a.id) as session:
        u_row = (await session.execute(select(User).where(User.id == user_a.id))).scalar_one()
        u_row.timezone = "Asia/Tokyo"
        u_row.base_currency = "JPY"
        u_row.settings_json = {
            "cycle_start_day": 25,
            "monthly_income": "300000",
            "budget_mode": "paycheck_cycle",
            "onboarding_completed": True,
        }

        daily_acct = Account(
            user_id=user_a.id,
            name="MUFG Daily",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            usage_mode="daily",
            current_balance=Decimal("200000"),
        )
        trip_acct = Account(
            user_id=user_a.id,
            name="TPBank VN Trip",
            institution="TPBank",
            currency="JPY",
            account_type="bank",
            usage_mode="occasional_trip",
            current_balance=Decimal("50000"),
        )
        session.add_all([daily_acct, trip_acct])
        await session.flush()

        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}

        # With payday_day=25 and as_of_date=2026-04-10:
        # - current_cycle = 2026-03-25 .. 2026-04-24 (JST)
        # - previous_cycle = 2026-02-25 .. 2026-03-24 (JST)
        session.add_all(
            [
                # 1. JST boundary: 2026-03-24T15:30:00Z == 2026-03-25T00:30:00+09:00 -> CURRENT
                # CYCLE!
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("3000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("3000"),
                    occurred_at=datetime(2026, 3, 24, 15, 30, tzinfo=UTC),
                    merchant_raw_sanitized="LATE NIGHT RAMEN",
                    category_id=cats["food_dining"],
                    source_channel="quick_text",
                    status="auto_confirmed",
                ),
                # 2. Current cycle groceries: 7000 JPY (total real current = 10000 JPY)
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("7000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("7000"),
                    occurred_at=datetime(2026, 4, 2, 10, 0, tzinfo=UTC),
                    merchant_raw_sanitized="AEON SUPERMARKET",
                    category_id=cats["groceries"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 3. Excluded: transfer (card repayment) in current cycle
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="transfer",
                    amount_original=Decimal("45000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("45000"),
                    occurred_at=datetime(2026, 4, 3, 10, 0, tzinfo=UTC),
                    merchant_raw_sanitized="PAYPAY CARD REPAYMENT",
                    category_id=cats["card_repayment"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 4. Excluded: ewallet_topup even if tagged expense
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("10000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("10000"),
                    occurred_at=datetime(2026, 4, 4, 10, 0, tzinfo=UTC),
                    merchant_raw_sanitized="PAYPAY CHARGE",
                    category_id=cats["ewallet_topup"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 5. Excluded: investment_savings
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("33333"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("33333"),
                    occurred_at=datetime(2026, 4, 5, 10, 0, tzinfo=UTC),
                    merchant_raw_sanitized="SBI NISA",
                    category_id=cats["investment_savings"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 6. Excluded: p2p_settlement
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("2000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("2000"),
                    occurred_at=datetime(2026, 4, 5, 11, 0, tzinfo=UTC),
                    merchant_raw_sanitized="SPLIT DINNER P2P",
                    category_id=cats["p2p_settlement"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 7. Excluded: occasional_trip account expense
                Transaction(
                    user_id=user_a.id,
                    account_id=trip_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("15000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("15000"),
                    occurred_at=datetime(2026, 4, 6, 10, 0, tzinfo=UTC),
                    merchant_raw_sanitized="SAIGON HOTEL",
                    category_id=cats["travel"],
                    source_channel="csv_pdf",
                    status="auto_confirmed",
                ),
                # 8. JST boundary: 2026-03-24T14:30:00Z == 2026-03-24T23:30:00+09:00 -> PREVIOUS
                # CYCLE!
                Transaction(
                    user_id=user_a.id,
                    account_id=daily_acct.id,
                    tx_type="expense",
                    amount_original=Decimal("4500"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1"),
                    amount_base=Decimal("4500"),
                    occurred_at=datetime(2026, 3, 24, 14, 30, tzinfo=UTC),
                    merchant_raw_sanitized="UNIQLO SHINJUKU",
                    category_id=cats["shopping"],
                    source_channel="email",
                    status="auto_confirmed",
                ),
            ]
        )

    # Current cycle check
    cur_resp = await api_client.get(
        "/api/v1/ledger/spending-breakdown",
        headers=headers_a,
        params={"period": "current_cycle", "as_of_date": "2026-04-10"},
    )
    assert cur_resp.status_code == 200
    cur = cur_resp.json()
    assert cur["period"] == "current_cycle"
    assert cur["cycle_start_date"] == "2026-03-25"
    assert cur["cycle_end_date"] == "2026-04-24"
    assert Decimal(cur["total_spent_base"]) == Decimal("10000.0000")
    assert cur["excluded_trip_accounts_count"] == 1
    assert cur["excluded_non_expense_count"] >= 4
    assert len(cur["categories"]) == 2
    # Sorted descending by total_base: groceries (7000, 70%) then food_dining (3000, 30%)
    assert cur["categories"][0]["category_slug"] == "groceries"
    assert Decimal(cur["categories"][0]["total_base"]) == Decimal("7000.0000")
    assert Decimal(cur["categories"][0]["share_pct"]) == Decimal("70.00")
    assert cur["categories"][0]["tx_count"] == 1
    assert cur["categories"][0]["name_vi"]
    assert cur["categories"][0]["name_en"]
    assert cur["categories"][1]["category_slug"] == "food_dining"
    assert Decimal(cur["categories"][1]["total_base"]) == Decimal("3000.0000")
    assert Decimal(cur["categories"][1]["share_pct"]) == Decimal("30.00")

    # Previous cycle check
    prev_resp = await api_client.get(
        "/api/v1/ledger/spending-breakdown",
        headers=headers_a,
        params={"period": "previous_cycle", "as_of_date": "2026-04-10"},
    )
    assert prev_resp.status_code == 200
    prev = prev_resp.json()
    assert prev["period"] == "previous_cycle"
    assert prev["cycle_start_date"] == "2026-02-25"
    assert prev["cycle_end_date"] == "2026-03-24"
    assert Decimal(prev["total_spent_base"]) == Decimal("4500.0000")
    assert len(prev["categories"]) == 1
    assert prev["categories"][0]["category_slug"] == "shopping"
    assert Decimal(prev["categories"][0]["share_pct"]) == Decimal("100.00")


# ---------------------------------------------------------------------------
# 4. Strict PostgreSQL RLS Isolation on Attachment Proposals & Staging Jobs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rls_isolation_on_attachment_proposals_and_staging(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, user_b = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)
    headers_b = await _auth_headers(api_client, user_b.id)

    csv_a = (
        b"Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),Amount Outgoing Overseas,"
        b"Currency,Exchange Rate (Yen),Transaction Type,Business Name,Method,Transaction ID\n"
        b"2026/04/02 12:15:00,1500,-,-,-,-,Payment,TENANT A PRIVATE SHOP,PayPay Balance,PP_RLS_1\n"
    )

    prop_a = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        files=[("files", ("tenant_a.csv", csv_a, "text/csv"))],
    )
    assert prop_a.status_code == 200
    proposal_id_a = prop_a.json()["action_proposal"]["id"]

    # Tenant B cannot confirm or cancel Tenant A's statement proposal -> 404
    conf_b = await api_client.post(
        f"/api/v1/agent/actions/{proposal_id_a}/confirm",
        headers=headers_b,
        json={"category_overrides": {"tenant a private shop": "shopping"}},
    )
    assert conf_b.status_code == 404

    cancel_b = await api_client.post(
        f"/api/v1/agent/actions/{proposal_id_a}/cancel",
        headers=headers_b,
    )
    assert cancel_b.status_code == 404

    # Direct DB RLS check: Tenant B sees 0 staged jobs and 0 proposals
    async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
        assert len((await ro_b.execute(select(IngestJob))).scalars().all()) == 0
        assert len((await ro_b.execute(select(AgentActionProposal))).scalars().all()) == 0

    # Tenant A's proposal is still untouched & pending
    async with db_manager.readonly_tenant_session(user_a.id) as ro_a:
        p_row = (
            await ro_a.execute(
                select(AgentActionProposal).where(
                    AgentActionProposal.id == uuid.UUID(proposal_id_a)
                )
            )
        ).scalar_one()
        assert p_row.status == "pending"


# ---------------------------------------------------------------------------
# 5. Chrome-Printed Japanese Bank PDF (MUFG Eco通帳) Stage 2 Multimodal Fallback
#    + Zengin Full-Width Hyphen Card/Remittance Filtering + Pasted Text Statement
# ---------------------------------------------------------------------------


def _make_mock_unextractable_pdf(payload: dict[str, object]) -> bytes:
    """Build a valid 1-page PDF with 0 extractable body text (simulating Chrome CID-font PDF)."""
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return (
        buf.getvalue()
        + b"\n%ANFLOW_MOCK_JSON:"
        + json.dumps(payload, ensure_ascii=False).encode("utf-8")
        + b"\n"
    )


@pytest.mark.asyncio
async def test_mufg_chrome_pdf_multimodal_fallback_and_zengin_hyphen_filtering(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    from app.ingestion.multimodal import _has_meaningful_statement_text, looks_like_delimited_table

    # Chrome Print-to-PDF footer-only text MUST be detected as non-meaningful -> triggers Stage 2
    chrome_footer_only = (
        "2026/12/14 12:35  入出金明細 > 照会結果印刷 - 三菱ＵＦＪ銀行\n"
        "https://directg.s.bk.mufg.jp/refresh?_TRANID=AG004_001&session=9918273\n"
        "Page 1 of 2\n"
        "Copyright(c) MUFG Bank, Ltd. All rights reserved.\n"
    )
    assert _has_meaningful_statement_text(chrome_footer_only) is False
    assert (
        _has_meaningful_statement_text("2026年12月1日 デビット AMAZON.C 4,580円 315,794円") is True
    )

    # Copied plain-text MUFG statement with thousands commas MUST NOT be treated as CSV
    copied_mufg_txt = (
        "2026年12月1日 デビット AMAZON.C 4,580円\n"
        "2026年11月27日 口座振替４ ラクテンカ－ドサ－ビ 19,205円\n"
    )
    assert looks_like_delimited_table(copied_mufg_txt) is False
    assert looks_like_delimited_table("Date,Amount,Merchant\n2026-12-01,4580,AMAZON\n") is True
    assert looks_like_delimited_table("日付\t摘要\t金額\n2026/12/01\tAMAZON\t4580\n") is True

    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Seed MUFG + PayPay accounts so Pillar 2 ewallet_topup / card_repayment resolves cleanly
    for acct_payload in (
        {
            "name": "MUFG Main",
            "institution": "MUFG",
            "currency": "JPY",
            "account_type": "bank",
            "current_balance": "300000",
        },
        {
            "name": "PayPay Wallet",
            "institution": "PayPay",
            "currency": "JPY",
            "account_type": "e_wallet",
            "current_balance": "15000",
        },
    ):
        r = await api_client.post("/api/v1/accounts", headers=headers_a, json=acct_payload)
        assert r.status_code == 201

    mufg_pdf = _make_mock_unextractable_pdf(
        {
            "source_channel": "csv_pdf",
            "is_financial_document": True,
            "items": [
                {
                    "tx_type": "expense",
                    "amount": "4580",
                    "currency": "JPY",
                    "occurred_at": "2026-12-01T00:00:00+09:00",
                    "merchant": "デビット AMAZON.C",
                    "merchant_normalized": "デビット AMAZON.C",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.96,
                },
                {
                    "tx_type": "expense",
                    "amount": "15000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-28T00:00:00+09:00",
                    "merchant": "口座振替 ＲＴＫ ペイペイ",
                    "merchant_normalized": "口座振替 ＲＴＫ ペイペイ",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.95,
                },
                {
                    "tx_type": "expense",
                    "amount": "19205",
                    "currency": "JPY",
                    "occurred_at": "2026-11-27T00:00:00+09:00",
                    "merchant": "口座振替４ ラクテンカ－ドサ－ビ",
                    "merchant_normalized": "口座振替４ ラクテンカ－ドサ－ビ",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.95,
                },
                {
                    "tx_type": "expense",
                    "amount": "26184",
                    "currency": "JPY",
                    "occurred_at": "2026-11-27T00:00:00+09:00",
                    "merchant": "口座振替３ ＰＡＹＰＡＹカ－ド",
                    "merchant_normalized": "口座振替３ ＰＡＹＰＡＹカ－ド",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.95,
                },
                {
                    "tx_type": "expense",
                    "amount": "50000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-26T00:00:00+09:00",
                    "merchant": "口座振替４ ＡＰ（ラクテンシヨウケン",
                    "merchant_normalized": "口座振替４ ＡＰ（ラクテンシヨウケン",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.95,
                },
                {
                    "tx_type": "expense",
                    "amount": "35000",
                    "currency": "JPY",
                    "occurred_at": "2026-11-25T00:00:00+09:00",
                    "merchant": "振込ＩＢ１ カ）デイコミユニケ－シヨンス",
                    "merchant_normalized": "振込ＩＢ１ カ）デイコミユニケ－シヨンス",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.95,
                },
                {
                    "tx_type": "income",
                    "amount": "262804",
                    "currency": "JPY",
                    "occurred_at": "2026-11-25T00:00:00+09:00",
                    "merchant": "給料",
                    "merchant_normalized": "給料",
                    "account_hint": "三菱UFJ銀行",
                    "confidence": 0.98,
                },
            ],
        }
    )

    prop_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-12-14"},
        files=[
            (
                "files",
                (
                    "入出金明細_>_照会結果印刷_-_三菱ＵＦＪ銀行.pdf",
                    mufg_pdf,
                    "application/pdf",
                ),
            )
        ],
    )
    assert prop_resp.status_code == 200
    body = prop_resp.json()
    proposal = body["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "import_statement"
    assert proposal["status"] == "pending"

    preview = proposal["preview"]
    # Filtered non-expenses: PayPay top-up + Rakuten Card (full-width hyphen!) + PayPay Card
    # (full-width hyphen!) + Rakuten Securities = 4
    assert preview["filtered_non_expense_count"] == 4
    assert preview["income_count"] == 1
    # True expenses: AMAZON.C (4580) + DCOM remittance (35000) = 39580 JPY (0% inflated by card
    # repayments/top-ups/NISA!)
    assert preview["true_expense_count"] == 2
    assert Decimal(preview["true_expense_total_base"]) == Decimal("39580.0000")

    # DB still has 0 transactions before Confirm
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0

    # Confirm imports all 7 rows with exact Pillar 2 categories
    conf_resp = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_resp.status_code == 200
    assert conf_resp.json()["executed_result"]["imported_transactions_count"] == 7

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
        txs = list((await ro.execute(select(Transaction))).scalars().all())
        by_amt = {
            t.amount_original: (
                t.tx_type,
                cats.get(t.category_id) if t.category_id is not None else None,
            )
            for t in txs
        }
        assert by_amt[Decimal("19205.0000")] == ("transfer", "card_repayment")
        assert by_amt[Decimal("26184.0000")] == ("transfer", "card_repayment")
        assert by_amt[Decimal("15000.0000")] == ("transfer", "ewallet_topup")
        assert by_amt[Decimal("50000.0000")] == ("transfer", "investment_savings")
        assert by_amt[Decimal("35000.0000")][1] == "family_support"
        assert by_amt[Decimal("262804.0000")][0] == "income"


@pytest.mark.asyncio
async def test_pasted_plain_text_statement_propose_and_confirm(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    pasted_bytes = (
        "2026年12月1日 デビット AMAZON.C 4,580円\n"
        "2026年11月27日 口座振替４ ラクテンカ－ドサ－ビ 19,205円\n"
        "2026年11月26日 デビット SEVEN ELEVEN 680円\n"
    ).encode()

    prop_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-12-14"},
        files=[("files", ("pasted_statement.txt", pasted_bytes, "text/plain; charset=utf-8"))],
    )
    assert prop_resp.status_code == 200
    body = prop_resp.json()
    proposal = body["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "import_statement"

    preview = proposal["preview"]
    # 4580 + 680 = 5260 JPY real expenses; 19205 Rakuten Card filtered out!
    assert preview["true_expense_count"] == 2
    assert Decimal(preview["true_expense_total_base"]) == Decimal("5260.0000")
    assert preview["filtered_non_expense_count"] == 1

    conf_resp = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_resp.status_code == 200
    assert conf_resp.json()["executed_result"]["imported_transactions_count"] == 3
