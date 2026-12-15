"""Phase 2 Comprehensive Test Suite (ADR-001: Unified Staging Intelligence).

Verifies:
1. 0.0% Preview-vs-Confirm Drift & strictly 0 LLM calls during Confirm (`staging_version=2`
   frozen `resolved_staged_transactions` in `ingest_jobs`).
2. `RESOLUTION_MODE=hybrid` Tier 0a/0b ($0) + Batched Tier 1 LLM Semantic Classifier on unseen
   JP/VN banks, cards, robo-advisors, rent/telecom billers, and ambiguous transfers.
3. 1-tap `role_overrides` + `category_overrides` active learning into `user_rules` +
   `category_memory` -> Month 2 resolves at `$0` (Tier 0a `user_rule`, 0 LLM calls, including
   full-width whitespace variations).
4. 1-to-1 Already-in-Ledger duplicate preview (`already_in_ledger_count`), preserving genuine
   same-day identical-amount purchases, plus `excluded_row_refs` handling.
5. Accent-folded Vietnamese card repayment guardrails, `RESOLUTION_MODE="llm_first"` override,
   and strict PostgreSQL RLS isolation on `role_overrides` confirm.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import DatabaseManager
from app.db.models import Category, CategoryMemory, IngestJob, Transaction, User, UserRule
from app.ingestion.schemas import ExtractedTransactionItem
from app.intelligence.semantic_staging import SemanticResolutionPipeline
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider


async def _auth_headers(api_client: AsyncClient, user_id: uuid.UUID) -> dict[str, str]:
    resp = await api_client.post("/api/v1/auth/dev-token", json={"user_id": str(user_id)})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ---------------------------------------------------------------------------
# 1. Zero Preview-vs-Confirm Drift & 0 LLM Calls on Confirm
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase2_zero_drift_preview_vs_confirm_and_zero_llm_on_confirm(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
    mock_provider: MockLLMProvider,
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    # Seed MUFG bank account
    acct_resp = await api_client.post(
        "/api/v1/accounts",
        headers=headers_a,
        json={
            "name": "MUFG Bank",
            "institution": "MUFG",
            "currency": "JPY",
            "account_type": "bank",
            "current_balance": "500000",
        },
    )
    assert acct_resp.status_code == 201

    # Mixed statement: Seen Tier 0b items + Unseen JP card / robo-advisor / rent / telecom /
    # ambiguous bank transfer / unfamiliar shop.
    mixed_csv = (
        "日付,摘要,支払い金額,預かり金額,差引残高\n"
        "2026/05/01,給与 株式会社テック,,280000,780000\n"
        "2026/05/02,セブン－イレブン 渋谷,680,,779320\n"
        "2026/05/03,口座振替 東京電力,8500,,770820\n"
        "2026/05/04,口座振替 アプラス,45000,,725820\n"
        "2026/05/05,口座振替 ウェルスナビ,30000,,695820\n"
        "2026/05/06,口座振替 大東建託パートナーズ,85000,,610820\n"
        "2026/05/07,口座振替 ＮＴＴファイナンス,6200,,604620\n"
        "2026/05/08,振込 ソニーバンク,20000,,584620\n"
        "2026/05/09,KOBAYASHI SHOTEN SHIBUYA,1200,,583420\n"
    ).encode()

    prop_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-05-15"},
        files=[("files", ("mufg_202605.csv", mixed_csv, "text/csv"))],
    )
    assert prop_resp.status_code == 200
    proposal = prop_resp.json()["action_proposal"]
    assert proposal is not None
    assert proposal["action_type"] == "import_statement"
    preview = proposal["preview"]

    assert preview["resolution_mode"] == "hybrid"
    assert preview["reconciliation"]["gate"] == "green"
    assert preview["tier0_resolved_count"] >= 3
    assert preview["llm_resolved_count"] >= 5

    # True expenses: 7-Eleven (680) + TEPCO (8500) + Daito Kentaku rent (85000) +
    # NTT Finance telecom (6200) + Kobayashi Shoten (1200) = 101,580 JPY.
    # Filtered transfers: APLUS card (45000) + WealthNavi (30000) + Sony Bank (20000).
    assert preview["true_expense_count"] == 5
    assert Decimal(preview["true_expense_total_base"]) == Decimal("101580.0000")
    assert preview["income_count"] == 1
    assert Decimal(preview["income_total_base"]) == Decimal("280000.0000")
    assert preview["filtered_transfers_count"] == 3
    assert preview["already_in_ledger_count"] == 0

    role_keys = [m["merchant_key"] for m in preview["ambiguous_role_merchants"]]
    assert any("ソニーバンク" in k for k in role_keys)
    cat_keys = [m["merchant_key"] for m in preview["ambiguous_merchants"]]
    assert "kobayashi shoten shibuya" in cat_keys

    # Verify frozen v2 staging payload exists & transactions table is STILL untouched
    staging_job_id = uuid.UUID(proposal["payload"]["staging_job_id"])
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
        job = (
            await ro.execute(select(IngestJob).where(IngestJob.id == staging_job_id))
        ).scalar_one()
        assert job.payload_json["staging_version"] == 2
        assert len(job.payload_json["resolved_staged_transactions"]) == 9

    # Confirm WITHOUT overrides -> strictly 0 LLM calls and 0.0000 Preview-vs-Confirm drift!
    calls_before_confirm = mock_provider.call_count
    conf_resp = await api_client.post(
        f"/api/v1/agent/actions/{proposal['id']}/confirm",
        headers=headers_a,
    )
    assert conf_resp.status_code == 200
    assert mock_provider.call_count == calls_before_confirm

    exec_res = conf_resp.json()["executed_result"]
    assert exec_res["imported_transactions_count"] == 9
    assert Decimal(exec_res["committed_true_expense_total_base"]) == Decimal(
        preview["true_expense_total_base"]
    )

    # Cross-check exact DB rows & categories under RLS
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
        txs = list((await ro.execute(select(Transaction))).scalars().all())
        assert len(txs) == 9
        db_expense_sum = sum(
            (Decimal(t.amount_base) for t in txs if t.tx_type == "expense"),
            Decimal("0.0000"),
        )
        assert db_expense_sum == Decimal(preview["true_expense_total_base"])

        by_merch = {t.merchant_raw_sanitized: t for t in txs}
        aplus_tx = next(t for m, t in by_merch.items() if "アプラス" in m)
        assert aplus_tx.tx_type == "transfer"
        assert aplus_tx.category_id is not None and cats[aplus_tx.category_id] == "card_repayment"

        wn_tx = next(t for m, t in by_merch.items() if "ウェルスナビ" in m)
        assert wn_tx.tx_type == "transfer"
        assert wn_tx.category_id is not None and cats[wn_tx.category_id] == "investment_savings"

        rent_tx = next(t for m, t in by_merch.items() if "大東建託" in m)
        assert rent_tx.tx_type == "expense"
        assert rent_tx.category_id is not None and cats[rent_tx.category_id] == "housing_rent"

        ntt_tx = next(t for m, t in by_merch.items() if "ファイナンス" in m)
        assert ntt_tx.tx_type == "expense"
        assert ntt_tx.category_id is not None and cats[ntt_tx.category_id] == "utilities"


# ---------------------------------------------------------------------------
# 2. Role-Flip + Category Override -> Active Learning -> $0 Month 2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase2_role_flip_and_category_override_learns_to_zero_dollar_month2(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
    mock_provider: MockLLMProvider,
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    month1_csv = (
        "日付,摘要,支払い金額,預かり金額,差引残高\n"
        "2026/05/05,振込 ソニーバンク,25000,,275000\n"
        "2026/05/06,KOBAYASHI SHOTEN SHIBUYA,1800,,273200\n"
    ).encode()

    p1_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-05-15"},
        files=[("files", ("mufg_m1.csv", month1_csv, "text/csv"))],
    )
    assert p1_resp.status_code == 200
    prop1 = p1_resp.json()["action_proposal"]
    assert prop1 is not None
    assert len(prop1["preview"]["ambiguous_role_merchants"]) == 1
    assert len(prop1["preview"]["ambiguous_merchants"]) == 1

    sony_key = prop1["preview"]["ambiguous_role_merchants"][0]["merchant_key"]
    koba_key = prop1["preview"]["ambiguous_merchants"][0]["merchant_key"]

    # Confirm Month 1 with 1-tap Role-Flip (transfer -> expense) + category tags!
    calls_before_confirm = mock_provider.call_count
    c1_resp = await api_client.post(
        f"/api/v1/agent/actions/{prop1['id']}/confirm",
        headers=headers_a,
        json={
            "role_overrides": {sony_key: "expense"},
            "category_overrides": {
                sony_key: "housing_rent",
                koba_key: "groceries",
            },
        },
    )
    assert c1_resp.status_code == 200
    # Zero LLM completion calls during Confirm (only deterministic write + local embed learning)
    assert mock_provider.call_count == calls_before_confirm
    c1_res = c1_resp.json()["executed_result"]
    assert c1_res["rules_learned_count"] == 2
    assert c1_res["memories_learned_count"] == 2
    assert Decimal(c1_res["committed_true_expense_total_base"]) == Decimal("26800.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
        txs = list((await ro.execute(select(Transaction))).scalars().all())
        sony_tx = next(t for t in txs if "ソニーバンク" in t.merchant_raw_sanitized)
        koba_tx = next(t for t in txs if "KOBAYASHI" in t.merchant_raw_sanitized)
        assert sony_tx.tx_type == "expense"
        assert sony_tx.category_id is not None and cats[sony_tx.category_id] == "housing_rent"
        assert koba_tx.tx_type == "expense"
        assert koba_tx.category_id is not None and cats[koba_tx.category_id] == "groceries"

        rules = list((await ro.execute(select(UserRule))).scalars().all())
        assert len(rules) == 2
        sony_rule = next(
            r
            for r in rules
            if "ソニーバンク" in str(r.match_condition_json.get("merchant_contains"))
        )
        assert sony_rule.target_tx_type == "expense"
        assert (
            sony_rule.target_category_id is not None
            and cats[sony_rule.target_category_id] == "housing_rent"
        )

        mems = list((await ro.execute(select(CategoryMemory))).scalars().all())
        assert len(mems) >= 2

    # Month 2: Same merchants (with full-width space variation on Sony Bank!) -> $0 / 0 LLM calls!
    month2_csv = (
        "日付,摘要,支払い金額,預かり金額,差引残高\n"
        "2026/06/05,振込　ソニーバンク,25000,,248200\n"
        "2026/06/06,KOBAYASHI SHOTEN SHIBUYA,1800,,246400\n"
    ).encode()

    calls_before_m2 = mock_provider.call_count
    p2_resp = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-06-15"},
        files=[("files", ("mufg_m2.csv", month2_csv, "text/csv"))],
    )
    assert p2_resp.status_code == 200
    assert mock_provider.call_count == calls_before_m2

    prop2 = p2_resp.json()["action_proposal"]
    assert prop2 is not None
    prev2 = prop2["preview"]
    assert prev2["llm_resolved_count"] == 0
    assert prev2["tier0_resolved_count"] == 2
    assert prev2["ambiguous_role_merchants"] == []
    assert prev2["ambiguous_merchants"] == []
    assert prev2["true_expense_count"] == 2
    assert Decimal(prev2["true_expense_total_base"]) == Decimal("26800.0000")


# ---------------------------------------------------------------------------
# 3. 1-to-1 Already-in-Ledger Dedup Preview & `excluded_row_refs`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase2_already_in_ledger_1to1_dedup_preview_and_excluded_row_refs(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, _ = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)

    stmt1_csv = (
        b"Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),Amount Outgoing Overseas,"
        b"Currency,Exchange Rate (Yen),Transaction Type,Business Name,Method,Transaction ID\n"
        b"2026/05/01 09:00:00,650,-,-,-,-,Payment,Starbucks Shibuya,PayPay Balance,DUP001\n"
        b"2026/05/02 12:15:00,900,-,-,-,-,Payment,Seven-Eleven Shibuya,PayPay Balance,DUP002\n"
    )

    p1 = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-05-15"},
        files=[("files", ("pp_part1.csv", stmt1_csv, "text/csv"))],
    )
    assert p1.status_code == 200
    c1 = await api_client.post(
        f"/api/v1/agent/actions/{p1.json()['action_proposal']['id']}/confirm",
        headers=headers_a,
    )
    assert c1.status_code == 200
    assert c1.json()["executed_result"]["imported_transactions_count"] == 2

    # Overlapping statement 2:
    # - DUP001 (duplicate #1)
    # - NEW001B (2nd genuine 650 JPY coffee on SAME day -> must be preserved!)
    # - DUP002 (duplicate #2)
    # - EXCL001 (Uniqlo 3990 -> user excludes via excluded_row_refs)
    # - NEW002 (Matsuya 780 -> committed)
    stmt2_csv = (
        b"Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),Amount Outgoing Overseas,"
        b"Currency,Exchange Rate (Yen),Transaction Type,Business Name,Method,Transaction ID\n"
        b"2026/05/01 09:00:00,650,-,-,-,-,Payment,Starbucks Shibuya,PayPay Balance,DUP001\n"
        b"2026/05/01 15:30:00,650,-,-,-,-,Payment,Starbucks Shibuya,PayPay Balance,NEW001B\n"
        b"2026/05/02 12:15:00,900,-,-,-,-,Payment,Seven-Eleven Shibuya,PayPay Balance,DUP002\n"
        b"2026/05/03 18:00:00,3990,-,-,-,-,Payment,Uniqlo Shinjuku,PayPay Balance,EXCL001\n"
        b"2026/05/04 19:20:00,780,-,-,-,-,Payment,Matsuya Shinjuku,PayPay Balance,NEW002\n"
    )

    p2 = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-05-15"},
        files=[("files", ("pp_part2.csv", stmt2_csv, "text/csv"))],
    )
    assert p2.status_code == 200
    prop2 = p2.json()["action_proposal"]
    prev2 = prop2["preview"]
    assert prev2["already_in_ledger_count"] == 2
    assert prev2["true_expense_count"] == 3
    assert Decimal(prev2["true_expense_total_base"]) == Decimal("5420.0000")

    # Fetch external_ref of Uniqlo row from staged job
    staging_id = uuid.UUID(prop2["payload"]["staging_job_id"])
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        job = (await ro.execute(select(IngestJob).where(IngestJob.id == staging_id))).scalar_one()
        uniqlo_row = next(
            r
            for r in job.payload_json["resolved_staged_transactions"]
            if "Uniqlo" in r["merchant_raw_sanitized"]
        )
        uniqlo_ref = uniqlo_row["external_ref"]

    c2 = await api_client.post(
        f"/api/v1/agent/actions/{prop2['id']}/confirm",
        headers=headers_a,
        json={"excluded_row_refs": [uniqlo_ref]},
    )
    assert c2.status_code == 200
    res2 = c2.json()["executed_result"]
    assert res2["imported_transactions_count"] == 2
    assert res2["skipped_duplicates_count"] == 2
    assert res2["excluded_rows_count"] == 1
    assert Decimal(res2["committed_true_expense_total_base"]) == Decimal("1430.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        all_txs = list((await ro.execute(select(Transaction))).scalars().all())
        assert len(all_txs) == 4
        assert not any("Uniqlo" in t.merchant_raw_sanitized for t in all_txs)
        starbucks_txs = [t for t in all_txs if "Starbucks" in t.merchant_raw_sanitized]
        assert len(starbucks_txs) == 2


# ---------------------------------------------------------------------------
# 4. Accent-Folded VN Guardrails & `RESOLUTION_MODE="llm_first"` Configurability
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase2_vn_accent_folded_guardrails_and_llm_first_mode(
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
) -> None:
    _, user_b = two_test_users
    now = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)

    items = [
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("8500000"),
            currency="VND",
            occurred_at=now,
            merchant="THANH TOAN DU NO THE TIN DUNG VIB",
        ),
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("5200000"),
            currency="VND",
            occurred_at=now,
            merchant="TRICH NO TU DONG THE TPBANK",
        ),
        ExtractedTransactionItem(
            tx_type="expense",
            amount=Decimal("65000"),
            currency="VND",
            occurred_at=now,
            merchant="Seven-Eleven District 1",
        ),
        ExtractedTransactionItem(
            tx_type="income",
            amount=Decimal("25000000"),
            currency="VND",
            occurred_at=now,
            merchant="LUONG THANG 5 CONG TY ABC",
        ),
    ]

    pipeline = SemanticResolutionPipeline(gateway=llm_gateway)

    # A. `hybrid` mode: all 4 resolved at Tier 0 ($0, 0 LLM calls!)
    calls_before_hybrid = mock_provider.call_count
    async with db_manager.readonly_tenant_session(user_b.id) as ro:
        res_hybrid = await pipeline.resolve_and_stage(
            ro,
            user_id=user_b.id,
            items=items,
            filenames=["vcb_202605.csv"],
            resolution_mode="hybrid",
        )
    assert mock_provider.call_count == calls_before_hybrid
    assert res_hybrid.resolution_mode == "hybrid"
    assert res_hybrid.llm_calls == 0
    assert res_hybrid.tier0_resolved_count == 4
    assert res_hybrid.filtered_transfers_count == 2
    assert res_hybrid.staged_rows[0].semantic_role == "card_repayment"
    assert res_hybrid.staged_rows[1].semantic_role == "card_repayment"
    assert res_hybrid.staged_rows[2].category_slug == "convenience_store"
    assert res_hybrid.staged_rows[3].semantic_role == "income"

    # B. `llm_first` mode: bypasses Tier 0b guardrails and routes all 4 to Batched Tier 1 LLM
    calls_before_llm = mock_provider.call_count
    async with db_manager.readonly_tenant_session(user_b.id) as ro:
        res_llm = await pipeline.resolve_and_stage(
            ro,
            user_id=user_b.id,
            items=items,
            filenames=["vcb_202605.csv"],
            resolution_mode="llm_first",
        )
    assert res_llm.resolution_mode == "llm_first"
    assert res_llm.tier0_resolved_count == 0
    assert res_llm.llm_calls == 1
    assert mock_provider.call_count == calls_before_llm + 1
    assert res_llm.staged_rows[0].semantic_role == "card_repayment"
    assert res_llm.staged_rows[1].semantic_role == "card_repayment"


# ---------------------------------------------------------------------------
# 5. Strict PostgreSQL RLS Isolation on `role_overrides` Confirm
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase2_rls_isolation_on_role_overrides_confirm(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    user_a, user_b = two_test_users
    headers_a = await _auth_headers(api_client, user_a.id)
    headers_b = await _auth_headers(api_client, user_b.id)

    csv_a = (
        "日付,摘要,支払い金額,預かり金額,差引残高\n"
        "2026/05/05,振込 ソニーバンク,20000,,280000\n"
    ).encode()

    p_a = await api_client.post(
        "/api/v1/agent/attachments/propose",
        headers=headers_a,
        data={"locale": "vi", "as_of_date": "2026-05-15"},
        files=[("files", ("mufg_a.csv", csv_a, "text/csv"))],
    )
    assert p_a.status_code == 200
    prop_id = p_a.json()["action_proposal"]["id"]

    # Tenant B tries to confirm Tenant A's proposal with malicious role_overrides -> 404!
    bad_resp = await api_client.post(
        f"/api/v1/agent/actions/{prop_id}/confirm",
        headers=headers_b,
        json={"role_overrides": {"振込 ソニーバンク": "expense"}},
    )
    assert bad_resp.status_code == 404

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        assert len((await ro.execute(select(Transaction))).scalars().all()) == 0
        assert len((await ro.execute(select(UserRule))).scalars().all()) == 0
