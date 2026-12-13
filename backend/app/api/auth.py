"""Auth API endpoints: JWT Dev Token, 1-Click Recruiter Sandbox, Google OAuth, and Profile."""

from __future__ import annotations

import calendar
import re
import unicodedata
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.api.ingest import get_ingestion_service
from app.api.ledger import (
    AccountResponse,
    AccountUsageMode,
    ObligationResponse,
    _normalize_usage_mode,
)
from app.core.auth import (
    create_access_token,
    decode_access_token,
    get_current_user_id,
    verify_google_id_token,
)
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.errors import StructuredHTTPException
from app.core.rate_limit import extract_client_ip, guest_session_limiter
from app.db.models import (
    Account,
    Category,
    IngestJob,
    RecurringObligation,
    Transaction,
    User,
    UserRule,
)
from app.ingestion.schemas import ExtractedTransactionItem, TxType
from app.ingestion.service import IngestionService
from app.intelligence.memory import _rule_matches
from app.intelligence.onboarding_profiler import (
    STAGED_TTL_HOURS,
    ClarificationQuestionKind,
    LivingContext,
    TransitIcMode,
)
from app.ledger.fx_service import FxService, fallback_cross_rate, quantize_money
from app.ledger.safe_to_spend import (
    SafeToSpendCalculator,
    SafeToSpendResult,
    compute_cycle_bounds,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_EMAIL_FORMAT_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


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
    monthly_income: Decimal | None = Field(default=None, ge=Decimal("0"))
    budget_mode: Literal["paycheck_cycle", "liquid_balance"] | None = None
    cycle_start_day: int | None = Field(default=None, ge=1, le=28)
    onboarding_completed: bool | None = None


class ClaimEmailRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class ImportStagedFromGuestRequest(BaseModel):
    analysis_id: uuid.UUID
    guest_token: str = Field(min_length=10)


class ImportStagedResponse(BaseModel):
    imported_transactions_count: int = 0
    skipped_duplicates_count: int = 0


class OnboardingAccountInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    institution: str | None = Field(default=None, max_length=120)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    account_type: Literal["bank", "credit_card", "e_wallet", "cash"] = "bank"
    usage_mode: AccountUsageMode = "daily"
    opening_balance: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))

    @field_validator("currency")
    @classmethod
    def _validate_iso_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        ccy = value.strip().upper()
        if not _ISO_CURRENCY_RE.match(ccy):
            raise ValueError("Currency must be a 3-letter ISO-4217 code (e.g. JPY, VND, USD).")
        return ccy


class OnboardingObligationInput(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    amount: Decimal = Field(gt=Decimal("0"))
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    due_day: int = Field(default=25, ge=1, le=28)
    enabled: bool = True
    merchant_pattern: str | None = Field(default=None, max_length=255)


class ClarificationAnswerInput(BaseModel):
    question_id: str = Field(min_length=1, max_length=120)
    selected_option: str = Field(min_length=1, max_length=64)
    kind: ClarificationQuestionKind | None = None
    merchant_pattern: str | None = Field(default=None, max_length=255)
    account_institution: str | None = Field(default=None, max_length=120)
    amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    due_day: int | None = Field(default=None, ge=1, le=28)


class OnboardingRequest(BaseModel):
    base_currency: Literal["JPY", "VND"] = "JPY"
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    living_context: LivingContext | None = None
    transit_ic_mode: TransitIcMode | None = None
    cycle_start_day: int = Field(default=1, ge=1, le=28)
    monthly_income: Decimal | None = Field(default=None, ge=Decimal("0"))
    observed_monthly_savings_base: Decimal | None = Field(default=None, ge=Decimal("0"))
    budget_mode: Literal["paycheck_cycle", "liquid_balance"] | None = None
    accounts: list[OnboardingAccountInput] = Field(default_factory=list, max_length=20)
    obligations: list[OnboardingObligationInput] = Field(default_factory=list, max_length=25)
    clarification_answers: list[ClarificationAnswerInput] = Field(
        default_factory=list, max_length=10
    )
    monthly_fixed_bills: Decimal | None = Field(default=None, ge=Decimal("0"))
    monthly_savings_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    claim_email: str | None = Field(default=None, max_length=320)
    analysis_id: uuid.UUID | None = None
    import_transactions: bool = True
    onboarding_completed: bool = True


class OnboardingResponse(BaseModel):
    user: UserProfileResponse
    accounts: list[AccountResponse]
    recurring_obligation: ObligationResponse | None = None
    obligations: list[ObligationResponse] = Field(default_factory=list)
    safe_to_spend: SafeToSpendResult
    imported_transactions_count: int = 0
    skipped_duplicates_count: int = 0
    created_rules_count: int = 0
    access_token: str | None = None
    expires_in: int | None = None


def _build_rule_condition_for_clarification(merchant_pattern: str) -> dict[str, Any]:
    """Build an NFKC-safe deterministic `UserRule` predicate for Day-1 onboarding answers."""
    norm = unicodedata.normalize("NFKC", (merchant_pattern or "").strip())
    low = norm.lower()
    if any(tok in low for tok in ("dcom", "ディコミュニケーションズ", "デイコミユニケーシヨンス")):
        return {"merchant_regex": "dcom|ディコミュニケーションズ|デイコミユニケーシヨンス"}
    if "wise" in low or "transferwise" in low:
        return {"merchant_regex": r"\bwise\b|transferwise"}
    if "smiles" in low or "デジタルワレット" in norm:
        return {"merchant_regex": r"\bsmiles\b|デジタルワレット"}
    if "sbi remit" in low or "sbiレミット" in low:
        return {"merchant_regex": r"sbi\s*remit|sbiレミット"}
    if any(tok in low for tok in ("楽天証券", "ラクテンシヨウケン", "rakuten sec", "rakuten_sec")):
        return {"merchant_regex": r"楽天証券|ラクテンシヨウケン|rakuten\s*sec"}
    if any(tok in low for tok in ("sbi証券", "エスビーアイシヨウケン", "sbi sec", "sbi_sec")):
        return {"merchant_regex": r"sbi証券|エスビーアイシヨウケン|sbi\s*sec"}
    return {"merchant_contains": norm[:120]}


ONBOARDING_BILLS_PATTERN = "ONBOARDING_FIXED_BILLS"


def _resolve_due_date_in_cycle(cycle_start: date, cycle_end: date, due_day: int) -> date:
    """Place a monthly `due_day` (1..28) accurately inside `[cycle_start, cycle_end]`."""
    clamped = max(1, min(28, int(due_day)))
    for year, month in ((cycle_start.year, cycle_start.month), (cycle_end.year, cycle_end.month)):
        last_dom = calendar.monthrange(year, month)[1]
        candidate = date(year, month, min(clamped, last_dom))
        if cycle_start <= candidate <= cycle_end:
            return candidate
    return cycle_end


def _normalize_claim_email(raw_email: str) -> str:
    cleaned = raw_email.strip().lower()
    if not _EMAIL_FORMAT_RE.match(cleaned):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Please provide a valid email address.",
        )
    return cleaned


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


@router.post("/guest", response_model=AuthTokenResponse)
async def create_guest_session(
    request: Request,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AuthTokenResponse:
    """Provision an isolated ephemeral guest user (Zero Login Wall, full PostgreSQL RLS)."""
    if settings.effective_rate_limit_enabled:
        client_ip = extract_client_ip(request)
        allowed, retry_after = guest_session_limiter.check_and_record(
            f"ip:{client_ip}",
            limit=settings.guest_rate_limit_per_hour,
            window_seconds=3600,
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many guest sessions from this IP address. Please try again shortly.",
                headers={"Retry-After": str(retry_after)},
            )

    suffix = uuid.uuid4().hex[:10]
    guest_user = User(
        id=uuid.uuid4(),
        email=f"guest.{suffix}@guest.anflow.local",
        display_name="Guest",
        base_currency="JPY",
        timezone="Asia/Tokyo",
        ingest_alias_token=f"u_guest_{suffix}",
        settings_json={
            "is_guest": True,
            "onboarding_completed": False,
            "monthly_savings_target": "0",
            "cycle_start_day": 1,
        },
    )
    async with db.admin_session() as session:
        session.add(guest_user)

    token, expires_in = create_access_token(
        user_id=guest_user.id, email=guest_user.email, mode="user", settings=settings
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=expires_in,
        mode="user",
        user=_to_profile(guest_user, settings),
    )


@router.post("/claim-email", response_model=AuthTokenResponse)
async def claim_guest_email(
    payload: ClaimEmailRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AuthTokenResponse:
    """Upgrade a guest account in-place to a permanent email, or return 409 if email exists."""
    target_email = _normalize_claim_email(payload.email)
    existing_uid = await db.resolve_user_id_by_email(target_email)
    if existing_uid is not None and existing_uid != user_id:
        raise StructuredHTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An AnFlow account with this email already exists.",
            code="email_already_exists",
            extra={"email": target_email},
        )

    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        user.email = target_email
        if user.display_name.strip().lower() in ("guest", "anflow guest", ""):
            user.display_name = target_email.split("@", 1)[0][:120]
        s_json = dict(user.settings_json or {})
        s_json["is_guest"] = False
        user.settings_json = s_json
        await session.flush()

    token, expires_in = create_access_token(
        user_id=user.id, email=user.email, mode="user", settings=settings
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=expires_in,
        mode="user",
        user=_to_profile(user, settings),
    )


@router.post("/import-staged-from-guest", response_model=ImportStagedResponse)
async def import_staged_analysis_from_guest(
    payload: ImportStagedFromGuestRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> ImportStagedResponse:
    """Transfer & import a guest's server-staged `analysis_id` into an existing account cleanly."""
    guest_claims = decode_access_token(payload.guest_token, settings=settings)
    try:
        guest_uid = uuid.UUID(guest_claims.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid guest session token.",
        ) from exc

    staged_items: list[ExtractedTransactionItem] = []
    async with db.tenant_session(guest_uid) as guest_session:
        guest_user = (
            await guest_session.execute(select(User).where(User.id == guest_uid))
        ).scalar_one_or_none()
        if guest_user is None or not bool((guest_user.settings_json or {}).get("is_guest", False)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Source session is not an active guest session.",
            )

        job = (
            await guest_session.execute(
                select(IngestJob).where(
                    IngestJob.id == payload.analysis_id,
                    IngestJob.job_type == "onboarding_analysis",
                )
            )
        ).scalar_one_or_none()
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Staged onboarding analysis not found.",
            )

        if datetime.now(UTC) - job.created_at > timedelta(hours=STAGED_TTL_HOURS):
            job.payload_json = {"purged": True, "reason": "expired"}
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Staged onboarding analysis has expired.",
            )

        raw_staged = list((job.payload_json or {}).get("staged_transactions") or [])
        staged_items = [ExtractedTransactionItem.model_validate(row) for row in raw_staged]
        job.payload_json = {
            "purged": True,
            "transferred": True,
            "imported_count": len(staged_items),
        }
        job.completed_at = datetime.now(UTC)

    if not staged_items:
        return ImportStagedResponse(imported_transactions_count=0, skipped_duplicates_count=0)

    ingest_res = await ingestion_service.ingest_staged_onboarding_items(
        user_id=user_id,
        items=staged_items,
    )
    return ImportStagedResponse(
        imported_transactions_count=ingest_res.transactions_created,
        skipped_duplicates_count=ingest_res.transactions_skipped_duplicate,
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
            "budget_mode": "liquid_balance",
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
        if payload.monthly_income is not None:
            s_json["monthly_income"] = str(quantize_money(payload.monthly_income))
        if payload.budget_mode is not None:
            s_json["budget_mode"] = payload.budget_mode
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
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> OnboardingResponse:
    """Confirm AI Auto-Setup profile, optional email claim, and server-staged history import."""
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

    # 1. Validate optional claim_email BEFORE mutating anything or purging staged analysis_id
    normalized_claim_email: str | None = None
    if payload.claim_email and payload.claim_email.strip():
        normalized_claim_email = _normalize_claim_email(payload.claim_email)
        existing_uid = await db.resolve_user_id_by_email(normalized_claim_email)
        if existing_uid is not None and existing_uid != user_id:
            raise StructuredHTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An AnFlow account with this email already exists.",
                code="email_already_exists",
                extra={"email": normalized_claim_email},
            )

    staged_items: list[ExtractedTransactionItem] = []
    staged_autoforward_banks: list[str] = []
    staged_clarifications: dict[str, dict[str, Any]] = {}
    staged_living_context: str | None = None
    staged_transit_mode: str | None = None
    staged_observed_savings: Decimal | None = None
    created_rules_count = 0
    minted_token: str | None = None
    minted_expires_in: int | None = None
    legacy_ob_id: uuid.UUID | None = None

    # 2. Validate staged `analysis_id` ownership (strict RLS) & persist profile/wallets/obligations
    async with db.tenant_session(user_id) as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        if payload.analysis_id is not None:
            staged_job = (
                await session.execute(
                    select(IngestJob).where(
                        IngestJob.id == payload.analysis_id,
                        IngestJob.job_type == "onboarding_analysis",
                    )
                )
            ).scalar_one_or_none()
            if staged_job is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Staged onboarding analysis not found.",
                )
            if datetime.now(UTC) - staged_job.created_at > timedelta(hours=STAGED_TTL_HOURS):
                staged_job.payload_json = {"purged": True, "reason": "expired"}
                await session.flush()
                raise HTTPException(
                    status_code=status.HTTP_410_GONE,
                    detail="Staged onboarding analysis has expired (24h limit).",
                )
            job_payload = dict(staged_job.payload_json or {})
            if not job_payload.get("purged"):
                raw_rows = list(job_payload.get("staged_transactions") or [])
                staged_items = [ExtractedTransactionItem.model_validate(row) for row in raw_rows]
                staged_autoforward_banks = [
                    str(b) for b in (job_payload.get("supports_email_autoforward_banks") or [])
                ]
                for raw_q in job_payload.get("clarification_questions") or []:
                    if isinstance(raw_q, dict) and raw_q.get("id"):
                        staged_clarifications[str(raw_q["id"])] = raw_q
                if job_payload.get("living_context") in ("jp", "jp_vn_bridge", "vn"):
                    staged_living_context = str(job_payload["living_context"])
                if job_payload.get("effective_transit_ic_mode") in (
                    "topup_as_transport",
                    "itemized",
                ):
                    staged_transit_mode = str(job_payload["effective_transit_ic_mode"])
                if job_payload.get("observed_monthly_savings_base") is not None:
                    try:
                        staged_observed_savings = quantize_money(
                            Decimal(str(job_payload["observed_monthly_savings_base"]))
                        )
                    except (InvalidOperation, ValueError):
                        staged_observed_savings = None

        user.base_currency = eff_currency
        user.timezone = eff_timezone

        s_json = dict(user.settings_json or {})
        s_json["cycle_start_day"] = int(payload.cycle_start_day)
        if payload.monthly_income is not None:
            s_json["monthly_income"] = str(quantize_money(payload.monthly_income))
        eff_living_ctx = payload.living_context or staged_living_context
        if eff_living_ctx:
            s_json["living_context"] = eff_living_ctx
        eff_transit_mode = payload.transit_ic_mode or staged_transit_mode
        if eff_transit_mode:
            s_json["transit_ic_mode"] = eff_transit_mode

        # Backwards-compatible budget_mode resolution:
        # - Explicit budget_mode="liquid_balance" -> liquid_balance
        # - Newly onboarded user with monthly_income > 0 -> paycheck_cycle (default)
        # - Legacy onboarding without monthly_income -> liquid_balance
        eff_income = payload.monthly_income or Decimal("0")
        if payload.budget_mode == "liquid_balance":
            s_json["budget_mode"] = "liquid_balance"
        elif eff_income > Decimal("0"):
            s_json["budget_mode"] = "paycheck_cycle"
        elif payload.budget_mode is not None:
            s_json["budget_mode"] = payload.budget_mode
        elif "budget_mode" not in s_json:
            s_json["budget_mode"] = "liquid_balance"

        if payload.monthly_savings_target is not None:
            s_json["monthly_savings_target"] = str(quantize_money(payload.monthly_savings_target))
        elif "monthly_savings_target" not in s_json:
            s_json["monthly_savings_target"] = "0"

        eff_observed_savings = (
            quantize_money(payload.observed_monthly_savings_base)
            if payload.observed_monthly_savings_base is not None
            else staged_observed_savings
        )

        if staged_autoforward_banks:
            s_json["email_autoforward_banks"] = staged_autoforward_banks

        s_json["onboarding_completed"] = payload.onboarding_completed

        # Upgrade guest email in-place if requested
        if normalized_claim_email and normalized_claim_email != user.email.lower():
            user.email = normalized_claim_email
            if user.display_name.strip().lower() in ("guest", "anflow guest", ""):
                user.display_name = normalized_claim_email.split("@", 1)[0][:120]
            s_json["is_guest"] = False
            minted_token, minted_expires_in = create_access_token(
                user_id=user.id, email=user.email, mode="user", settings=settings
            )

        # 2b. Process Nhịp 2 `clarification_answers`:
        #     - Create Day-1 deterministic `$0` UserRule rows
        #     - Apply overrides directly to staged_items BEFORE ledger ingestion
        #     - Collect account usage_mode overrides & auto-obligations
        answer_account_modes: dict[str, AccountUsageMode] = {}
        auto_family_obligations: list[tuple[str, str, Decimal, str, int]] = []
        suppressed_obligation_patterns: set[str] = set()

        if payload.clarification_answers:
            cat_by_slug = {
                c.slug: c for c in (await session.execute(select(Category))).scalars().all()
            }
            existing_rules = list(
                (
                    await session.execute(
                        select(UserRule).where(UserRule.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            )

            def _upsert_day1_rule(
                *,
                condition: dict[str, Any],
                target_slug: str,
                target_tx_type: TxType,
            ) -> None:
                nonlocal created_rules_count
                cat_obj = cat_by_slug.get(target_slug)
                cat_id = cat_obj.id if cat_obj is not None else None
                for ex_rule in existing_rules:
                    if (ex_rule.match_condition_json or {}) == condition:
                        ex_rule.target_category_id = cat_id
                        ex_rule.target_tx_type = target_tx_type
                        ex_rule.priority = 20
                        return
                new_rule = UserRule(
                    user_id=user_id,
                    match_condition_json=condition,
                    target_category_id=cat_id,
                    target_tx_type=target_tx_type,
                    priority=20,
                )
                session.add(new_rule)
                existing_rules.append(new_rule)
                created_rules_count += 1

            def _mutate_staged_by_condition(
                *,
                condition: dict[str, Any],
                target_tx_type: TxType,
                target_category_slug: str,
                tag: str,
            ) -> None:
                for st_item in staged_items:
                    if _rule_matches(
                        condition,
                        merchant_raw=st_item.merchant,
                        merchant_normalized=st_item.merchant_normalized,
                        amount=st_item.amount,
                        currency=st_item.currency,
                        tx_type=st_item.tx_type,
                        source_channel="csv_pdf",
                    ):
                        st_item.tx_type = target_tx_type
                        st_item.category_hint = target_category_slug
                        st_item.category_hint_source = "deterministic_rule"
                        st_item.metadata["clarification_override"] = tag
                        st_item.metadata["clarification_locked"] = True

            for ans in payload.clarification_answers:
                q_meta = staged_clarifications.get(ans.question_id, {})
                eff_kind = ans.kind or q_meta.get("kind")
                eff_pattern = (
                    ans.merchant_pattern
                    or (str(q_meta["merchant_pattern"]) if q_meta.get("merchant_pattern") else None)
                )
                eff_display = (
                    str(q_meta["merchant_display"])
                    if q_meta.get("merchant_display")
                    else (eff_pattern or "")
                )
                eff_inst = (
                    ans.account_institution
                    or (
                        str(q_meta["account_institution"])
                        if q_meta.get("account_institution")
                        else None
                    )
                )
                eff_amt: Decimal | None = ans.amount
                if eff_amt is None and q_meta.get("amount") is not None:
                    try:
                        eff_amt = quantize_money(Decimal(str(q_meta["amount"])))
                    except (InvalidOperation, ValueError):
                        eff_amt = None
                eff_ccy = (
                    ans.currency
                    or (str(q_meta["currency"]) if q_meta.get("currency") else None)
                    or eff_currency
                ).upper()
                opt = ans.selected_option.strip().lower()

                if eff_kind == "remittance_purpose" and eff_pattern:
                    cond = _build_rule_condition_for_clarification(eff_pattern)
                    if opt == "family_fixed":
                        _upsert_day1_rule(
                            condition=cond,
                            target_slug="family_support",
                            target_tx_type="expense",
                        )
                        _mutate_staged_by_condition(
                            condition=cond,
                            target_tx_type="expense",
                            target_category_slug="family_support",
                            tag="family_fixed",
                        )
                        if eff_amt is not None and eff_amt > Decimal("0"):
                            auto_family_obligations.append(
                                (
                                    eff_display or eff_pattern,
                                    eff_pattern.strip().upper()[:255],
                                    eff_amt,
                                    eff_ccy,
                                    ans.due_day or 26,
                                )
                            )
                    elif opt == "self_transfer":
                        _upsert_day1_rule(
                            condition=cond,
                            target_slug="internal_transfer",
                            target_tx_type="transfer",
                        )
                        _mutate_staged_by_condition(
                            condition=cond,
                            target_tx_type="transfer",
                            target_category_slug="internal_transfer",
                            tag="self_transfer",
                        )
                        suppressed_obligation_patterns.add(eff_pattern.strip().upper())
                    elif opt == "one_off_expense":
                        _mutate_staged_by_condition(
                            condition=cond,
                            target_tx_type="expense",
                            target_category_slug="other_expense",
                            tag="one_off_expense",
                        )
                        suppressed_obligation_patterns.add(eff_pattern.strip().upper())

                elif eff_kind == "investment_recurring" and eff_pattern:
                    cond = _build_rule_condition_for_clarification(eff_pattern)
                    if opt == "recurring_savings":
                        _upsert_day1_rule(
                            condition=cond,
                            target_slug="investment_savings",
                            target_tx_type="transfer",
                        )
                        _mutate_staged_by_condition(
                            condition=cond,
                            target_tx_type="transfer",
                            target_category_slug="investment_savings",
                            tag="recurring_savings",
                        )
                        if (
                            payload.observed_monthly_savings_base is None
                            and eff_amt is not None
                            and eff_amt > Decimal("0")
                        ):
                            r = fallback_cross_rate(eff_ccy, eff_currency)
                            if r is not None:
                                eff_observed_savings = quantize_money(eff_amt * r)
                    elif opt == "one_off_transfer":
                        _mutate_staged_by_condition(
                            condition=cond,
                            target_tx_type="transfer",
                            target_category_slug="internal_transfer",
                            tag="one_off_transfer",
                        )
                        if payload.observed_monthly_savings_base is None:
                            eff_observed_savings = Decimal("0.0000")

                elif eff_kind == "account_usage_mode" and eff_inst:
                    chosen_mode: AccountUsageMode = (
                        "occasional_trip" if opt == "occasional_trip" else "daily"
                    )
                    answer_account_modes[eff_inst.strip().lower()] = chosen_mode

        if eff_observed_savings is not None:
            s_json["observed_monthly_savings_base"] = str(quantize_money(eff_observed_savings))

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
            inst_clean = (item.institution or clean_name).strip()
            resolved_mode: AccountUsageMode = item.usage_mode
            if inst_clean.lower() in answer_account_modes:
                resolved_mode = answer_account_modes[inst_clean.lower()]
            elif clean_name.lower() in answer_account_modes:
                resolved_mode = answer_account_modes[clean_name.lower()]

            key = (clean_name.lower(), acct_ccy)
            existing_acct = acct_index.get(key)
            if existing_acct is not None:
                existing_acct.current_balance = bal
                existing_acct.account_type = item.account_type
                existing_acct.usage_mode = resolved_mode
                if item.institution is not None:
                    existing_acct.institution = item.institution
            else:
                new_acct = Account(
                    user_id=user_id,
                    name=clean_name,
                    institution=inst_clean,
                    currency=acct_ccy,
                    account_type=item.account_type,
                    usage_mode=resolved_mode,
                    current_balance=bal,
                )
                session.add(new_acct)
                acct_index[key] = new_acct

        # Apply account_usage_mode answers to any pre-existing accounts too
        if answer_account_modes:
            for acct_obj in acct_index.values():
                a_inst_l = (acct_obj.institution or "").strip().lower()
                a_name_l = acct_obj.name.strip().lower()
                if a_inst_l in answer_account_modes:
                    acct_obj.usage_mode = answer_account_modes[a_inst_l]
                elif a_name_l in answer_account_modes:
                    acct_obj.usage_mode = answer_account_modes[a_name_l]

        await session.flush()
        account_modes_map = dict(s_json.get("account_modes") or {})
        for acct_obj in acct_index.values():
            account_modes_map[str(acct_obj.id)] = acct_obj.usage_mode
        if account_modes_map:
            s_json["account_modes"] = account_modes_map
        user.settings_json = s_json

        # Persist individual detected/edited obligations OR legacy monthly_fixed_bills
        cycle_start_day = int(s_json.get("cycle_start_day", 1) or 1)
        effective_date = datetime.now(tz).date()
        cycle_start, cycle_end = compute_cycle_bounds(effective_date, cycle_start_day)

        existing_obligations = list(
            (await session.execute(select(RecurringObligation))).scalars().all()
        )
        existing_by_pattern = {
            (ob.merchant_pattern.strip().upper(), ob.currency.upper()): ob
            for ob in existing_obligations
        }
        existing_legacy_ob = next(
            (ob for ob in existing_obligations if ob.merchant_pattern == ONBOARDING_BILLS_PATTERN),
            None,
        )

        # Merge any Nhịp 2 `family_fixed` confirmed obligation not already present
        merged_obligations = list(payload.obligations)
        for fam_name, fam_pat, fam_amt, fam_ccy, fam_due in auto_family_obligations:
            already_in = any(
                (ob.merchant_pattern or ob.name).strip().upper() == fam_pat
                and (ob.currency or eff_currency).upper() == fam_ccy
                for ob in merged_obligations
            )
            if not already_in:
                merged_obligations.append(
                    OnboardingObligationInput(
                        name=fam_name,
                        amount=fam_amt,
                        currency=fam_ccy,
                        due_day=fam_due,
                        enabled=True,
                        merchant_pattern=fam_pat,
                    )
                )

        if merged_obligations:
            # Remove legacy aggregate placeholder if user now saves individual fixed bills
            if existing_legacy_ob is not None:
                await session.delete(existing_legacy_ob)
                existing_legacy_ob = None

            first_confirmed: RecurringObligation | None = None
            for ob_in in merged_obligations:
                clean_ob_name = ob_in.name.strip()
                if not clean_ob_name:
                    continue
                ob_ccy = (ob_in.currency or eff_currency).upper()
                pattern = (ob_in.merchant_pattern or clean_ob_name).strip().upper()[:255]
                due_dt = _resolve_due_date_in_cycle(cycle_start, cycle_end, ob_in.due_day)
                ob_key = (pattern, ob_ccy)
                matched_ob = existing_by_pattern.get(ob_key)
                if not ob_in.enabled or pattern in suppressed_obligation_patterns:
                    if matched_ob is not None:
                        matched_ob.is_confirmed = False
                    continue

                ob_amt = quantize_money(ob_in.amount)
                if matched_ob is not None:
                    matched_ob.name = clean_ob_name
                    matched_ob.amount = ob_amt
                    matched_ob.next_due_date = due_dt
                    matched_ob.is_confirmed = True
                    target_ob = matched_ob
                else:
                    target_ob = RecurringObligation(
                        user_id=user_id,
                        name=clean_ob_name,
                        merchant_pattern=pattern,
                        amount=ob_amt,
                        currency=ob_ccy,
                        cadence="monthly",
                        next_due_date=due_dt,
                        is_confirmed=True,
                        detected_by="user",
                    )
                    session.add(target_ob)
                    existing_by_pattern[ob_key] = target_ob
                if first_confirmed is None:
                    first_confirmed = target_ob
            await session.flush()
            if first_confirmed is not None:
                legacy_ob_id = first_confirmed.id
        elif payload.monthly_fixed_bills is not None:
            if payload.monthly_fixed_bills > Decimal("0"):
                bills_amt = quantize_money(payload.monthly_fixed_bills)
                if existing_legacy_ob is not None:
                    existing_legacy_ob.amount = bills_amt
                    existing_legacy_ob.currency = eff_currency
                    existing_legacy_ob.next_due_date = cycle_end
                    existing_legacy_ob.is_confirmed = True
                    ob_row = existing_legacy_ob
                else:
                    ob_row = RecurringObligation(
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
                    session.add(ob_row)
                await session.flush()
                legacy_ob_id = ob_row.id
            elif existing_legacy_ob is not None:
                await session.delete(existing_legacy_ob)
        elif existing_legacy_ob is not None:
            legacy_ob_id = existing_legacy_ob.id

        await session.flush()

    # 3. Server-Side Staged Transaction Import + Immediate Purge of Staged Blob
    imported_count = 0
    skipped_dups = 0
    if payload.analysis_id is not None:
        if payload.import_transactions and staged_items:
            ingest_res = await ingestion_service.ingest_staged_onboarding_items(
                user_id=user_id,
                items=staged_items,
            )
            imported_count = ingest_res.transactions_created
            skipped_dups = ingest_res.transactions_skipped_duplicate

        # Purge staged transaction blob immediately whether imported or opted out
        async with db.tenant_session(user_id) as purge_session:
            staged_job = (
                await purge_session.execute(
                    select(IngestJob).where(
                        IngestJob.id == payload.analysis_id,
                        IngestJob.job_type == "onboarding_analysis",
                    )
                )
            ).scalar_one_or_none()
            if staged_job is not None:
                staged_job.payload_json = {
                    "purged": True,
                    "imported": bool(payload.import_transactions),
                    "imported_count": imported_count,
                    "skipped_duplicates": skipped_dups,
                }
                staged_job.completed_at = datetime.now(UTC)

    # 4. Compute fresh Safe-to-Spend & serialize full response
    async with db.readonly_tenant_session(user_id) as ro_session:
        user = (await ro_session.execute(select(User).where(User.id == user_id))).scalar_one()
        all_accounts = list(
            (await ro_session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        all_obligations = list(
            (
                await ro_session.execute(
                    select(RecurringObligation)
                    .where(RecurringObligation.is_confirmed.is_(True))
                    .order_by(RecurringObligation.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        calc = SafeToSpendCalculator(fx_service=FxService(settings=settings))
        sts = await calc.calculate(ro_session, user_id=user_id)

        primary_ob = next((o for o in all_obligations if o.id == legacy_ob_id), None)
        if primary_ob is None and all_obligations:
            primary_ob = all_obligations[0]

        def _ob_resp(o: RecurringObligation) -> ObligationResponse:
            return ObligationResponse(
                id=o.id,
                name=o.name,
                merchant_pattern=o.merchant_pattern,
                amount=o.amount,
                currency=o.currency,
                cadence=o.cadence,
                next_due_date=o.next_due_date,
                is_confirmed=o.is_confirmed,
                detected_by=o.detected_by,
                created_at=o.created_at,
            )

        return OnboardingResponse(
            user=_to_profile(user, settings),
            accounts=[
                AccountResponse(
                    id=a.id,
                    name=a.name,
                    institution=a.institution,
                    currency=a.currency,
                    account_type=a.account_type,
                    usage_mode=_normalize_usage_mode(getattr(a, "usage_mode", "daily")),
                    last4_masked=a.last4_masked,
                    current_balance=a.current_balance,
                    last_reconciled_at=a.last_reconciled_at,
                    created_at=a.created_at,
                )
                for a in all_accounts
            ],
            recurring_obligation=_ob_resp(primary_ob) if primary_ob is not None else None,
            obligations=[_ob_resp(o) for o in all_obligations],
            safe_to_spend=sts,
            imported_transactions_count=imported_count,
            skipped_duplicates_count=skipped_dups,
            created_rules_count=created_rules_count,
            access_token=minted_token,
            expires_in=minted_expires_in,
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
