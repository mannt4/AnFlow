"""Pillar 2 tests: Cross-Account Entity Resolution, Multi-Currency Dedup & Transfer Linking.

Covers:
1. Receipt + Bank/Card merge (GrabFood receipt + Visa/VCB card email) preserving richer
   merchant/item metadata AND card account link in both arrival orders.
2. Batch screenshot / CSV vs. existing email idempotent dedup (PayPay Card email + PayPay CSV
   and PayPay history screenshot).
3. Cross-currency internal transfers (Wise JPY -> VCB VND within +/-5% fee tolerance, and
   rejecting pairs outside tolerance).
4. Domestic repayments & e-wallet top-ups (MUFG -> PayPay Card, PayPay Card -> PASMO/PayPay).
5. Negative near-duplicate protection: two distinct coffees 20 minutes apart MUST NOT falsely merge.
6. Stage 2 Tier 1 LLM tie-breaker for ambiguous candidate pairs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import Account, Transaction, User
from app.ingestion.service import IngestionService
from app.intelligence.resolution import EntityResolutionEngine, ResolutionCandidate
from app.ledger.fx_service import FxService
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider


@pytest.mark.asyncio
async def test_grab_receipt_plus_visa_card_merge_preserves_rich_metadata(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Grab receipt + Visa debit merge -> `merged_duplicate`, `primary_tx_id`, rich metadata."""
    _, user_b = two_test_users  # VND user
    fx = FxService(settings=test_settings)
    resolver = EntityResolutionEngine(fx_service=fx, gateway=llm_gateway, settings=test_settings)

    async with db_manager.tenant_session(user_b.id) as session:
        visa = Account(
            user_id=user_b.id,
            name="VCB Visa Platinum",
            institution="Vietcombank",
            currency="VND",
            account_type="credit_card",
            last4_masked="****0366",
            current_balance=Decimal("0"),
        )
        session.add(visa)
        await session.flush()

        # 1. Visa card debit email arrives first (cryptic POS merchant, has account_id)
        card_tx = Transaction(
            user_id=user_b.id,
            account_id=visa.id,
            tx_type="expense",
            amount_original=Decimal("250000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("250000.0000"),
            occurred_at=datetime(2026, 3, 15, 5, 10, tzinfo=UTC),
            merchant_raw_sanitized="GRAB*GRABFOOD",
            merchant_normalized="GRAB*GRABFOOD",
            source_channel="email",
            confidence_score=0.92,
            status="auto_confirmed",
            metadata_json={"sender_domain": "vietcombank.com.vn", "account_hint": "[CARD_0366]"},
        )
        session.add(card_tx)
        await session.flush()

        # 2. Grab receipt email arrives 3 minutes later with rich item metadata
        calls_before = mock_provider.call_count
        outcome = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_b.id,
                tx_type="expense",
                amount_original=Decimal("250000.0000"),
                currency_original="VND",
                occurred_at=datetime(2026, 3, 15, 5, 13, tzinfo=UTC),
                merchant_raw_sanitized="GrabFood - Pho Thin Bo Ho (2x Pho Tai)",
                merchant_normalized="GrabFood - Pho Thin Bo Ho",
                source_channel="email",
                account_id=None,
                metadata_json={
                    "sender_domain": "grab.com",
                    "is_receipt": True,
                    "items": ["2x Pho Tai", "1x Tra Da"],
                    "order_id": "GF-998811",
                },
            ),
        )

        assert outcome.action == "merged_duplicate"
        assert outcome.primary_tx_id == card_tx.id
        assert outcome.override_status == "merged_duplicate"
        # Deterministic Stage 1 match -> $0 LLM tie-breaker
        assert outcome.used_llm_tie_breaker is False
        assert mock_provider.call_count == calls_before

        # Primary transaction now holds BOTH Visa account_id AND richer GrabFood metadata!
        assert card_tx.account_id == visa.id
        assert card_tx.merchant_raw_sanitized == "GrabFood - Pho Thin Bo Ho (2x Pho Tai)"
        assert card_tx.metadata_json["items"] == ["2x Pho Tai", "1x Tra Da"]
        assert card_tx.metadata_json["order_id"] == "GF-998811"
        assert card_tx.metadata_json["alternate_merchant"] == "GRAB*GRABFOOD"

        # 3. Reverse arrival order: Grab receipt arrives FIRST, Visa debit arrives SECOND
        receipt_first = Transaction(
            user_id=user_b.id,
            account_id=None,
            tx_type="expense",
            amount_original=Decimal("145000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("145000.0000"),
            occurred_at=datetime(2026, 3, 16, 6, 0, tzinfo=UTC),
            merchant_raw_sanitized="GrabFood - Bun Cha Huong Lien",
            merchant_normalized="GrabFood - Bun Cha Huong Lien",
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
            metadata_json={
                "sender_domain": "grab.com",
                "is_receipt": True,
                "items": ["1x Bun Cha Combo"],
            },
        )
        session.add(receipt_first)
        await session.flush()

        rev_outcome = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_b.id,
                tx_type="expense",
                amount_original=Decimal("145000.0000"),
                currency_original="VND",
                occurred_at=datetime(2026, 3, 16, 6, 4, tzinfo=UTC),
                merchant_raw_sanitized="GRAB*GRABFOOD",
                source_channel="email",
                account_id=visa.id,
                metadata_json={"sender_domain": "vietcombank.com.vn"},
            ),
        )
        assert rev_outcome.action == "merged_duplicate"
        assert rev_outcome.primary_tx_id == receipt_first.id
        # Primary receipt retains rich merchant + items AND inherits Visa account_id!
        assert receipt_first.account_id == visa.id
        assert receipt_first.merchant_raw_sanitized == "GrabFood - Bun Cha Huong Lien"
        assert receipt_first.metadata_json["items"] == ["1x Bun Cha Combo"]


@pytest.mark.asyncio
async def test_batch_csv_and_screenshot_dedup_against_existing_paypay_card_email(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """PayPay CSV (date-only) & PayPay screenshot dedup idempotently against existing email."""
    user_a, _ = two_test_users
    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    # 1. Seed existing PayPay Card email alert
    async with db_manager.tenant_session(user_a.id) as session:
        email_tx = Transaction(
            user_id=user_a.id,
            tx_type="expense",
            amount_original=Decimal("1280.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("1280.0000"),
            occurred_at=datetime(2026, 3, 14, 8, 15, tzinfo=UTC),
            merchant_raw_sanitized="LAWSON SHIBUYA",
            merchant_normalized="LAWSON SHIBUYA",
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
            metadata_json={"sender_domain": "paypay-card.co.jp"},
        )
        session.add(email_tx)
        await session.flush()
        primary_id = email_tx.id

    # 2. Upload PayPay CSV containing the same date-only transaction + one new transaction
    csv_bytes = (
        "利用日,利用店名,利用金額,通貨\n"
        "2026/03/14,LAWSON SHIBUYA,1280,JPY\n"
        "2026/03/14,SEVEN-ELEVEN SHIBUYA,420,JPY\n"
    ).encode()

    res = await service.ingest_statement(
        user_id=user_a.id,
        file_bytes=csv_bytes,
        filename="paypay_march.csv",
        currency_hint="JPY",
    )
    assert res.transactions_created == 2
    by_merchant = {t.merchant_raw_sanitized: t for t in res.transactions}
    assert by_merchant["LAWSON SHIBUYA"].status == "merged_duplicate"
    assert by_merchant["LAWSON SHIBUYA"].primary_tx_id == primary_id
    assert by_merchant["SEVEN-ELEVEN SHIBUYA"].status == "auto_confirmed"
    assert by_merchant["SEVEN-ELEVEN SHIBUYA"].primary_tx_id is None

    # 3. Also test PayPay batch_screenshot containing the same email tx -> idempotent dedup!
    import json

    shot_payload = {
        "source_channel": "batch_screenshot",
        "is_financial_document": True,
        "items": [
            {
                "tx_type": "expense",
                "amount": "1280",
                "currency": "JPY",
                "occurred_at": "2026-03-14T08:16:00+00:00",
                "merchant": "LAWSON SHIBUYA",
                "account_hint": "PayPay",
                "confidence": 0.94,
                "external_ref": f"pp_shot_{uuid.uuid4().hex[:6]}",
            }
        ],
    }
    fake_png = b"\x89PNG\r\n\x1a\nANFLOW_MOCK_JSON:" + json.dumps(shot_payload).encode("utf-8")
    shot_res = await service.ingest_multimodal(
        user_id=user_a.id,
        channel="batch_screenshot",
        file_bytes=fake_png,
        mime_type="image/png",
        source_hint="paypay",
    )
    assert shot_res.transactions_created == 1
    assert shot_res.transactions[0].status == "merged_duplicate"
    assert shot_res.transactions[0].primary_tx_id == primary_id


@pytest.mark.asyncio
async def test_wise_jpy_to_vcb_vnd_cross_currency_transfer_and_tolerance_bounds(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """Wise JPY -> VCB VND links within +/-5% FX tolerance and rejects pairs outside tolerance."""
    user_a, _ = two_test_users
    fx = FxService(settings=test_settings)
    resolver = EntityResolutionEngine(fx_service=fx, gateway=llm_gateway, settings=test_settings)

    async with db_manager.tenant_session(user_a.id) as session:
        # Seed exact daily FX rate: 1 JPY = 168.00000000 VND
        await fx.upsert_rate(
            session,
            rate_date=date(2026, 3, 15),
            base_currency="JPY",
            quote_currency="VND",
            rate=Decimal("168.00000000"),
        )
        wise_acct = Account(
            user_id=user_a.id,
            name="Wise JPY",
            institution="Wise",
            currency="JPY",
            account_type="e_wallet",
            current_balance=Decimal("100000.0000"),
        )
        vcb_acct = Account(
            user_id=user_a.id,
            name="Vietcombank VND",
            institution="VCB",
            currency="VND",
            account_type="bank",
            current_balance=Decimal("20000000.0000"),
        )
        session.add_all([wise_acct, vcb_acct])
        await session.flush()

        # Leg 1: Wise outflow 50,000 JPY (mid-market equivalent = 8,400,000 VND)
        wise_tx = Transaction(
            user_id=user_a.id,
            account_id=wise_acct.id,
            tx_type="expense",
            amount_original=Decimal("50000.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("50000.0000"),
            occurred_at=datetime(2026, 3, 15, 10, 0, tzinfo=UTC),
            merchant_raw_sanitized="WISE TRANSFER TO VN",
            merchant_normalized="WISE TRANSFER",
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
            metadata_json={"sender_domain": "wise.com"},
        )
        session.add(wise_tx)
        await session.flush()

        # Negative test first: VCB inflow 6,800,000 VND (~19% off -> MUST NOT link!)
        bad_outcome = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_a.id,
                tx_type="income",
                amount_original=Decimal("6800000.0000"),
                currency_original="VND",
                occurred_at=datetime(2026, 3, 15, 18, 0, tzinfo=UTC),
                merchant_raw_sanitized="WISE REMITTANCE CREDIT",
                source_channel="email",
                account_id=vcb_acct.id,
                metadata_json={"sender_domain": "vietcombank.com.vn"},
            ),
        )
        assert bad_outcome.action == "none"

        # Positive test: VCB inflow 8,250,000 VND (~1.79% FX fee -> inside +/-5% band -> LINKS!)
        good_outcome = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_a.id,
                tx_type="income",
                amount_original=Decimal("8250000.0000"),
                currency_original="VND",
                occurred_at=datetime(2026, 3, 16, 4, 0, tzinfo=UTC),
                merchant_raw_sanitized="WISE REMITTANCE VCB CREDIT",
                source_channel="email",
                account_id=vcb_acct.id,
                metadata_json={"sender_domain": "vietcombank.com.vn"},
            ),
        )
        assert good_outcome.action == "linked_transfer"
        assert good_outcome.override_tx_type == "transfer"
        assert good_outcome.transfer_group_id is not None
        assert good_outcome.matched_tx_id == wise_tx.id
        # Existing leg was updated atomically to share `transfer_group_id` and `tx_type='transfer'`
        assert wise_tx.tx_type == "transfer"
        assert wise_tx.transfer_group_id == good_outcome.transfer_group_id


@pytest.mark.asyncio
async def test_domestic_repayment_and_ewallet_topup_linking(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """MUFG -> PayPay Card repayment and PayPay Card -> PASMO top-up link via transfer_group_id."""
    user_a, _ = two_test_users
    resolver = EntityResolutionEngine(
        fx_service=FxService(settings=test_settings),
        gateway=llm_gateway,
        settings=test_settings,
    )

    async with db_manager.tenant_session(user_a.id) as session:
        mufg = Account(
            user_id=user_a.id,
            name="MUFG Bank",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            current_balance=Decimal("300000.0000"),
        )
        pp_card = Account(
            user_id=user_a.id,
            name="PayPay Card",
            institution="PayPay Card",
            currency="JPY",
            account_type="credit_card",
            current_balance=Decimal("0"),
        )
        pasmo = Account(
            user_id=user_a.id,
            name="Mobile PASMO",
            institution="PASMO",
            currency="JPY",
            account_type="e_wallet",
            current_balance=Decimal("5000.0000"),
        )
        session.add_all([mufg, pp_card, pasmo])
        await session.flush()

        # 1. MUFG -> PayPay Card repayment (45,000 JPY)
        mufg_debit = Transaction(
            user_id=user_a.id,
            account_id=mufg.id,
            tx_type="expense",
            amount_original=Decimal("45000.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("45000.0000"),
            occurred_at=datetime(2026, 3, 27, 1, 0, tzinfo=UTC),
            merchant_raw_sanitized="ペイペイカード引き落とし",
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
            metadata_json={"sender_domain": "bk.mufg.jp"},
        )
        session.add(mufg_debit)
        await session.flush()

        repay_out = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_a.id,
                tx_type="income",
                amount_original=Decimal("45000.0000"),
                currency_original="JPY",
                occurred_at=datetime(2026, 3, 27, 3, 0, tzinfo=UTC),
                merchant_raw_sanitized="PAYPAY CARD REPAYMENT RECEIVED",
                source_channel="email",
                account_id=pp_card.id,
                metadata_json={"sender_domain": "paypay-card.co.jp"},
            ),
        )
        assert repay_out.action == "linked_transfer"
        assert repay_out.override_tx_type == "transfer"
        assert repay_out.override_category_slug == "card_repayment"
        assert mufg_debit.transfer_group_id == repay_out.transfer_group_id

        # 2. PayPay Card -> Mobile PASMO top-up (5,000 JPY)
        card_topup = Transaction(
            user_id=user_a.id,
            account_id=pp_card.id,
            tx_type="expense",
            amount_original=Decimal("5000.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("5000.0000"),
            occurred_at=datetime(2026, 3, 28, 8, 0, tzinfo=UTC),
            merchant_raw_sanitized="モバイルPASMOチャージ",
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
            metadata_json={"sender_domain": "paypay-card.co.jp"},
        )
        session.add(card_topup)
        await session.flush()

        pasmo_in = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_a.id,
                tx_type="income",
                amount_original=Decimal("5000.0000"),
                currency_original="JPY",
                occurred_at=datetime(2026, 3, 28, 8, 1, tzinfo=UTC),
                merchant_raw_sanitized="PASMO TOP-UP CHARGE",
                source_channel="batch_screenshot",
                account_id=pasmo.id,
            ),
        )
        assert pasmo_in.action == "linked_transfer"
        assert pasmo_in.override_tx_type == "transfer"
        assert card_topup.transfer_group_id == pasmo_in.transfer_group_id


@pytest.mark.asyncio
async def test_negative_near_duplicate_two_distinct_coffees_20_minutes_apart_must_not_merge(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """Two distinct coffees 20 minutes apart MUST NOT falsely merge into a duplicate."""
    user_a, _ = two_test_users
    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)
    domain = f"card-{uuid.uuid4().hex[:8]}.smbc.test"

    t1 = datetime(2026, 3, 15, 9, 0, tzinfo=UTC)
    t2 = t1 + timedelta(minutes=20)

    r1 = await service.ingest_email(
        user_id=user_a.id,
        sender=f"alerts@{domain}",
        subject="SMBC Card Alert",
        body_text=(
            f"利用日時: {t1.strftime('%Y/%m/%d %H:%M')}\n"
            "ご利用先: STARBUCKS SHIBUYA\n"
            "ご利用金額: ¥550"
        ),
        message_id=f"coffee-1-{uuid.uuid4().hex[:6]}",
    )
    r2 = await service.ingest_email(
        user_id=user_a.id,
        sender=f"alerts@{domain}",
        subject="SMBC Card Alert",
        body_text=(
            f"利用日時: {t2.strftime('%Y/%m/%d %H:%M')}\n"
            "ご利用先: STARBUCKS SHIBUYA\n"
            "ご利用金額: ¥550"
        ),
        message_id=f"coffee-2-{uuid.uuid4().hex[:6]}",
    )

    assert r1.transactions_created == 1
    assert r2.transactions_created == 1
    assert r1.transactions[0].status != "merged_duplicate"
    assert r2.transactions[0].status != "merged_duplicate"
    assert r2.transactions[0].primary_tx_id is None
    assert r2.transactions[0].resolution_action == "none"

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        rows = (await ro.execute(select(Transaction))).scalars().all()
        assert len(rows) == 2
        assert all(tx.status != "merged_duplicate" for tx in rows)
        assert sum((Decimal(tx.amount_original) for tx in rows), Decimal("0")) == Decimal(
            "1100.0000"
        )


@pytest.mark.asyncio
async def test_stage2_llm_tie_breaker_resolves_ambiguous_receipt_card_pair(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """When merchant strings share zero tokens on a receipt+card pair, Stage 2 LLM resolves it."""
    _, user_b = two_test_users
    resolver = EntityResolutionEngine(
        fx_service=FxService(settings=test_settings),
        gateway=llm_gateway,
        settings=test_settings,
    )

    async with db_manager.tenant_session(user_b.id) as session:
        card_tx = Transaction(
            user_id=user_b.id,
            tx_type="expense",
            amount_original=Decimal("185000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("185000.0000"),
            occurred_at=datetime(2026, 3, 15, 11, 0, tzinfo=UTC),
            merchant_raw_sanitized="POS*998821-GRAB",
            source_channel="email",
            confidence_score=0.90,
            status="auto_confirmed",
            metadata_json={"sender_domain": "vietcombank.com.vn"},
        )
        session.add(card_tx)
        await session.flush()

        calls_before = mock_provider.call_count
        outcome = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_b.id,
                tx_type="expense",
                amount_original=Decimal("185000.0000"),
                currency_original="VND",
                occurred_at=datetime(2026, 3, 15, 11, 4, tzinfo=UTC),
                merchant_raw_sanitized="Banh Mi Huynh Hoa District 1",
                source_channel="receipt_photo",
                metadata_json={"items": ["2x Banh Mi Dac Biet"]},
            ),
        )
        assert outcome.used_llm_tie_breaker is True
        assert mock_provider.call_count == calls_before + 1
        assert outcome.action == "merged_duplicate"
        assert outcome.primary_tx_id == card_tx.id
        assert card_tx.merchant_raw_sanitized == "Banh Mi Huynh Hoa District 1"
