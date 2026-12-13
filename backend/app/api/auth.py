"""Auth API endpoints: JWT Dev Token, 1-Click Recruiter Sandbox, Google OAuth, and Profile."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.ledger import AccountResponse, ObligationResponse
from app.core.auth import (
    create_access_token,
    get_current_user_id,
    verify_google_id_token,
)
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.safe_to_spend import (
    SafeToSpendCalculator,
    SafeToSpendResult,
    compute_cycle_bounds,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class UserProfileResponse(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    base_currency: str
    timezone: str
    ingest_alias_token: str
    ingest_email: str
    gmail_forward_status: str
    gmail_verify_url: str | None = None
    gmail_verify_code: str | None = None
    settings_json: dict[str, Any] = Field(default_factory=dict)


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    mode: Literal["user", "sandbox"]
    user: UserProfileResponse


class DevTokenRequest(BaseModel):
    user_id: uuid.UUID | None = None
    email: str | None = Field(default=None, max_length=320)
    display_name: str = Field(default="Dev User", max_length=120)
    base_currency: str = Field(default="JPY", min_length=3, max_length=3)
    timezone: str = Field(default="Asia/Tokyo", max_length=64)


class GoogleAuthRequest(BaseModel):
    id_token: str = Field(min_length=10)


class UpdateProfileRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    base_currency: str | None = Field(default=None, min_length=3, max_length=3)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    monthly_savings_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    cycle_start_day: int | None = Field(default=None, ge=1, le=28)
    onboarding_completed: bool | None = None


class OnboardingAccountInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    institution: str | None = Field(default=None, max_length=120)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    account_type: Literal["bank", "credit_card", "e_wallet", "cash"] = "bank"
    opening_balance: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))


class OnboardingRequest(BaseModel):
    base_currency: Literal["JPY", "VND"] = "JPY"
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    accounts: list[OnboardingAccountInput] = Field(default_factory=list, max_length=5)
    monthly_fixed_bills: Decimal | None = Field(default=None, ge=Decimal("0"))
    monthly_savings_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    onboarding_completed: bool = True


class OnboardingResponse(BaseModel):
    user: UserProfileResponse
    accounts: list[AccountResponse]
    recurring_obligation: ObligationResponse | None = None
    safe_to_spend: SafeToSpendResult


ONBOARDING_BILLS_PATTERN = "ONBOARDING_FIXED_BILLS"


def _to_profile(user: User, settings: Settings) -> UserProfileResponse:
    return UserProfileResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        base_currency=user.base_currency,
        timezone=user.timezone,
        ingest_alias_token=user.ingest_alias_token,
        ingest_email=f"{user.ingest_alias_token}@{settings.ingest_email_domain}",
        gmail_forward_status=user.gmail_forward_status,
        gmail_verify_url=user.gmail_verify_url,
        gmail_verify_code=user.gmail_verify_code,
        settings_json=dict(user.settings_json or {}),
    )


@router.post("/dev-token", response_model=AuthTokenResponse)
async def issue_dev_token(
    payload: DevTokenRequest,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AuthTokenResponse:
    """Issue a signed JWT for local dev/testing (strictly disabled in production)."""
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dev token endpoint is disabled in production",
        )

    user: User | None = None
    if payload.user_id is not None:
        async with db.tenant_session(payload.user_id) as session:
            user = (
                await session.execute(select(User).where(User.id == payload.user_id))
            ).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    elif payload.email:
        existing_uid = await db.resolve_user_id_by_email(payload.email)
        if existing_uid is not None:
            async with db.tenant_session(existing_uid) as session:
                user = (
                    await session.execute(select(User).where(User.id == existing_uid))
                ).scalar_one()
        else:
            suffix = uuid.uuid4().hex[:10]
            user = User(
                id=uuid.uuid4(),
                email=payload.email.strip().lower(),
                display_name=payload.display_name,
                base_currency=payload.base_currency.upper(),
                timezone=payload.timezone,
                ingest_alias_token=f"u_{suffix}",
                settings_json={
                    "monthly_savings_target": "0",
                    "cycle_start_day": 1,
                    "onboarding_completed": False,
                },
            )
            async with db.admin_session() as session:
                session.add(user)
    else:
        suffix = uuid.uuid4().hex[:10]
        user = User(
            id=uuid.uuid4(),
            email=f"dev.{suffix}@anflow.local",
            display_name=payload.display_name,
            base_currency=payload.base_currency.upper(),
            timezone=payload.timezone,
            ingest_alias_token=f"u_dev_{suffix}",
            settings_json={
                "monthly_savings_target": "0",
                "cycle_start_day": 1,
                "onboarding_completed": False,
            },
        )
        async with db.admin_session() as session:
            session.add(user)

    token, expires_in = create_access_token(
        user_id=user.id, email=user.email, mode="user", settings=settings
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=expires_in,
        mode="user",
        user=_to_profile(user, settings),
    )


@router.post("/sandbox", response_model=AuthTokenResponse)
async def create_sandbox_session(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AuthTokenResponse:
    """Spin up an isolated ephemeral Recruiter Sandbox user seeded with Tokyo + Saigon data."""
    suffix = uuid.uuid4().hex[:10]
    sandbox_user = User(
        id=uuid.uuid4(),
        email=f"sandbox.{suffix}@demo.anflow.app",
        display_name="Minh (Tokyo / Saigon Demo)",
        base_currency="JPY",
        timezone="Asia/Tokyo",
        ingest_alias_token=f"u_demo_{suffix}",
        settings_json={
            "is_sandbox": True,
            "onboarding_completed": True,
            "monthly_savings_target": "40000",
            "cycle_start_day": 1,
        },
    )
    async with db.admin_session() as session:
        session.add(sandbox_user)

    # Seed realistic multi-currency accounts, FX rates, obligations & sample transactions via RLS
    today = datetime.now(UTC).date()
    fx = FxService(settings=settings)
    async with db.tenant_session(sandbox_user.id) as session:
        await fx.upsert_rate(
            session,
            rate_date=today,
            base_currency="JPY",
            quote_currency="VND",
            rate=Decimal("168.00000000"),
        )
        mufg = Account(
            user_id=sandbox_user.id,
            name="MUFG Main Checking",
            institution="MUFG",
            currency="JPY",
            account_type="bank",
            last4_masked="****1024",
            current_balance=Decimal("245000.0000"),
        )
        paypay = Account(
            user_id=sandbox_user.id,
            name="PayPay Wallet",
            institution="PayPay",
            currency="JPY",
            account_type="e_wallet",
            current_balance=Decimal("18500.0000"),
        )
        cash_jpy = Account(
            user_id=sandbox_user.id,
            name="Tokyo Cash Wallet",
            institution="Cash",
            currency="JPY",
            account_type="cash",
            current_balance=Decimal("12000.0000"),
        )
        vcb = Account(
            user_id=sandbox_user.id,
            name="Vietcombank Savings",
            institution="VCB",
            currency="VND",
            account_type="bank",
            last4_masked="****8891",
            current_balance=Decimal("16800000.0000"),
        )
        session.add_all([mufg, paypay, cash_jpy, vcb])
        await session.flush()

        cats = {c.slug: c.id for c in (await session.execute(select(Category))).scalars().all()}
        now_utc = datetime.now(UTC)

        session.add_all(
            [
                RecurringObligation(
                    user_id=sandbox_user.id,
                    name="Tokyo Apartment Rent",
                    merchant_pattern="SUUMO RENT",
                    amount=Decimal("85000.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=date(today.year, today.month, min(28, max(today.day, 25))),
                    is_confirmed=True,
                    detected_by="user",
                ),
                RecurringObligation(
                    user_id=sandbox_user.id,
                    name="Netflix Japan",
                    merchant_pattern="NETFLIX",
                    amount=Decimal("1490.0000"),
                    currency="JPY",
                    cadence="monthly",
                    next_due_date=today + timedelta(days=2),
                    is_confirmed=False,
                    detected_by="agent",
                ),
                Transaction(
                    user_id=sandbox_user.id,
                    account_id=paypay.id,
                    tx_type="expense",
                    amount_original=Decimal("1150.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("1150.0000"),
                    occurred_at=now_utc - timedelta(days=1),
                    merchant_raw_sanitized="ICHIRAN RAMEN SHIBUYA",
                    merchant_normalized="ICHIRAN RAMEN SHIBUYA",
                    category_id=cats.get("food_dining"),
                    source_channel="batch_screenshot",
                    confidence_score=0.95,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=sandbox_user.id,
                    account_id=vcb.id,
                    tx_type="expense",
                    amount_original=Decimal("500000.0000"),
                    currency_original="VND",
                    fx_rate_to_base=Decimal("0.00595238"),
                    amount_base=Decimal("2976.1900"),
                    occurred_at=now_utc - timedelta(days=2),
                    merchant_raw_sanitized="GRABFOOD SAIGON",
                    merchant_normalized="GRABFOOD SAIGON",
                    category_id=cats.get("food_dining"),
                    source_channel="email",
                    confidence_score=0.93,
                    status="auto_confirmed",
                ),
                Transaction(
                    user_id=sandbox_user.id,
                    account_id=mufg.id,
                    tx_type="expense",
                    amount_original=Decimal("6400.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("6400.0000"),
                    occurred_at=now_utc - timedelta(hours=4),
                    merchant_raw_sanitized="KOBAYASHI CLINIC TOKYO",
                    merchant_normalized="KOBAYASHI CLINIC TOKYO",
                    category_id=cats.get("other_expense"),
                    source_channel="email",
                    confidence_score=0.55,
                    status="needs_review",
                ),
            ]
        )

    token, expires_in = create_access_token(
        user_id=sandbox_user.id,
        email=sandbox_user.email,
        mode="sandbox",
        settings=settings,
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=expires_in,
        mode="sandbox",
        user=_to_profile(sandbox_user, settings),
    )


@router.post("/google", response_model=AuthTokenResponse)
async def login_with_google(
    payload: GoogleAuthRequest,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AuthTokenResponse:
    """Verify Google OAuth ID token, upsert user, and mint AnFlow Bearer JWT."""
    claims = await verify_google_id_token(payload.id_token, settings=settings)

    existing_uid = await db.resolve_user_id_by_email(claims.email)
    if existing_uid is not None:
        async with db.tenant_session(existing_uid) as session:
            user = (await session.execute(select(User).where(User.id == existing_uid))).scalar_one()
    else:
        suffix = uuid.uuid4().hex[:10]
        user = User(
            id=uuid.uuid4(),
            email=claims.email,
            display_name=claims.display_name,
            base_currency="JPY",
            timezone="Asia/Tokyo",
            ingest_alias_token=f"u_{suffix}",
            settings_json={
                "google_sub": claims.sub,
                "monthly_savings_target": "0",
                "cycle_start_day": 1,
                "onboarding_completed": False,
            },
        )
        async with db.admin_session() as session:
            session.add(user)

    token, expires_in = create_access_token(
        user_id=user.id, email=user.email, mode="user", settings=settings
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=expires_in,
        mode="user",
        user=_to_profile(user, settings),
    )


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> UserProfileResponse:
    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        return _to_profile(user, settings)


@router.patch("/me", response_model=UserProfileResponse)
async def update_me(
    payload: UpdateProfileRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> UserProfileResponse:
    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        if payload.display_name is not None:
            user.display_name = payload.display_name
        if payload.base_currency is not None:
            user.base_currency = payload.base_currency.upper()
        if payload.timezone is not None:
            user.timezone = payload.timezone

        s_json = dict(user.settings_json or {})
        if payload.monthly_savings_target is not None:
            s_json["monthly_savings_target"] = str(payload.monthly_savings_target)
        if payload.cycle_start_day is not None:
            s_json["cycle_start_day"] = payload.cycle_start_day
        if payload.onboarding_completed is not None:
            s_json["onboarding_completed"] = payload.onboarding_completed
        user.settings_json = s_json
        await session.flush()
        return _to_profile(user, settings)


@router.post("/onboarding", response_model=OnboardingResponse)
async def complete_quick_onboarding(
    payload: OnboardingRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> OnboardingResponse:
    """Save 3-step quick onboarding preferences, starter wallets, fixed bills & Safe-to-Spend."""
    eff_currency = payload.base_currency.upper()
    eff_timezone = payload.timezone or (
        "Asia/Tokyo" if eff_currency == "JPY" else "Asia/Ho_Chi_Minh"
    )
    try:
        tz = ZoneInfo(eff_timezone)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid timezone: {eff_timezone}",
        ) from exc

    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        user.base_currency = eff_currency
        user.timezone = eff_timezone

        s_json = dict(user.settings_json or {})
        if payload.monthly_savings_target is not None:
            s_json["monthly_savings_target"] = str(quantize_money(payload.monthly_savings_target))
        elif "monthly_savings_target" not in s_json:
            s_json["monthly_savings_target"] = "0"
        s_json["onboarding_completed"] = payload.onboarding_completed
        user.settings_json = s_json

        # Upsert starter accounts cleanly (idempotent by case-insensitive name + currency)
        existing_accounts = (
            (await session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        acct_index = {(a.name.strip().lower(), a.currency.upper()): a for a in existing_accounts}

        for item in payload.accounts:
            clean_name = item.name.strip()
            if not clean_name:
                continue
            acct_ccy = (item.currency or eff_currency).upper()
            bal = quantize_money(item.opening_balance)
            key = (clean_name.lower(), acct_ccy)
            existing_acct = acct_index.get(key)
            if existing_acct is not None:
                existing_acct.current_balance = bal
                existing_acct.account_type = item.account_type
                if item.institution is not None:
                    existing_acct.institution = item.institution
            else:
                new_acct = Account(
                    user_id=user_id,
                    name=clean_name,
                    institution=item.institution or clean_name,
                    currency=acct_ccy,
                    account_type=item.account_type,
                    current_balance=bal,
                )
                session.add(new_acct)
                acct_index[key] = new_acct

        # Optional monthly fixed bills total (confirmed obligation inside current cycle)
        cycle_start_day = int(s_json.get("cycle_start_day", 1) or 1)
        effective_date = datetime.now(tz).date()
        _, cycle_end = compute_cycle_bounds(effective_date, cycle_start_day)

        existing_ob = (
            await session.execute(
                select(RecurringObligation).where(
                    RecurringObligation.merchant_pattern == ONBOARDING_BILLS_PATTERN
                )
            )
        ).scalar_one_or_none()

        obligation_row: RecurringObligation | None = existing_ob
        if payload.monthly_fixed_bills is not None:
            if payload.monthly_fixed_bills > Decimal("0"):
                bills_amt = quantize_money(payload.monthly_fixed_bills)
                if existing_ob is not None:
                    existing_ob.amount = bills_amt
                    existing_ob.currency = eff_currency
                    existing_ob.next_due_date = cycle_end
                    existing_ob.is_confirmed = True
                    obligation_row = existing_ob
                else:
                    obligation_row = RecurringObligation(
                        user_id=user_id,
                        name="Monthly Fixed Bills",
                        merchant_pattern=ONBOARDING_BILLS_PATTERN,
                        amount=bills_amt,
                        currency=eff_currency,
                        cadence="monthly",
                        next_due_date=cycle_end,
                        is_confirmed=True,
                        detected_by="user",
                    )
                    session.add(obligation_row)
            elif existing_ob is not None:
                await session.delete(existing_ob)
                obligation_row = None

        await session.flush()

        all_accounts = (
            (await session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        calc = SafeToSpendCalculator(fx_service=FxService(settings=settings))
        sts = await calc.calculate(session, user_id=user_id)

        return OnboardingResponse(
            user=_to_profile(user, settings),
            accounts=[
                AccountResponse(
                    id=a.id,
                    name=a.name,
                    institution=a.institution,
                    currency=a.currency,
                    account_type=a.account_type,
                    last4_masked=a.last4_masked,
                    current_balance=a.current_balance,
                    last_reconciled_at=a.last_reconciled_at,
                    created_at=a.created_at,
                )
                for a in all_accounts
            ],
            recurring_obligation=(
                ObligationResponse(
                    id=obligation_row.id,
                    name=obligation_row.name,
                    merchant_pattern=obligation_row.merchant_pattern,
                    amount=obligation_row.amount,
                    currency=obligation_row.currency,
                    cadence=obligation_row.cadence,
                    next_due_date=obligation_row.next_due_date,
                    is_confirmed=obligation_row.is_confirmed,
                    detected_by=obligation_row.detected_by,
                    created_at=obligation_row.created_at,
                )
                if obligation_row is not None
                else None
            ),
            safe_to_spend=sts,
        )


@router.post("/confirm-forwarding", response_model=UserProfileResponse)
async def confirm_email_forwarding(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> UserProfileResponse:
    """Mark intercepted email forwarding verification as confirmed and purge short-TTL token."""
    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        user.gmail_forward_status = "verified"
        user.gmail_verify_url = None
        user.gmail_verify_code = None
        user.gmail_verify_expires_at = None
        await session.flush()
        return _to_profile(user, settings)
