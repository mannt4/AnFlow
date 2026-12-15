"""Guest Auth, Rate Limiting, Stale Guest Cleanup & Paycheck-Cycle Safe-to-Spend Tests."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.api.ingest import get_ingestion_service
from app.core.auth import create_access_token
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.rate_limit import guest_session_limiter, onboarding_analyze_limiter
from app.db.models import (
    Account,
    Category,
    RecurringObligation,
    Transaction,
    User,
)
from app.ingestion.service import IngestionService
from app.ledger.fx_service import FxService
from app.ledger.safe_to_spend import SafeToSpendCalculator
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.main import create_app
from app.workers.scheduler import BackgroundWorkerRunner


@pytest.mark.asyncio
async def test_guest_session_rls_isolation_claim_email_and_409_conflict(
    api_client: AsyncClient,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify /auth/guest RLS isolation, claim_email upgrade, and 409 conflict handling."""
    existing_user, _ = two_test_users
    created_ids: list[uuid.UUID] = []

    try:
        g1_resp = await api_client.post("/api/v1/auth/guest")
        assert g1_resp.status_code == 200
        g1 = g1_resp.json()
        g1_id = uuid.UUID(g1["user"]["id"])
        created_ids.append(g1_id)
        assert g1["mode"] == "user"
        assert g1["user"]["email"].endswith("@guest.anflow.local")
        assert g1["user"]["settings_json"]["is_guest"] is True
        assert g1["user"]["settings_json"]["onboarding_completed"] is False

        g2_resp = await api_client.post("/api/v1/auth/guest")
        assert g2_resp.status_code == 200
        g2 = g2_resp.json()
        g2_id = uuid.UUID(g2["user"]["id"])
        created_ids.append(g2_id)

        g1_headers = {"Authorization": f"Bearer {g1['access_token']}"}
        g2_headers = {"Authorization": f"Bearer {g2['access_token']}"}

        # RLS Isolation: Guest 1 creates an account; Guest 2 sees 0 accounts
        acct_resp = await api_client.post(
            "/api/v1/accounts",
            headers=g1_headers,
            json={
                "name": "Guest1 Wallet",
                "institution": "PayPay",
                "currency": "JPY",
                "account_type": "e_wallet",
                "current_balance": "15000",
            },
        )
        assert acct_resp.status_code == 201

        g2_accts = await api_client.get("/api/v1/accounts", headers=g2_headers)
        assert g2_accts.status_code == 200
        assert g2_accts.json() == []

        # Duplicate email claim -> HTTP 409 with structured code="email_already_exists"
        conflict_resp = await api_client.post(
            "/api/v1/auth/claim-email",
            headers=g1_headers,
            json={"email": existing_user.email},
        )
        assert conflict_resp.status_code == 409
        assert conflict_resp.json()["code"] == "email_already_exists"

        # Claiming an unused email upgrades guest in-place and returns fresh JWT
        fresh_email = f"claimed.{uuid.uuid4().hex[:8]}@example.test"
        claim_ok = await api_client.post(
            "/api/v1/auth/claim-email",
            headers=g1_headers,
            json={"email": fresh_email},
        )
        assert claim_ok.status_code == 200
        body = claim_ok.json()
        assert body["user"]["email"] == fresh_email
        assert body["user"]["settings_json"]["is_guest"] is False
        assert body["access_token"] is not None

        me_resp = await api_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["email"] == fresh_email
    finally:
        if created_ids:
            async with db_manager.admin_session() as session:
                await session.execute(delete(User).where(User.id.in_(created_ids)))


@pytest.mark.asyncio
async def test_guest_rate_limiting_and_stale_guest_cleanup(
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
) -> None:
    """Verify IP rate limit (429), guest onboarding start limit (429), and stale guest purge."""
    limited_settings = Settings(
        app_env="test",
        llm_mode="mock",
        rate_limit_enabled=True,
        guest_rate_limit_per_hour=2,
        onboarding_analyze_rate_limit_per_guest=2,
    )
    app = create_app()
    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=limited_settings)
    app.dependency_overrides[get_settings] = lambda: limited_settings
    app.dependency_overrides[get_db_manager] = lambda: db_manager
    app.dependency_overrides[get_llm_gateway] = lambda: llm_gateway
    app.dependency_overrides[get_ingestion_service] = lambda: service

    guest_session_limiter.reset()
    onboarding_analyze_limiter.reset()
    created_ids: list[uuid.UUID] = []

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            ip_headers = {"X-Forwarded-For": "203.0.113.42"}
            r1 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            r2 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            r3 = await client.post("/api/v1/auth/guest", headers=ip_headers)
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers

            uid1 = uuid.UUID(r1.json()["user"]["id"])
            uid2 = uuid.UUID(r2.json()["user"]["id"])
            created_ids.extend([uid1, uid2])

            # Per-guest onboarding agent start rate limit (max 2 -> 3rd returns 429)
            g1_auth = {"Authorization": f"Bearer {r1.json()['access_token']}"}
            a1 = await client.post(
                "/api/v1/onboarding/agent/start",
                headers=g1_auth,
                json={"lang": "vi", "resume": False},
            )
            a2 = await client.post(
                "/api/v1/onboarding/agent/start",
                headers=g1_auth,
                json={"lang": "vi", "resume": False},
            )
            a3 = await client.post(
                "/api/v1/onboarding/agent/start",
                headers=g1_auth,
                json={"lang": "vi", "resume": False},
            )
            assert a1.status_code == 200
            assert a2.status_code == 200
            assert a3.status_code == 429

        claimed_old = User(
            id=uuid.uuid4(),
            email=f"old.claimed.{uuid.uuid4().hex[:8]}@example.test",
            display_name="Old Claimed",
            base_currency="JPY",
            timezone="Asia/Tokyo",
            ingest_alias_token=f"u_clm_{uuid.uuid4().hex[:8]}",
            settings_json={"is_guest": False, "onboarding_completed": True},
        )
        created_ids.append(claimed_old.id)
        stale_ts = datetime.now(UTC) - timedelta(days=9)
        async with db_manager.admin_session() as session:
            session.add(claimed_old)
            await session.flush()
            await session.execute(
                update(User).where(User.id.in_([uid1, claimed_old.id])).values(created_at=stale_ts)
            )

        runner = BackgroundWorkerRunner(db=db_manager, settings=limited_settings)
        purged = await runner.cleanup_stale_guests(max_age_days=7)
        assert purged >= 1

        async with db_manager.admin_session() as session:
            remaining = set(
                (await session.execute(select(User.id).where(User.id.in_(created_ids))))
                .scalars()
                .all()
            )
            assert uid1 not in remaining
            assert uid2 in remaining
            assert claimed_old.id in remaining
    finally:
        guest_session_limiter.reset()
        onboarding_analyze_limiter.reset()
        if created_ids:
            async with db_manager.admin_session() as session:
                await session.execute(delete(User).where(User.id.in_(created_ids)))


@pytest.mark.asyncio
async def test_paycheck_cycle_safe_to_spend_no_double_count_and_cash_buffer_warning(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Verify exact Decimal Paycheck-Cycle STS math, payday-25 bounds, no double-count & warning."""
    user_a, _ = two_test_users
    token, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    calc = SafeToSpendCalculator(fx_service=FxService(settings=test_settings))
    as_of = date(2026, 4, 5)

    patch_resp = await api_client.patch(
        "/api/v1/auth/me",
        headers=headers,
        json={
            "cycle_start_day": 25,
            "monthly_income": "280000",
            "monthly_savings_target": "40000",
            "budget_mode": "paycheck_cycle",
        },
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["settings_json"]["budget_mode"] == "paycheck_cycle"

    async with db_manager.tenant_session(user_a.id) as session:
        mufg = Account(
            user_id=user_a.id,
            name="MUFG Checking",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            current_balance=Decimal("500000.0000"),
        )
        session.add(mufg)
        await session.flush()
        mufg_id = mufg.id

        session.add_all(
            [
                RecurringObligation(
                    user_id=user_a.id,
                    name="Tokyo Rent",
                    merchant_pattern="SUUMO RENT",
                    amount=Decimal("70000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 4, 1),
                    is_confirmed=True,
                    detected_by="user",
                ),
                RecurringObligation(
                    user_id=user_a.id,
                    name="Mobile Phone",
                    merchant_pattern="IIJMIO",
                    amount=Decimal("2000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(2026, 4, 20),
                    is_confirmed=True,
                    detected_by="user",
                ),
            ]
        )
        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}
        session.add_all(
            [
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("70000.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("70000.0000"),
                    occurred_at=datetime(2026, 4, 1, 9, 0, tzinfo=UTC),
                    merchant_raw_sanitized="SUUMO RENT TOKYO",
                    merchant_normalized="SUUMO RENT TOKYO",
                    category_id=cats["housing_rent"],
                    source_channel="email",
                    confidence_score=0.98,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("800.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("800.0000"),
                    occurred_at=datetime(2026, 4, 2, 12, 0, tzinfo=UTC),
                    merchant_raw_sanitized="7-ELEVEN SHIBUYA",
                    merchant_normalized="7-ELEVEN SHIBUYA",
                    category_id=cats["convenience_store"],
                    source_channel="csv_pdf",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=user_a.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("1200.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("1200.0000"),
                    occurred_at=datetime(2026, 4, 3, 19, 0, tzinfo=UTC),
                    merchant_raw_sanitized="ICHIRAN RAMEN",
                    merchant_normalized="ICHIRAN RAMEN",
                    category_id=cats["food_dining"],
                    source_channel="csv_pdf",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
            ]
        )

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)

    assert sts.budget_mode == "paycheck_cycle"
    assert sts.days_remaining == 20
    assert sts.safe_to_spend_total == Decimal("166000.0000")
    assert sts.safe_to_spend_daily == Decimal("8300.0000")
    assert sts.cash_buffer_warning is False

    async with db_manager.tenant_session(user_a.id) as session:
        acct = (await session.execute(select(Account).where(Account.id == mufg_id))).scalar_one()
        acct.current_balance = Decimal("90000.0000")

    async with db_manager.readonly_tenant_session(user_a.id) as ro:
        sts_low = await calc.calculate(ro, user_id=user_a.id, as_of_date=as_of)
    assert sts_low.cash_buffer_warning is True
