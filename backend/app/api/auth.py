"""Auth API endpoints: JWT Dev Token, 1-Click Recruiter Sandbox, Google OAuth, and Profile."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.auth import (
    create_access_token,
    get_current_user_id,
    verify_google_id_token,
)
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService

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
                settings_json={"monthly_savings_target": "30000", "cycle_start_day": 1},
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
            settings_json={"monthly_savings_target": "30000", "cycle_start_day": 1},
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
        user.settings_json = s_json
        await session.flush()
        return _to_profile(user, settings)
