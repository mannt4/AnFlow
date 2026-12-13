"""Exact Decimal tests for Multi-Currency FX, Safe-to-Spend & Guilt-Free Reconciliation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.auth import create_access_token
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import Account, Category, FxRateDaily, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService
from app.ledger.safe_to_spend import SafeToSpendCalculator, compute_cycle_bounds
from app.ledger.service import LedgerService


class _FakeLiveFxProvider:
    async def fetch_rates(self, base_currency: str) -> dict[str, Decimal]:
        if base_currency == "EUR":
            return {"JPY": Decimal("165.25000000"), "USD": Decimal("1.10000000")}
        return {}


@pytest.mark.asyncio
async def test_fx_service_direct_inverse_cross_provider_and_fallback_decimal_precision(
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify exact Decimal FX resolution across direct DB, inverse DB, cross-rate & provider."""
    user_a, _ = two_test_users
    fx = FxService(settings=test_settings, provider=_FakeLiveFxProvider())
    test_dates = [date(2025, 1, 1), date(2025, 1, 2)]

    async with db_manager.admin_session() as s_clean:
        await s_clean.execute(delete(FxRateDaily).where(FxRateDaily.rate_date <= date(2025, 1, 10)))

    try:
        async with db_manager.tenant_session(user_a.id) as session:
            # Direct DB rate
            await fx.upsert_rate(
                session,
                rate_date=date(2025, 1, 1),
                base_currency="USD",
                quote_currency="JPY",
                rate=Decimal("150.00000000"),
            )
            await fx.upsert_rate(
                session,
                rate_date=date(2025, 1, 1),
                base_currency="USD",
                quote_currency="VND",
                rate=Decimal("24000.00000000"),
            )

            # 1. Direct lookup
            q_direct = await fx.get_rate(
                session, from_currency="USD", to_currency="JPY", as_of_date=date(2025, 1, 5)
            )
            assert q_direct.source == "db_direct"
            assert q_direct.rate == Decimal("150.00000000")

            # 2. Inverse lookup (JPY -> USD = 1/150)
            q_inv = await fx.get_rate(
                session, from_currency="JPY", to_currency="USD", as_of_date=date(2025, 1, 5)
            )
            assert q_inv.source == "db_inverse"
            assert q_inv.rate == Decimal("0.00666667")

            # 3. Cross-rate via USD pivot: VND -> JPY = (1/24000) * 150 = 0.00625000 exactly!
            converted_exact, q_exact = await fx.convert_amount(
                session,
                amount=Decimal("16000000.0000"),
                from_currency="VND",
                to_currency="JPY",
                as_of_date=date(2025, 1, 1),
            )
            assert q_exact.source == "db_cross"
            assert q_exact.rate == Decimal("0.00625000")
            assert converted_exact == Decimal("100000.0000")

            # 4. Live provider fetch + DB caching
            q_live = await fx.get_rate(
                session,
                from_currency="EUR",
                to_currency="JPY",
                as_of_date=date(2025, 1, 2),
                allow_network=True,
            )
            assert q_live.source == "provider"
            assert q_live.rate == Decimal("165.25000000")

            # Subsequent call reads from DB cache!
            q_cached = await fx.get_rate(
                session,
                from_currency="EUR",
                to_currency="JPY",
                as_of_date=date(2025, 1, 2),
                allow_network=False,
            )
            assert q_cached.source == "db_direct"
            assert q_cached.rate == Decimal("165.25000000")
    finally:
        async with db_manager.admin_session() as s_clean:
            await s_clean.execute(delete(FxRateDaily).where(FxRateDaily.rate_date.in_(test_dates)))


def test_cycle_bounds_calculation() -> None:
    assert compute_cycle_bounds(date(2026, 3, 22), 1) == (date(2026, 3, 1), date(2026, 3, 31))
    assert compute_cycle_bounds(date(2026, 3, 10), 25) == (date(2026, 2, 25), date(2026, 3, 24))
    assert compute_cycle_bounds(date(2026, 3, 28), 25) == (date(2026, 3, 25), date(2026, 4, 24))


@pytest.mark.asyncio
async def test_exact_decimal_safe_to_spend_and_guilt_free_reconciliation_jpy_plus_vnd(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Exact Decimal Safe-to-Spend & Guilt-Free Reconciliation across mixed JPY + VND accounts."""
    user_a, _ = two_test_users
    token, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    fx = FxService(settings=test_settings)
    calc = SafeToSpendCalculator(fx_service=fx)
    ledger = LedgerService(fx_service=fx)

    as_of = date(2026, 2, 19)  # Feb 2026 has 28 days -> Feb 19..28 inclusive = 10 remaining days!

    async with db_manager.tenant_session(user_a.id) as session:
        # Configure user monthly savings target = 50,000 JPY, cycle_start_day = 1
        u_row = (await session.execute(select(User).where(User.id == user_a.id))).scalar_one()
        u_row.settings_json = {"monthly_savings_target": "50000", "cycle_start_day": 1}

        # Exact FX rate on 2026-02-19: 1 VND = 0.00625000 JPY (i.e. 160 VND = 1 JPY exactly!)
        await fx.upsert_rate(
            session,
            rate_date=as_of,
            base_currency="VND",
            quote_currency="JPY",
            rate=Decimal("0.00625000"),
        )

        # Mixed JPY + VND liquid accounts + 1 credit card
        mufg = Account(
            user_id=user_a.id,
            name="MUFG Checking",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            current_balance=Decimal("200000.0000"),
        )
        vcb = Account(
            user_id=user_a.id,
            name="Vietcombank VND",
            institution="VCB",
            currency="VND",
            account_type="bank",
            current_balance=Decimal("16000000.0000"),  # = 100,000.0000 JPY
        )
        cash_jpy = Account(
            user_id=user_a.id,
            name="Tokyo Cash Wallet",
            institution="Cash",
            currency="JPY",
            account_type="cash",
            current_balance=Decimal("20000.0000"),
        )
        card = Account(
            user_id=user_a.id,
            name="PayPay Card",
            institution="PayPay",
            currency="JPY",
            account_type="credit_card",
            current_balance=Decimal("-15000.0000"),  # Excluded from liquid balances
        )
        session.add_all([mufg, vcb, cash_jpy, card])
        await session.flush()
        cash_id = cash_jpy.id

        # Upcoming recurring obligations:
        # 1) Confirmed Rent 80,000 JPY due Feb 25 (counted)
        # 2) Confirmed VN Internet 320,000 VND (= 2,000 JPY) due Feb 24 (counted)
        # 3) Unconfirmed Ghost Sub 10,000 JPY due Feb 22 (NOT counted)
        # 4) Confirmed Next-Month Rent due Mar 25 (NOT counted in Feb cycle)
        session.add_all(
            [
                RecurringObligation(
                    user_id=user_a.id,
                    name="Tokyo Rent",
                    merchant_pattern="SUUMO",
                    amount=Decimal("80000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 2, 25),
                    is_confirmed=True,
                    detected_by="user",
                ),
                RecurringObligation(
                    user_id=user_a.id,
                    name="VN Family Fiber",
                    merchant_pattern="FPT TELECOM",
                    amount=Decimal("320000.0000"),
                    currency="VND",
                    cadence="monthly",
                    next_due_date=date(2026, 2, 24),
                    is_confirmed=True,
                    detected_by="user",
                ),
                RecurringObligation(
                    user_id=user_a.id,
                    name="Unconfirmed Ghost Sub",
                    merchant_pattern="GHOST",
                    amount=Decimal("10000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 2, 22),
                    is_confirmed=False,
                    detected_by="agent",
                ),
                RecurringObligation(
                    user_id=user_a.id,
                    name="Next Cycle Rent",
                    merchant_pattern="SUUMO",
                    amount=Decimal("80000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 3, 25),
                    is_confirmed=True,
                    detected_by="user",
                ),
            ]
        )

        food_cat = (
            await session.execute(select(Category).where(Category.slug == "food_dining"))
        ).scalar_one()

        # Transactions in Feb 2026:
        # - Legitimate expense: 3,500 JPY
        # - Transfer: 50,000 JPY (MUST BE EXCLUDED from spending totals!)
        # - Merged duplicate: 3,500 JPY (MUST BE EXCLUDED from spending totals!)
        session.add_all(
            [
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("3500.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("3500.0000"),
                    occurred_at=datetime(2026, 2, 10, 12, 0, tzinfo=UTC),
                    merchant_raw_sanitized="ICHIRAN RAMEN",
                    category_id=food_cat.id,
                    source_channel="email",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="transfer",
                    amount_original=Decimal("50000.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("50000.0000"),
                    occurred_at=datetime(2026, 2, 11, 12, 0, tzinfo=UTC),
                    merchant_raw_sanitized="WISE TRANSFER",
                    source_channel="email",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("3500.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("3500.0000"),
                    occurred_at=datetime(2026, 2, 10, 12, 1, tzinfo=UTC),
                    merchant_raw_sanitized="ICHIRAN RECEIPT DUP",
                    category_id=food_cat.id,
                    source_channel="receipt_photo",
                    confidence_score=0.95,
                    status="merged_duplicate",
                ),
            ]
        )

    # 1. Verify exact Decimal Safe-to-Spend math
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)

    assert sts.base_currency == "JPY"
    assert sts.days_remaining == 10
    assert sts.liquid_balance_base == Decimal("320000.0000")
    assert sts.credit_card_balance_base == Decimal("-15000.0000")
    assert sts.upcoming_obligations_base == Decimal("82000.0000")
    assert sts.monthly_savings_target_base == Decimal("50000.0000")
    # 320,000 - 82,000 - 50,000 = 188,000 JPY
    assert sts.safe_to_spend_total == Decimal("188000.0000")
    assert sts.safe_to_spend_daily == Decimal("18800.0000")
    assert sts.safe_to_spend_weekly == Decimal("131600.0000")
    # Spending strictly excludes transfer & merged_duplicate!
    assert sts.cycle_spent_base == Decimal("3500.0000")
    assert sts.excluded_transfers_count == 1
    assert sts.excluded_duplicates_count == 1

    # 2. Guilt-Free Reconciliation via REST API:
    #    Cash wallet actually holds 16,350 JPY (missing 3,650 JPY of unlogged konbini snacks)
    rec_resp = await api_client.post(
        f"/api/v1/accounts/{cash_id}/reconcile",
        headers=headers,
        json={"actual_balance": "16350", "note": "Weekly wallet check"},
    )
    assert rec_resp.status_code == 200
    rec = rec_resp.json()
    assert Decimal(rec["previous_balance"]) == Decimal("20000.0000")
    assert Decimal(rec["actual_balance"]) == Decimal("16350.0000")
    assert Decimal(rec["drift_original"]) == Decimal("-3650.0000")
    assert Decimal(rec["drift_base"]) == Decimal("-3650.0000")
    assert rec["category_slug"] == "balance_adjustment"
    assert rec["adjustment_tx_id"] is not None

    # Verify adjustment transaction is cleanly recorded and does NOT corrupt category budgets!
    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        adj_tx = (
            await ro.execute(select(Transaction).where(Transaction.id == rec["adjustment_tx_id"]))
        ).scalar_one()
        assert adj_tx.tx_type == "adjustment"
        assert adj_tx.source_channel == "reconciliation"
        assert adj_tx.amount_original == Decimal("-3650.0000")

        # Category spending breakdown still equals EXACTLY 3,500 JPY (adjustment excluded!)
        brk = await ledger.get_spending_breakdown(
            ro,
            user_id=user_a.id,
            start_date=date(2026, 2, 1),
            end_date=date(2026, 12, 31),
            group_by="category",
            currency_mode="base",
        )
        assert brk.total_net_spending_base == Decimal("3500.0000")
        assert brk.excluded_adjustments_count == 1
        assert brk.excluded_transfers_count == 1
        assert brk.excluded_duplicates_count == 1

        # Safe-to-Spend immediately reflects updated 16,350 JPY cash balance:
        # 316,350 - 82,000 - 50,000 = 184,350 JPY -> 18,435 JPY/day!
        sts_after = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)
        assert sts_after.liquid_balance_base == Decimal("316350.0000")
        assert sts_after.safe_to_spend_total == Decimal("184350.0000")
        assert sts_after.safe_to_spend_daily == Decimal("184350.0000") / Decimal("10")

    async with db_manager.admin_session() as s_clean:
        await s_clean.execute(delete(FxRateDaily).where(FxRateDaily.rate_date == as_of))
