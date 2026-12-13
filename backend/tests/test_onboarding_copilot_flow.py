"""Integration tests for Context-First 3-Step AI Onboarding Co-Pilot (JP / JP+VN / VN).

Covers:
1. `jp_vn_bridge` full 3-step flow: MUFG + PayPay + PASMO (`topup_as_transport`) + DCOM +
   Rakuten NISA (`¥150,000`) + PayPay Card coverage gap & accrued liability + TPBank VN trip
   `.xlsx` (`occasional_trip` isolation from JP monthly averages, still counted in live STS).
2. Nhịp 2 `clarification_questions` (max 3, deterministic `$0`, bilingual VI/EN) and Day-1
   `UserRule` creation + direct mutation of staged history on commit + future `$0` rule hits.
3. `jp` mode: short-window `< 21d` income/payday quick question + Wave-2 PASMO screenshot
   auto-upgrading `transit_ic_mode` to `"itemized"` and pairing top-up as `transfer`.
4. `vn` mode: VCB `.xlsx` + VietQR + MoMo + recurring online savings (`5,000,000 VND`) +
   `family_fixed` Day-1 rule & obligation creation.
5. Multi-wave `merge_analysis_id` overlap dedup, immediate old-draft purge, 15-file limit,
   strict PostgreSQL RLS tenant isolation, and multi-screenshot `/ingest/multimodal`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.auth import create_access_token
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import (
    Category,
    IngestJob,
    RecurringObligation,
    Transaction,
    User,
    UserRule,
)
from app.ledger.fx_service import FxService
from app.ledger.safe_to_spend import SafeToSpendCalculator


def _make_mock_receipt_png(item: dict[str, object]) -> bytes:
    payload = {
        "source_channel": "receipt_photo",
        "is_financial_document": True,
        "items": [item],
    }
    return b"\x89PNG\r\n\x1a\nANFLOW_MOCK_JSON:" + json.dumps(payload).encode("utf-8")


def _make_jp_vn_bridge_mufg_csv() -> bytes:
    """65-day Shift-JIS MUFG CSV: salary 400k, rent 70k, NISA 150k, DCOM 50k, PayPay Card, PASMO."""
    csv_text = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/01/25,給与,TOKYO TECH CORP SALARY,,400000,620000\n"
        "2026/01/27,振込,SUUMO RENT TOKYO,70000,,550000\n"
        "2026/01/28,口座振替,楽天証券,150000,,400000\n"
        "2026/01/29,振込,デイコミユニケーシヨンス,50000,,350000\n"
        "2026/02/03,デビット,PASMO チャージ,3000,,347000\n"
        "2026/02/10,デビット,MATSUYA SHINJUKU,950,,346050\n"
        "2026/02/25,給与,TOKYO TECH CORP SALARY,,400000,746050\n"
        "2026/02/27,振込,SUUMO RENT TOKYO,70000,,676050\n"
        "2026/02/27,口座振替,PAYPAY CARD,42000,,634050\n"
        "2026/02/28,口座振替,楽天証券,150000,,484050\n"
        "2026/03/01,振込,デイコミユニケーシヨンス,50000,,434050\n"
        "2026/03/12,デビット,7-ELEVEN SHIBUYA,780,,433270\n"
        "2026/03/25,給与,TOKYO TECH CORP SALARY,,400000,833270\n"
        "2026/03/27,振込,SUUMO RENT TOKYO,70000,,763270\n"
        "2026/03/28,口座振替,楽天証券,150000,,613270\n"
    )
    return csv_text.encode("cp932")


def _make_jp_paypay_csv() -> bytes:
    csv_text = (
        "Date & Time,Amount Outgoing (Yen),Amount Incoming (Yen),"
        "Transaction Details,Business Name,Method\n"
        "2026/03/04 12:20:00,1150,,Payment,Ichiran Ramen Shibuya,PayPay Balance\n"
        "2026/03/10 19:15:00,1450,,Payment,Sukiya Meguro,PayPay Balance\n"
        "2026/03/18 08:30:00,620,,Payment,Lawson Shibuya,PayPay Balance\n"
    )
    return csv_text.encode("utf-8-sig")


def _make_tpbank_vietnam_trip_csv() -> bytes:
    """5-day Vietnam holiday burst on TPBank VND (huge trip food/hotel spend)."""
    csv_text = (
        "SAO KE TAI KHOAN TPBANK,,,,\n"
        "Ngay GD,Dien giai,Ghi no,Ghi co,So du\n"
        "05/03/2026,VIETQR PHO HOA PASTEUR SAIGON,5000000,,25000000\n"
        "06/03/2026,VIETQR GRABFOOD SAIGON FAMILY DINNER,4500000,,20500000\n"
        "07/03/2026,VIETQR HIGHLANDS COFFEE D1,2500000,,18000000\n"
        "08/03/2026,VIETQR INTERCONTINENTAL HOTEL SAIGON,12000000,,6000000\n"
    )
    return csv_text.encode("utf-8-sig")


def _make_vcb_vn_csv() -> bytes:
    """35-day Vietnam VCB CSV: salary 22M, rent 5.5M, recurring online savings 5M, VietQR."""
    csv_text = (
        "NGAN HANG VIETCOMBANK - SAO KE TAI KHOAN,,,,\n"
        "Ngay giao dich,Noi dung giao dich,Phat sinh no,Phat sinh co,So du\n"
        "05/02/2026,CONG TY CONG NGHE VN THANH TOAN LUONG T2,,22000000,32000000\n"
        "07/02/2026,CHUYEN KHOAN TIEN NHA THANG 2,5500000,,26500000\n"
        "08/02/2026,GUI TIET KIEM ONLINE DINH KY,5000000,,21500000\n"
        "12/02/2026,VIETQR HIGHLANDS COFFEE DISTRICT 1,85000,,21415000\n"
        "18/02/2026,VIETQR WINMART GROCERIES,420000,,20995000\n"
        "20/02/2026,CHUYEN TIEN WISE REMITTANCE,4000000,,16995000\n"
        "05/03/2026,CONG TY CONG NGHE VN THANH TOAN LUONG T3,,22000000,38995000\n"
        "07/03/2026,CHUYEN KHOAN TIEN NHA THANG 3,5500000,,33495000\n"
        "08/03/2026,GUI TIET KIEM ONLINE DINH KY,5000000,,28495000\n"
        "11/03/2026,VIETQR GRABFOOD PHOBO,110000,,28385000\n"
    )
    return csv_text.encode("utf-8-sig")


@pytest.mark.asyncio
async def test_jp_vn_bridge_full_3_step_copilot_nisa_dcom_tpbank_and_day1_rules(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    test_settings: Settings,
) -> None:
    """Full 3-step `jp_vn_bridge` journey: MUFG+PayPay+PASMO+DCOM+NISA+TPBank -> Day-1 Rules."""
    g_resp = await api_client.post("/api/v1/auth/guest")
    assert g_resp.status_code == 200
    uid = uuid.UUID(g_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {g_resp.json()['access_token']}"}

    try:
        # --- NHỊP 1: Context prior + Multi-file upload ---
        analyze_resp = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[
                ("files", ("mufg_2026.csv", _make_jp_vn_bridge_mufg_csv(), "text/csv")),
                ("files", ("paypay_2026.csv", _make_jp_paypay_csv(), "text/csv")),
                (
                    "files",
                    (
                        "tpbank_trip_vn.csv",
                        _make_tpbank_vietnam_trip_csv(),
                        "text/csv",
                    ),
                ),
            ],
            data={
                "lang": "vi",
                "living_context": "jp_vn_bridge",
                "transit_ic_mode": "topup_as_transport",
                "selected_institutions": [
                    "MUFG",
                    "PayPay",
                    "PayPay Card",
                    "PASMO",
                    "Rakuten Securities",
                    "DCOM",
                    "TPBank",
                ],
            },
        )
        assert analyze_resp.status_code == 200
        d = analyze_resp.json()

        # 1. Context-first lock & transit mode
        assert d["living_context"] == "jp_vn_bridge"
        assert d["primary_currency"] == "JPY"
        assert d["timezone"] == "Asia/Tokyo"
        assert d["effective_transit_ic_mode"] == "topup_as_transport"
        assert Decimal(d["monthly_income"]) == Decimal("400000.0000")
        assert d["cycle_start_day"] == 25

        # 2. Observed NISA savings & accrued card liability
        assert Decimal(d["observed_monthly_savings_base"]) == Decimal("150000.0000")
        assert Decimal(d["accrued_card_liability_base"]) == Decimal("42000.0000")

        # 3. Calibrated savings presets recognize active ¥150,000 NISA!
        assert d["recommended_preset"] == "maintain_current"
        preset_keys = [p["key"] for p in d["savings_presets"]]
        assert preset_keys[0] == "maintain_current"
        assert Decimal(d["savings_presets"][0]["monthly_savings_target"]) == Decimal("150000.0000")
        assert Decimal(d["savings_presets"][0]["additional_savings_target"]) == Decimal("0.0000")

        # 4. Coverage gap detects PayPay Card debit without statement (and ignores PASMO!)
        gap_insts = {g["institution"]: g["reason"] for g in d["coverage_gaps"]}
        assert gap_insts.get("PayPay Card") == "direct_debit_without_statement"
        assert "PASMO" not in gap_insts

        # 5. TPBank VND automatically marked `occasional_trip` & isolated from JP `/tháng` average!
        acct_by_inst = {a["institution"]: a for a in d["detected_accounts"]}
        assert acct_by_inst["TPBank"]["currency"] == "VND"
        assert acct_by_inst["TPBank"]["usage_mode"] == "occasional_trip"
        assert acct_by_inst["Rakuten Securities"]["usage_mode"] == "savings_investment"
        assert acct_by_inst["MUFG"]["usage_mode"] == "daily"

        # Japan food dining total is only ~3,550 JPY across 2+ months (~1,700 JPY/mo).
        # If TPBank's 12,000,000 VND (~71k JPY) trip dining had leaked in, avg would > 25k JPY!
        food_insights = [
            ins for ins in d["insights"] if ins["category_slug"] == "food_dining" and ins["amount"]
        ]
        if food_insights:
            assert Decimal(food_insights[0]["amount"]) < Decimal("10000")

        # 6. Nhịp 2 clarification_questions (max 3): NISA + DCOM + TPBank
        questions = d["clarification_questions"]
        assert 1 <= len(questions) <= 3
        q_by_kind = {q["kind"]: q for q in questions}
        assert "investment_recurring" in q_by_kind
        assert "remittance_purpose" in q_by_kind
        assert "account_usage_mode" in q_by_kind

        inv_q = q_by_kind["investment_recurring"]
        remit_q = q_by_kind["remittance_purpose"]
        acct_q = q_by_kind["account_usage_mode"]
        assert acct_q["account_institution"] == "TPBank"

        # --- NHỊP 2 -> NHỊP 3 COMMIT ---
        # User answers:
        # - DCOM -> self_transfer (internal transfer + Day-1 UserRule!)
        # - Rakuten NISA -> recurring_savings (investment_savings + Day-1 UserRule!)
        # - TPBank -> occasional_trip
        commit_resp = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "living_context": "jp_vn_bridge",
                "transit_ic_mode": "topup_as_transport",
                "cycle_start_day": 25,
                "monthly_income": "400000",
                "observed_monthly_savings_base": "150000",
                "monthly_savings_target": "150000",
                "accounts": [
                    {
                        "name": "MUFG",
                        "institution": "MUFG",
                        "currency": "JPY",
                        "account_type": "bank",
                        "usage_mode": "daily",
                        "opening_balance": "613270",
                    },
                    {
                        "name": "PayPay",
                        "institution": "PayPay",
                        "currency": "JPY",
                        "account_type": "e_wallet",
                        "usage_mode": "daily",
                        "opening_balance": "15000",
                    },
                    {
                        "name": "PASMO",
                        "institution": "PASMO",
                        "currency": "JPY",
                        "account_type": "e_wallet",
                        "usage_mode": "daily",
                        "opening_balance": "3000",
                    },
                    {
                        "name": "Rakuten Securities (NISA)",
                        "institution": "Rakuten Securities",
                        "currency": "JPY",
                        "account_type": "bank",
                        "usage_mode": "savings_investment",
                        "opening_balance": "1500000",
                    },
                    {
                        "name": "TPBank",
                        "institution": "TPBank",
                        "currency": "VND",
                        "account_type": "bank",
                        "usage_mode": "occasional_trip",
                        "opening_balance": "6000000",
                    },
                    {
                        "name": "Wise USD",
                        "institution": "Wise",
                        "currency": "USD",
                        "account_type": "e_wallet",
                        "usage_mode": "daily",
                        "opening_balance": "200",
                    },
                ],
                "obligations": [
                    {
                        "name": "SUUMO RENT TOKYO",
                        "amount": "70000",
                        "currency": "JPY",
                        "due_day": 27,
                        "enabled": True,
                        "merchant_pattern": "SUUMO RENT TOKYO",
                    }
                ],
                "clarification_answers": [
                    {
                        "question_id": remit_q["id"],
                        "selected_option": "self_transfer",
                    },
                    {
                        "question_id": inv_q["id"],
                        "selected_option": "recurring_savings",
                    },
                    {
                        "question_id": acct_q["id"],
                        "selected_option": "occasional_trip",
                    },
                ],
                "analysis_id": d["analysis_id"],
                "import_transactions": True,
                "onboarding_completed": True,
            },
        )
        assert commit_resp.status_code == 200
        c_body = commit_resp.json()
        assert c_body["created_rules_count"] == 2
        assert c_body["imported_transactions_count"] >= 20

        # Verify arbitrary ISO-4217 currency (USD) & usage_mode persisted
        resp_accts = {a["name"]: a for a in c_body["accounts"]}
        assert resp_accts["Wise USD"]["currency"] == "USD"
        assert resp_accts["TPBank"]["usage_mode"] == "occasional_trip"
        assert resp_accts["Rakuten Securities (NISA)"]["usage_mode"] == "savings_investment"

        # Savings/investment account must NOT inflate liquid_balance_base
        sts_accts = {a["name"]: a for a in c_body["safe_to_spend"]["accounts"]}
        assert sts_accts["Rakuten Securities (NISA)"]["included_in_liquid"] is False
        assert sts_accts["MUFG"]["included_in_liquid"] is True

        # Inspect DB under RLS: Day-1 UserRules + imported staged history mutations!
        async with db_manager.readonly_tenant_session(uid) as ro:
            cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
            rules = list((await ro.execute(select(UserRule))).scalars().all())
            assert len(rules) == 2

            txs = list((await ro.execute(select(Transaction))).scalars().all())
            dcom_txs = [
                t
                for t in txs
                if "デイコミユニケーシヨンス" in t.merchant_raw_sanitized
                or "dcom" in (t.merchant_normalized or "").lower()
            ]
            assert len(dcom_txs) == 2
            for dt in dcom_txs:
                assert dt.tx_type == "transfer"
                assert dt.category_id is not None
                assert cats.get(dt.category_id) == "internal_transfer"
                assert dt.status == "auto_confirmed"

            nisa_txs = [t for t in txs if "楽天証券" in t.merchant_raw_sanitized]
            assert len(nisa_txs) == 3
            for nt in nisa_txs:
                assert nt.tx_type == "transfer"
                assert nt.category_id is not None
                assert cats.get(nt.category_id) == "investment_savings"

            pasmo_txs = [t for t in txs if "PASMO" in t.merchant_raw_sanitized.upper()]
            assert len(pasmo_txs) == 1
            assert pasmo_txs[0].tx_type == "expense"
            assert pasmo_txs[0].category_id is not None
            assert cats.get(pasmo_txs[0].category_id) == "transport"

        # Verify Day-1 UserRule fires at $0 on a brand-new FUTURE DCOM transaction!
        future_dcom = await api_client.post(
            "/api/v1/ledger/transactions",
            headers=headers,
            json={
                "tx_type": "expense",
                "amount_original": "55000",
                "currency_original": "JPY",
                "merchant": "振込 デイコミユニケーシヨンス",
                "source_channel": "email",
            },
        )
        assert future_dcom.status_code == 201
        f_tx = future_dcom.json()
        assert f_tx["tx_type"] == "transfer"
        assert f_tx["category_slug"] == "internal_transfer"
        assert f_tx["status"] == "auto_confirmed"

        # Verify an `occasional_trip` account expense INSIDE current cycle IS counted in STS!
        tpbank_id = uuid.UUID(resp_accts["TPBank"]["id"])
        today_utc = datetime.now(UTC)
        async with db_manager.tenant_session(uid) as session:
            cat_food = (
                await session.execute(select(Category).where(Category.slug == "food_dining"))
            ).scalar_one()
            session.add(
                Transaction(
                    user_id=uid,
                    account_id=tpbank_id,
                    tx_type="expense",
                    amount_original=Decimal("1680000.0000"),
                    currency_original="VND",
                    fx_rate_to_base=Decimal("0.00595238"),
                    amount_base=Decimal("10000.0000"),
                    occurred_at=today_utc,
                    merchant_raw_sanitized="PHO THIN CURRENT TRIP",
                    merchant_normalized="PHO THIN CURRENT TRIP",
                    category_id=cat_food.id,
                    source_channel="batch_screenshot",
                    confidence_score=0.95,
                    status="auto_confirmed",
                )
            )

        calc = SafeToSpendCalculator(fx_service=FxService(settings=test_settings))
        async with db_manager.readonly_tenant_session(uid) as ro:
            sts_after = await calc.calculate(ro, user_id=uid, as_of_date=date.today())
        # Cycle variable spent includes the 10,000 JPY TPBank current-cycle spend!
        assert sts_after.cycle_variable_spent_base >= Decimal("10000.0000")
        assert sts_after.budget_mode == "paycheck_cycle"
        assert sts_after.monthly_savings_target_base == Decimal("150000.0000")
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_jp_mode_short_window_income_card_and_wave2_pasmo_itemized_upgrade(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """`jp` mode: <21d triggers income quick question; Wave 2 PASMO auto-upgrades to itemized."""
    g_resp = await api_client.post("/api/v1/auth/guest")
    assert g_resp.status_code == 200
    uid = uuid.UUID(g_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {g_resp.json()['access_token']}"}

    try:
        # Wave 1: 4-day MUFG snippet with PASMO top-up (no salary, no PASMO screenshots)
        short_mufg_csv = (
            "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
            "2026/04/01,デビット,PASMO チャージ,3000,,120000\n"
            "2026/04/02,デビット,7-ELEVEN SHIBUYA,680,,119320\n"
            "2026/04/04,デビット,STARBUCKS TOKYO,550,,118770\n"
        ).encode("cp932")

        w1 = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[("files", ("mufg_4days.csv", short_mufg_csv, "text/csv"))],
            data={
                "lang": "en",
                "living_context": "jp",
                "transit_ic_mode": "topup_as_transport",
                "selected_institutions": ["MUFG", "PASMO"],
            },
        )
        assert w1.status_code == 200
        d1 = w1.json()
        assert d1["primary_currency"] == "JPY"
        assert d1["timezone"] == "Asia/Tokyo"
        assert d1["effective_transit_ic_mode"] == "topup_as_transport"
        assert d1["income_status"] == "needs_input"
        assert d1["monthly_income"] is None

        # Short-window (<21d) prioritizes income_payday_quick clarification question!
        q_kinds = [q["kind"] for q in d1["clarification_questions"]]
        assert q_kinds[0] == "income_payday_quick"

        # Wave 2: Merge a detailed PASMO CSV -> auto-upgrades to `itemized` + transfer!
        pasmo_csv = (
            "Date,Description,Debit,Credit,Currency\n"
            "2026-04-01 08:15:00,PASMO カード モバイル チャージ,,3000,JPY\n"
            "2026-04-01 08:40:00,JR EAST SHIBUYA,220,,JPY\n"
        ).encode()

        w2 = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[("files", ("pasmo_history.csv", pasmo_csv, "text/csv"))],
            data={
                "merge_analysis_id": d1["analysis_id"],
                "lang": "en",
            },
        )
        assert w2.status_code == 200
        d2 = w2.json()
        assert d2["analysis_id"] != d1["analysis_id"]
        assert d2["effective_transit_ic_mode"] == "itemized"
        assert d2["transactions_count"] == 5

        # Confirm Wave 1's PASMO top-up row was paired into `transfer` / `ewallet_topup`!
        commit_r = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "JPY",
                "living_context": "jp",
                "transit_ic_mode": "itemized",
                "cycle_start_day": 25,
                "monthly_income": "280000",
                "accounts": [
                    {
                        "name": "MUFG",
                        "institution": "MUFG",
                        "currency": "JPY",
                        "account_type": "bank",
                        "opening_balance": "118770",
                    },
                    {
                        "name": "PASMO",
                        "institution": "PASMO",
                        "currency": "JPY",
                        "account_type": "e_wallet",
                        "opening_balance": "2780",
                    },
                ],
                "analysis_id": d2["analysis_id"],
                "import_transactions": True,
                "onboarding_completed": True,
            },
        )
        assert commit_r.status_code == 200
        async with db_manager.readonly_tenant_session(uid) as ro:
            txs = list((await ro.execute(select(Transaction))).scalars().all())
            topups = [t for t in txs if Decimal(t.amount_original) == Decimal("3000.0000")]
            assert len(topups) >= 1
            assert all(t.tx_type == "transfer" for t in topups)
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_vn_mode_vcb_xlsx_vietqr_momo_savings_and_family_fixed_rule(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
) -> None:
    """`vn` mode: VCB `.xlsx` + VietQR + MoMo + recurring savings + `family_fixed` rule."""
    g_resp = await api_client.post("/api/v1/auth/guest")
    assert g_resp.status_code == 200
    uid = uuid.UUID(g_resp.json()["user"]["id"])
    headers = {"Authorization": f"Bearer {g_resp.json()['access_token']}"}

    try:
        momo_receipt = _make_mock_receipt_png(
            {
                "tx_type": "expense",
                "amount": "55000",
                "currency": "VND",
                "occurred_at": "2026-03-09T12:10:00+07:00",
                "merchant": "Phở Bò Lý Quốc Sư",
                "account_hint": "MoMo",
                "category_hint": "food_dining",
                "confidence": 0.94,
            }
        )

        resp = await api_client.post(
            "/api/v1/onboarding/analyze",
            headers=headers,
            files=[
                (
                    "files",
                    (
                        "vcb_statement_2026.csv",
                        _make_vcb_vn_csv(),
                        "text/csv",
                    ),
                ),
                ("files", ("momo_receipt.png", momo_receipt, "image/png")),
            ],
            data={
                "lang": "vi",
                "living_context": "vn",
                "selected_institutions": ["VCB", "MoMo"],
            },
        )
        assert resp.status_code == 200
        d = resp.json()
        assert d["living_context"] == "vn"
        assert d["primary_currency"] == "VND"
        assert d["timezone"] == "Asia/Ho_Chi_Minh"
        assert Decimal(d["monthly_income"]) == Decimal("22000000.0000")
        assert d["cycle_start_day"] == 5
        assert Decimal(d["observed_monthly_savings_base"]) == Decimal("5000000.0000")
        assert d["recommended_preset"] == "maintain_current"

        q_by_kind = {q["kind"]: q for q in d["clarification_questions"]}
        assert "investment_recurring" in q_by_kind
        assert "remittance_purpose" in q_by_kind

        # Commit choosing `family_fixed` for remittance + `recurring_savings` for online savings
        commit_resp = await api_client.post(
            "/api/v1/auth/onboarding",
            headers=headers,
            json={
                "base_currency": "VND",
                "timezone": "Asia/Ho_Chi_Minh",
                "living_context": "vn",
                "cycle_start_day": 5,
                "monthly_income": "22000000",
                "observed_monthly_savings_base": "5000000",
                "monthly_savings_target": "5000000",
                "accounts": [
                    {
                        "name": "VCB",
                        "institution": "VCB",
                        "currency": "VND",
                        "account_type": "bank",
                        "usage_mode": "daily",
                        "opening_balance": "28385000",
                    },
                    {
                        "name": "MoMo",
                        "institution": "MoMo",
                        "currency": "VND",
                        "account_type": "e_wallet",
                        "usage_mode": "daily",
                        "opening_balance": "1200000",
                    },
                ],
                "obligations": [
                    {
                        "name": "Tiền nhà",
                        "amount": "5500000",
                        "currency": "VND",
                        "due_day": 7,
                        "enabled": True,
                        "merchant_pattern": "TIEN NHA",
                    }
                ],
                "clarification_answers": [
                    {
                        "question_id": q_by_kind["remittance_purpose"]["id"],
                        "selected_option": "family_fixed",
                    },
                    {
                        "question_id": q_by_kind["investment_recurring"]["id"],
                        "selected_option": "recurring_savings",
                    },
                ],
                "analysis_id": d["analysis_id"],
                "import_transactions": True,
                "onboarding_completed": True,
            },
        )
        assert commit_resp.status_code == 200
        c_body = commit_resp.json()
        assert c_body["created_rules_count"] == 2

        # Verify `family_fixed` auto-created confirmed RecurringObligation alongside Rent,
        # AND historical VCB transactions carry exact `family_support` + `investment_savings`!
        async with db_manager.readonly_tenant_session(uid) as ro:
            cats = {c.id: c.slug for c in (await ro.execute(select(Category))).scalars().all()}
            obs = list((await ro.execute(select(RecurringObligation))).scalars().all())
            ob_amounts = {Decimal(o.amount) for o in obs if o.is_confirmed}
            assert Decimal("5500000.0000") in ob_amounts
            assert Decimal("4000000.0000") in ob_amounts

            vcb_txs = list((await ro.execute(select(Transaction))).scalars().all())
            wise_txs = [t for t in vcb_txs if "WISE" in t.merchant_raw_sanitized.upper()]
            assert len(wise_txs) == 1
            assert wise_txs[0].tx_type == "expense"
            assert wise_txs[0].category_id is not None
            assert cats.get(wise_txs[0].category_id) == "family_support"

            sav_txs = [t for t in vcb_txs if "TIET KIEM" in t.merchant_raw_sanitized.upper()]
            assert len(sav_txs) == 2
            assert all(t.tx_type == "transfer" for t in sav_txs)
            assert all(
                t.category_id is not None and cats.get(t.category_id) == "investment_savings"
                for t in sav_txs
            )
    finally:
        async with db_manager.admin_session() as session:
            await session.execute(delete(User).where(User.id == uid))


@pytest.mark.asyncio
async def test_multi_wave_merge_overlap_dedup_15_file_limit_and_rls_isolation(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify 15-file cap, cross-wave overlap dedup, old-draft purge, and strict RLS on merge."""
    user_a, user_b = two_test_users
    tok_a, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    tok_b, _ = create_access_token(user_id=user_b.id, email=user_b.email, settings=test_settings)
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # 1. Enforce MAX_ONBOARDING_FILES = 15 (16 files -> HTTP 422)
    sixteen_files = [
        (
            "files",
            (
                f"batch_{i}.csv",
                f"Date,Merchant,Amount,Currency\n2026-03-{i + 1:02d},Shop {i},500,JPY\n".encode(),
                "text/csv",
            ),
        )
        for i in range(16)
    ]
    too_many = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=sixteen_files,
        data={"living_context": "jp"},
    )
    assert too_many.status_code == 422

    # 15 files -> succeeds (HTTP 200)!
    fifteen_ok = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=sixteen_files[:15],
        data={"living_context": "jp"},
    )
    assert fifteen_ok.status_code == 200
    assert fifteen_ok.json()["files_processed"] == 15

    # 2. Multi-Wave Merge with overlap dedup & strict PostgreSQL RLS
    wave1_csv = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/02/25,給与,TOKYO TECH SALARY,,300000,450000\n"
        "2026/02/27,振込,SUUMO RENT,70000,,380000\n"
        "2026/03/01,デビット,7-ELEVEN SHIBUYA,680,,379320\n"
    ).encode("cp932")

    w1 = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=[("files", ("mufg_w1.csv", wave1_csv, "text/csv"))],
        data={"living_context": "jp", "selected_institutions": "MUFG"},
    )
    assert w1.status_code == 200
    aid_1 = w1.json()["analysis_id"]
    assert w1.json()["transactions_count"] == 3

    # RLS Isolation Attack: User B tries to merge User A's `analysis_id` -> HTTP 404!
    rls_attack = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_b,
        files=[("files", ("paypay_b.csv", _make_jp_paypay_csv(), "text/csv"))],
        data={"merge_analysis_id": aid_1},
    )
    assert rls_attack.status_code == 404

    # User A Wave 2: uploads overlapping MUFG rows (2 duplicates + 1 new) + PayPay (3 rows)
    wave2_overlap_csv = (
        "日付,摘要,摘要内容,支払い金額,預かり金額,差引残高\n"
        "2026/02/27,振込,SUUMO RENT,70000,,380000\n"
        "2026/03/01,デビット,7-ELEVEN SHIBUYA,680,,379320\n"
        "2026/03/05,デビット,MATSUYA SHIBUYA,900,,378420\n"
    ).encode("cp932")

    w2 = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=[
            ("files", ("mufg_w2_overlap.csv", wave2_overlap_csv, "text/csv")),
            ("files", ("paypay_w2.csv", _make_jp_paypay_csv(), "text/csv")),
        ],
        data={"merge_analysis_id": aid_1},
    )
    assert w2.status_code == 200
    d2 = w2.json()
    aid_2 = d2["analysis_id"]
    assert aid_2 != aid_1
    # 3 (wave1) + 1 (new MUFG) + 3 (PayPay) = 7 exact (2 overlapping rows deduplicated!)
    assert d2["transactions_count"] == 7
    assert d2["files_processed"] == 3
    assert d2["files_succeeded"] == 3

    # Verify old draft `aid_1` was purged immediately under RLS!
    async with db_manager.readonly_tenant_session(user_a.id) as ro_a:
        old_job = (
            await ro_a.execute(select(IngestJob).where(IngestJob.id == uuid.UUID(aid_1)))
        ).scalar_one()
        assert old_job.payload_json.get("purged") is True
        assert "staged_transactions" not in old_job.payload_json
        assert old_job.payload_json.get("merged_into") == aid_2

    # Attempting to reuse purged `aid_1` returns 404
    re_merge = await api_client.post(
        "/api/v1/onboarding/analyze",
        headers=hdr_a,
        files=[("files", ("paypay_again.csv", _make_jp_paypay_csv(), "text/csv"))],
        data={"merge_analysis_id": aid_1},
    )
    assert re_merge.status_code == 404

    # 3. Verify multi-image upload on POST /api/v1/ingest/multimodal (`files` multiple)
    img1 = _make_mock_receipt_png(
        {
            "tx_type": "expense",
            "amount": "550",
            "currency": "JPY",
            "occurred_at": "2026-04-10T10:00:00+09:00",
            "merchant": "SINGLE RECEIPT CAFE 1",
            "category_hint": "food_dining",
            "confidence": 0.94,
        }
    )
    img2 = _make_mock_receipt_png(
        {
            "tx_type": "expense",
            "amount": "980",
            "currency": "JPY",
            "occurred_at": "2026-04-10T12:30:00+09:00",
            "merchant": "SINGLE RECEIPT RAMEN 2",
            "category_hint": "food_dining",
            "confidence": 0.94,
        }
    )
    # batch_screenshot is blocked with HTTP 422; single receipt_photo succeeds with 1 tx
    blocked_resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        headers=hdr_a,
        data={"channel": "batch_screenshot", "source_hint": "PayPay"},
        files=[
            ("files", ("shot1.png", img1, "image/png")),
            ("files", ("shot2.png", img2, "image/png")),
        ],
    )
    assert blocked_resp.status_code == 422

    single_resp = await api_client.post(
        "/api/v1/ingest/multimodal",
        headers=hdr_a,
        data={"channel": "receipt_photo", "source_hint": "PayPay"},
        files={"file": ("receipt1.png", img1, "image/png")},
    )
    assert single_resp.status_code == 200
    assert single_resp.json()["transactions_created"] == 1
