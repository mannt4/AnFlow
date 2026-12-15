"""Ledger, Accounts, Safe-to-Spend, Reconciliation, Obligations & Proactive Alerts REST API."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.tools import DeterministicFinancialTools, RecurringSubscriptionsResult
from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import (
    Account,
    Category,
    ProactiveAlert,
    RecurringObligation,
    Transaction,
    User,
)
from app.ingestion.schemas import SourceChannel, TxType
from app.intelligence.memory import ActiveLearningCategorizer
from app.intelligence.resolution import EntityResolutionEngine, ResolutionCandidate
from app.ledger.fx_service import FxQuote, FxService, quantize_money
from app.ledger.reconciliation import GuiltFreeReconciler, ReconciliationResult
from app.ledger.safe_to_spend import (
    SafeToSpendCalculator,
    SafeToSpendResult,
    compute_cycle_bounds,
)
from app.ledger.service import (
    NON_EXPENSE_CATEGORY_SLUGS,
    LedgerService,
    SpendingBreakdownResult,
    local_day_bounds_utc,
    user_today,
)
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.workers.proactive import (
    ProactiveAlertSummary,
    ProactiveCycleSummary,
    ProactiveWorkerService,
)

router = APIRouter(prefix="/api/v1", tags=["ledger"])


# ---------------------------------------------------------------------------
# Request / Response Schemas
# ---------------------------------------------------------------------------


AccountUsageMode = Literal["daily", "occasional_trip", "savings_investment"]


class AccountCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    institution: str | None = Field(default=None, max_length=120)
    currency: str = Field(min_length=3, max_length=3)
    account_type: Literal["bank", "credit_card", "e_wallet", "cash"]
    usage_mode: AccountUsageMode = "daily"
    last4_masked: str | None = Field(default=None, max_length=16)
    current_balance: Decimal = Field(default=Decimal("0"))


class AccountUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    institution: str | None = Field(default=None, max_length=120)
    usage_mode: AccountUsageMode | None = None
    last4_masked: str | None = Field(default=None, max_length=16)
    current_balance: Decimal | None = None


class AccountResponse(BaseModel):
    id: uuid.UUID
    name: str
    institution: str | None = None
    currency: str
    account_type: str
    usage_mode: AccountUsageMode = "daily"
    last4_masked: str | None = None
    current_balance: Decimal
    last_reconciled_at: datetime | None = None
    created_at: datetime


class ReconcileRequest(BaseModel):
    actual_balance: Decimal
    note: str | None = Field(default=None, max_length=300)


class TransactionCreateRequest(BaseModel):
    account_id: uuid.UUID | None = None
    tx_type: TxType = "expense"
    amount_original: Decimal = Field(gt=Decimal("0"))
    currency_original: str = Field(min_length=3, max_length=3)
    occurred_at: datetime | None = None
    merchant: str = Field(min_length=1, max_length=255)
    category_slug: str | None = None
    source_channel: SourceChannel = "quick_text"
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class TransactionUpdateRequest(BaseModel):
    account_id: uuid.UUID | None = None
    tx_type: TxType | None = None
    category_id: uuid.UUID | None = None
    merchant_normalized: str | None = Field(default=None, max_length=255)
    status: Literal["auto_confirmed", "needs_review", "merged_duplicate"] | None = None


class TransactionResponse(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID | None = None
    tx_type: str
    amount_original: Decimal
    currency_original: str
    fx_rate_to_base: Decimal
    amount_base: Decimal
    occurred_at: datetime
    merchant_raw_sanitized: str
    merchant_normalized: str | None = None
    category_id: uuid.UUID | None = None
    category_slug: str | None = None
    transfer_group_id: uuid.UUID | None = None
    primary_tx_id: uuid.UUID | None = None
    source_channel: str
    confidence_score: float
    status: str
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class CategoryCreateRequest(BaseModel):
    slug: str = Field(min_length=2, max_length=64)
    name_en: str = Field(min_length=1, max_length=100)
    name_vi: str = Field(min_length=1, max_length=100)
    name_ja: str = Field(min_length=1, max_length=100)
    icon: str = Field(default="tag", max_length=32)
    kind: Literal["expense", "income", "transfer", "adjustment"] = "expense"


class CategoryResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None = None
    slug: str
    name_en: str
    name_vi: str
    name_ja: str
    icon: str
    kind: str


class ObligationCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    merchant_pattern: str = Field(min_length=1, max_length=255)
    amount: Decimal = Field(gt=Decimal("0"))
    currency: str = Field(min_length=3, max_length=3)
    cadence: Literal["monthly", "yearly", "weekly"] = "monthly"
    next_due_date: date
    is_confirmed: bool = True


class ObligationUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    cadence: Literal["monthly", "yearly", "weekly"] | None = None
    next_due_date: date | None = None
    is_confirmed: bool | None = None


class ObligationResponse(BaseModel):
    id: uuid.UUID
    name: str
    merchant_pattern: str
    amount: Decimal
    currency: str
    cadence: str
    next_due_date: date
    is_confirmed: bool
    detected_by: str
    created_at: datetime


def _normalize_usage_mode(raw: str | None) -> AccountUsageMode:
    if raw in ("daily", "occasional_trip", "savings_investment"):
        return raw  # type: ignore[return-value]
    return "daily"


def _account_to_resp(a: Account) -> AccountResponse:
    return AccountResponse(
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


def _tx_to_resp(tx: Transaction, cat_slug: str | None) -> TransactionResponse:
    return TransactionResponse(
        id=tx.id,
        account_id=tx.account_id,
        tx_type=tx.tx_type,
        amount_original=tx.amount_original,
        currency_original=tx.currency_original,
        fx_rate_to_base=tx.fx_rate_to_base,
        amount_base=tx.amount_base,
        occurred_at=tx.occurred_at,
        merchant_raw_sanitized=tx.merchant_raw_sanitized,
        merchant_normalized=tx.merchant_normalized,
        category_id=tx.category_id,
        category_slug=cat_slug,
        transfer_group_id=tx.transfer_group_id,
        primary_tx_id=tx.primary_tx_id,
        source_channel=tx.source_channel,
        confidence_score=tx.confidence_score,
        status=tx.status,
        metadata_json=dict(tx.metadata_json or {}),
        created_at=tx.created_at,
    )


def _ob_to_resp(ob: RecurringObligation) -> ObligationResponse:
    return ObligationResponse(
        id=ob.id,
        name=ob.name,
        merchant_pattern=ob.merchant_pattern,
        amount=ob.amount,
        currency=ob.currency,
        cadence=ob.cadence,
        next_due_date=ob.next_due_date,
        is_confirmed=ob.is_confirmed,
        detected_by=ob.detected_by,
        created_at=ob.created_at,
    )


# ---------------------------------------------------------------------------
# Accounts & Guilt-Free Reconciliation
# ---------------------------------------------------------------------------


@router.get("/accounts", response_model=list[AccountResponse])
async def list_accounts(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[AccountResponse]:
    async with db.readonly_tenant_session(user_id) as session:
        rows = (
            (await session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        return [_account_to_resp(a) for a in rows]


@router.post("/accounts", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: AccountCreateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AccountResponse:
    async with db.tenant_session(user_id) as session:
        acct = Account(
            user_id=user_id,
            name=payload.name,
            institution=payload.institution,
            currency=payload.currency.upper(),
            account_type=payload.account_type,
            usage_mode=payload.usage_mode,
            last4_masked=payload.last4_masked,
            current_balance=quantize_money(payload.current_balance),
        )
        session.add(acct)
        await session.flush()
        return _account_to_resp(acct)


@router.get("/accounts/{account_id}", response_model=AccountResponse)
async def get_account(
    account_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AccountResponse:
    async with db.readonly_tenant_session(user_id) as session:
        acct = (
            await session.execute(select(Account).where(Account.id == account_id))
        ).scalar_one_or_none()
        if acct is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
        return _account_to_resp(acct)


@router.patch("/accounts/{account_id}", response_model=AccountResponse)
async def update_account(
    account_id: uuid.UUID,
    payload: AccountUpdateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AccountResponse:
    async with db.tenant_session(user_id) as session:
        acct = (
            await session.execute(select(Account).where(Account.id == account_id))
        ).scalar_one_or_none()
        if acct is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
        if payload.name is not None:
            acct.name = payload.name
        if payload.institution is not None:
            acct.institution = payload.institution
        if payload.usage_mode is not None:
            acct.usage_mode = payload.usage_mode
        if payload.last4_masked is not None:
            acct.last4_masked = payload.last4_masked
        if payload.current_balance is not None:
            acct.current_balance = quantize_money(payload.current_balance)
        await session.flush()
        return _account_to_resp(acct)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    account_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> None:
    async with db.tenant_session(user_id) as session:
        acct = (
            await session.execute(select(Account).where(Account.id == account_id))
        ).scalar_one_or_none()
        if acct is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
        await session.delete(acct)


@router.post("/accounts/{account_id}/reconcile", response_model=ReconciliationResult)
async def reconcile_account(
    account_id: uuid.UUID,
    payload: ReconcileRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ReconciliationResult:
    """Guilt-Free Reconciliation: computes drift and logs `tx_type='adjustment'` cleanly."""
    reconciler = GuiltFreeReconciler(fx_service=FxService(settings=settings))
    async with db.tenant_session(user_id) as session:
        try:
            return await reconciler.reconcile(
                session,
                user_id=user_id,
                account_id=account_id,
                actual_balance=payload.actual_balance,
                note=payload.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Ledger: Transactions, Categories, Safe-to-Spend, Breakdown, FX
# ---------------------------------------------------------------------------


@router.get("/ledger/transactions", response_model=list[TransactionResponse])
async def list_transactions(
    start_date: date | None = None,
    end_date: date | None = None,
    account_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    category_slug: str | None = None,
    tx_type: TxType | None = None,
    tx_status: Literal["auto_confirmed", "needs_review", "merged_duplicate"] | None = Query(
        default=None, alias="status"
    ),
    include_merged: bool = False,
    exclude_non_expense: bool = False,
    include_trip_accounts: bool = True,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[TransactionResponse]:
    async with db.readonly_tenant_session(user_id) as session:
        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        tz_name = user_row.timezone if user_row is not None else "Asia/Tokyo"

        all_cats = list((await session.execute(select(Category))).scalars().all())
        cats = {c.id: c.slug for c in all_cats}
        cat_slug_to_id = {c.slug: c.id for c in all_cats}

        stmt = select(Transaction)
        if start_date is not None:
            start_dt, _ = local_day_bounds_utc(start_date, start_date, tz_name)
            stmt = stmt.where(Transaction.occurred_at >= start_dt)
        if end_date is not None:
            _, end_dt = local_day_bounds_utc(end_date, end_date, tz_name)
            stmt = stmt.where(Transaction.occurred_at <= end_dt)
        if account_id is not None:
            stmt = stmt.where(Transaction.account_id == account_id)
        if category_id is not None:
            stmt = stmt.where(Transaction.category_id == category_id)
        if category_slug is not None:
            norm_slug = category_slug.strip().lower()
            if norm_slug == "other_expense":
                other_id = cat_slug_to_id.get("other_expense")
                if other_id is not None:
                    stmt = stmt.where(
                        (Transaction.category_id == other_id) | (Transaction.category_id.is_(None))
                    )
                else:
                    stmt = stmt.where(Transaction.category_id.is_(None))
            elif norm_slug in cat_slug_to_id:
                stmt = stmt.where(Transaction.category_id == cat_slug_to_id[norm_slug])
            else:
                return []
        if tx_type is not None:
            stmt = stmt.where(Transaction.tx_type == tx_type)
        if exclude_non_expense:
            stmt = stmt.where(Transaction.tx_type == "expense")
            non_exp_ids = [
                cid for slug, cid in cat_slug_to_id.items() if slug in NON_EXPENSE_CATEGORY_SLUGS
            ]
            if non_exp_ids:
                stmt = stmt.where(
                    Transaction.category_id.is_(None) | Transaction.category_id.notin_(non_exp_ids)
                )
        if not include_trip_accounts:
            trip_ids = [
                a.id
                for a in (await session.execute(select(Account))).scalars().all()
                if getattr(a, "usage_mode", "daily") == "occasional_trip"
            ]
            if trip_ids:
                stmt = stmt.where(
                    Transaction.account_id.is_(None) | Transaction.account_id.notin_(trip_ids)
                )
        if tx_status is not None:
            stmt = stmt.where(Transaction.status == tx_status)
        elif not include_merged:
            stmt = stmt.where(Transaction.status != "merged_duplicate")

        rows = (
            (
                await session.execute(
                    stmt.order_by(Transaction.occurred_at.desc()).offset(offset).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [_tx_to_resp(t, cats.get(t.category_id) if t.category_id else None) for t in rows]


@router.get("/ledger/transactions/{tx_id}", response_model=TransactionResponse)
async def get_transaction(
    tx_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> TransactionResponse:
    async with db.readonly_tenant_session(user_id) as session:
        tx = (
            await session.execute(select(Transaction).where(Transaction.id == tx_id))
        ).scalar_one_or_none()
        if tx is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found"
            )
        cat_slug: str | None = None
        if tx.category_id:
            cat = (
                await session.execute(select(Category).where(Category.id == tx.category_id))
            ).scalar_one_or_none()
            cat_slug = cat.slug if cat else None
        return _tx_to_resp(tx, cat_slug)


@router.post(
    "/ledger/transactions",
    response_model=TransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_transaction(
    payload: TransactionCreateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> TransactionResponse:
    """Create a structured transaction wired through FX, Entity Resolution, and Active Memory."""
    fx = FxService(settings=settings)
    resolver = EntityResolutionEngine(fx_service=fx, gateway=gateway, settings=settings)
    categorizer = ActiveLearningCategorizer(gateway=gateway, settings=settings)

    occurred = (
        payload.occurred_at.astimezone(UTC)
        if payload.occurred_at is not None
        else datetime.now(UTC)
    )
    amt_orig = quantize_money(payload.amount_original)
    ccy = payload.currency_original.upper()

    async with db.tenant_session(user_id) as session:
        user_row = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        amount_base, fx_quote = await fx.convert_amount(
            session,
            amount=amt_orig,
            from_currency=ccy,
            to_currency=user_row.base_currency,
            as_of_date=occurred.date(),
        )
        res = await resolver.resolve(
            session,
            candidate=ResolutionCandidate(
                user_id=user_id,
                tx_type=payload.tx_type,
                amount_original=amt_orig,
                currency_original=ccy,
                occurred_at=occurred,
                merchant_raw_sanitized=payload.merchant,
                merchant_normalized=payload.merchant,
                source_channel=payload.source_channel,
                account_id=payload.account_id,
                metadata_json=dict(payload.metadata_json),
            ),
        )
        eff_type: TxType = res.override_tx_type or payload.tx_type
        cat_id: uuid.UUID | None = None
        cat_slug: str | None = None
        tx_status = "needs_review"
        conf = 1.0

        if res.action == "merged_duplicate":
            tx_status = "merged_duplicate"
            conf = res.confidence
        else:
            cls = await categorizer.classify(
                session,
                user_id=user_id,
                merchant_raw=payload.merchant,
                merchant_normalized=payload.merchant,
                amount=amt_orig,
                currency=ccy,
                tx_type=eff_type,
                source_channel=payload.source_channel,
                extraction_tier="llm",
                extraction_category_hint=payload.category_slug,
                extraction_confidence=0.95 if payload.category_slug else 0.70,
                override_category_slug=res.override_category_slug,
            )
            cat_id = cls.category_id
            cat_slug = cls.category_slug
            if cls.override_tx_type is not None:
                eff_type = cls.override_tx_type
            tx_status = res.override_status or cls.status
            conf = cls.confidence

        meta = dict(payload.metadata_json)
        meta["resolution_action"] = res.action
        meta["fx_source"] = fx_quote.source
        if res.extra_metadata:
            meta.update(res.extra_metadata)

        tx = Transaction(
            user_id=user_id,
            account_id=payload.account_id,
            tx_type=eff_type,
            amount_original=amt_orig,
            currency_original=ccy,
            fx_rate_to_base=fx_quote.rate,
            amount_base=amount_base,
            occurred_at=occurred,
            merchant_raw_sanitized=payload.merchant,
            merchant_normalized=payload.merchant,
            category_id=cat_id,
            transfer_group_id=res.transfer_group_id,
            primary_tx_id=res.primary_tx_id,
            source_channel=payload.source_channel,
            confidence_score=conf,
            status=tx_status,
            metadata_json=meta,
        )
        session.add(tx)
        await session.flush()
        return _tx_to_resp(tx, cat_slug)


@router.patch("/ledger/transactions/{tx_id}", response_model=TransactionResponse)
async def update_transaction(
    tx_id: uuid.UUID,
    payload: TransactionUpdateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> TransactionResponse:
    async with db.tenant_session(user_id) as session:
        tx = (
            await session.execute(select(Transaction).where(Transaction.id == tx_id))
        ).scalar_one_or_none()
        if tx is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found"
            )
        edited_fields: list[str] = []
        if payload.account_id is not None and payload.account_id != tx.account_id:
            tx.account_id = payload.account_id
            edited_fields.append("account_id")
        if payload.tx_type is not None and payload.tx_type != tx.tx_type:
            tx.tx_type = payload.tx_type
            edited_fields.append("tx_type")
        if payload.category_id is not None and payload.category_id != tx.category_id:
            tx.category_id = payload.category_id
            edited_fields.append("category_id")
        if (
            payload.merchant_normalized is not None
            and payload.merchant_normalized != tx.merchant_normalized
        ):
            tx.merchant_normalized = payload.merchant_normalized
            edited_fields.append("merchant_normalized")
        if payload.status is not None:
            tx.status = payload.status
        if edited_fields:
            meta = dict(tx.metadata_json or {})
            meta["user_edited"] = True
            meta["user_edited_fields"] = sorted(
                set([*meta.get("user_edited_fields", []), *edited_fields])
            )
            meta["user_edited_at"] = datetime.now(UTC).isoformat()
            tx.metadata_json = meta
        await session.flush()

        cat_slug: str | None = None
        if tx.category_id:
            cat = (
                await session.execute(select(Category).where(Category.id == tx.category_id))
            ).scalar_one_or_none()
            cat_slug = cat.slug if cat else None
        return _tx_to_resp(tx, cat_slug)


@router.delete("/ledger/transactions/{tx_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_transaction(
    tx_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> None:
    async with db.tenant_session(user_id) as session:
        tx = (
            await session.execute(select(Transaction).where(Transaction.id == tx_id))
        ).scalar_one_or_none()
        if tx is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found"
            )
        await session.delete(tx)


@router.get("/ledger/categories", response_model=list[CategoryResponse])
async def list_categories(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[CategoryResponse]:
    async with db.readonly_tenant_session(user_id) as session:
        rows = (
            (
                await session.execute(
                    select(Category).order_by(Category.kind.asc(), Category.slug.asc())
                )
            )
            .scalars()
            .all()
        )
        return [
            CategoryResponse(
                id=c.id,
                user_id=c.user_id,
                slug=c.slug,
                name_en=c.name_en,
                name_vi=c.name_vi,
                name_ja=c.name_ja,
                icon=c.icon,
                kind=c.kind,
            )
            for c in rows
        ]


@router.post(
    "/ledger/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_custom_category(
    payload: CategoryCreateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> CategoryResponse:
    async with db.tenant_session(user_id) as session:
        cat = Category(
            user_id=user_id,
            slug=payload.slug.strip().lower(),
            name_en=payload.name_en,
            name_vi=payload.name_vi,
            name_ja=payload.name_ja,
            icon=payload.icon,
            kind=payload.kind,
        )
        session.add(cat)
        await session.flush()
        return CategoryResponse(
            id=cat.id,
            user_id=cat.user_id,
            slug=cat.slug,
            name_en=cat.name_en,
            name_vi=cat.name_vi,
            name_ja=cat.name_ja,
            icon=cat.icon,
            kind=cat.kind,
        )


@router.get("/ledger/safe-to-spend", response_model=SafeToSpendResult)
async def get_safe_to_spend(
    as_of_date: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> SafeToSpendResult:
    calc = SafeToSpendCalculator(fx_service=FxService(settings=settings))
    async with db.readonly_tenant_session(user_id) as session:
        return await calc.calculate(session, user_id=user_id, as_of_date=as_of_date)


@router.get("/ledger/spending-breakdown", response_model=SpendingBreakdownResult)
async def get_spending_breakdown(
    period: Literal["current_cycle", "previous_cycle"] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    as_of_date: date | None = None,
    group_by: Literal["category", "merchant", "currency", "day"] = "category",
    currency_mode: Literal["base", "original"] = "base",
    include_trip_accounts: bool = False,
    exclude_non_expense: bool = True,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> SpendingBreakdownResult:
    ledger = LedgerService(fx_service=FxService(settings=settings))
    async with db.readonly_tenant_session(user_id) as session:
        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        today = as_of_date or user_today(user_row.timezone)
        s_json = dict(user_row.settings_json or {})
        cycle_start_day = int(s_json.get("cycle_start_day") or s_json.get("payday_day") or 1)

        eff_period: Literal["current_cycle", "previous_cycle", "custom"]
        if period == "current_cycle":
            eff_start, eff_end = compute_cycle_bounds(today, cycle_start_day)
            eff_period = "current_cycle"
        elif period == "previous_cycle":
            cur_start, _ = compute_cycle_bounds(today, cycle_start_day)
            eff_start, eff_end = compute_cycle_bounds(
                cur_start - timedelta(days=1), cycle_start_day
            )
            eff_period = "previous_cycle"
        elif start_date is None and end_date is None:
            eff_start, eff_end = compute_cycle_bounds(today, cycle_start_day)
            eff_period = "current_cycle"
        else:
            eff_end = end_date or today
            eff_start = start_date or date(eff_end.year, eff_end.month, 1)
            eff_period = "custom"

        return await ledger.get_spending_breakdown(
            session,
            user_id=user_id,
            start_date=eff_start,
            end_date=eff_end,
            group_by=group_by,
            currency_mode=currency_mode,
            include_trip_accounts=include_trip_accounts,
            exclude_non_expense=exclude_non_expense,
            period=eff_period,
        )


@router.get("/ledger/fx-rates", response_model=FxQuote)
async def get_fx_rate(
    from_currency: str = Query(min_length=3, max_length=3),
    to_currency: str = Query(min_length=3, max_length=3),
    as_of_date: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> FxQuote:
    fx = FxService(settings=settings)
    async with db.readonly_tenant_session(user_id) as session:
        return await fx.get_rate(
            session,
            from_currency=from_currency,
            to_currency=to_currency,
            as_of_date=as_of_date or datetime.now(UTC).date(),
        )


@router.post("/ledger/fx-rates/sync", response_model=list[FxQuote])
async def sync_fx_rates(
    base_currency: str = Query(default="USD", min_length=3, max_length=3),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[FxQuote]:
    fx = FxService(settings=settings)
    async with db.tenant_session(user_id) as session:
        return await fx.sync_daily_rates(session, base_currency=base_currency)


# ---------------------------------------------------------------------------
# Recurring Obligations
# ---------------------------------------------------------------------------


@router.get("/recurring-obligations", response_model=list[ObligationResponse])
@router.get("/ledger/obligations", response_model=list[ObligationResponse])
async def list_recurring_obligations(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[ObligationResponse]:
    async with db.readonly_tenant_session(user_id) as session:
        rows = (
            (
                await session.execute(
                    select(RecurringObligation).order_by(RecurringObligation.next_due_date.asc())
                )
            )
            .scalars()
            .all()
        )
        return [_ob_to_resp(ob) for ob in rows]


@router.post(
    "/recurring-obligations",
    response_model=ObligationResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/ledger/obligations",
    response_model=ObligationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_recurring_obligation(
    payload: ObligationCreateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ObligationResponse:
    async with db.tenant_session(user_id) as session:
        ob = RecurringObligation(
            user_id=user_id,
            name=payload.name,
            merchant_pattern=payload.merchant_pattern,
            amount=quantize_money(payload.amount),
            currency=payload.currency.upper(),
            cadence=payload.cadence,
            next_due_date=payload.next_due_date,
            is_confirmed=payload.is_confirmed,
            detected_by="user",
        )
        session.add(ob)
        await session.flush()
        return _ob_to_resp(ob)


@router.patch("/recurring-obligations/{obligation_id}", response_model=ObligationResponse)
@router.patch("/ledger/obligations/{obligation_id}", response_model=ObligationResponse)
async def update_recurring_obligation(
    obligation_id: uuid.UUID,
    payload: ObligationUpdateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ObligationResponse:
    async with db.tenant_session(user_id) as session:
        ob = (
            await session.execute(
                select(RecurringObligation).where(RecurringObligation.id == obligation_id)
            )
        ).scalar_one_or_none()
        if ob is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recurring obligation not found"
            )
        if payload.name is not None:
            ob.name = payload.name
        if payload.amount is not None:
            ob.amount = quantize_money(payload.amount)
        if payload.cadence is not None:
            ob.cadence = payload.cadence
        if payload.next_due_date is not None:
            ob.next_due_date = payload.next_due_date
        if payload.is_confirmed is not None:
            ob.is_confirmed = payload.is_confirmed
        await session.flush()
        return _ob_to_resp(ob)


@router.delete("/recurring-obligations/{obligation_id}", status_code=status.HTTP_204_NO_CONTENT)
@router.delete("/ledger/obligations/{obligation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recurring_obligation(
    obligation_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> None:
    async with db.tenant_session(user_id) as session:
        ob = (
            await session.execute(
                select(RecurringObligation).where(RecurringObligation.id == obligation_id)
            )
        ).scalar_one_or_none()
        if ob is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Recurring obligation not found"
            )
        await session.delete(ob)


@router.post("/recurring-obligations/detect", response_model=RecurringSubscriptionsResult)
async def detect_recurring_obligations(
    lookback_days: int = Query(default=120, ge=14, le=730),
    as_of_date: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> RecurringSubscriptionsResult:
    tools = DeterministicFinancialTools(db=db, fx_service=FxService(settings=settings))
    return await tools.detect_recurring_subscriptions(
        user_id=user_id,
        lookback_days=lookback_days,
        as_of_date=as_of_date,
    )


# ---------------------------------------------------------------------------
# Proactive Alerts (Ghost Subscriptions & Weekly Guilt-Free Digest)
# ---------------------------------------------------------------------------


@router.get("/alerts", response_model=list[ProactiveAlertSummary])
async def list_proactive_alerts(
    include_dismissed: bool = False,
    limit: int = Query(default=30, ge=1, le=100),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[ProactiveAlertSummary]:
    async with db.readonly_tenant_session(user_id) as session:
        stmt = select(ProactiveAlert)
        if not include_dismissed:
            stmt = stmt.where(ProactiveAlert.is_dismissed.is_(False))
        rows = (
            (await session.execute(stmt.order_by(ProactiveAlert.created_at.desc()).limit(limit)))
            .scalars()
            .all()
        )
        return [
            ProactiveAlertSummary(
                id=a.id,
                alert_type=a.alert_type,
                title=a.title,
                body=a.body,
                payload_json=dict(a.payload_json or {}),
                dedup_key=a.dedup_key,
                is_dismissed=a.is_dismissed,
                created_at=a.created_at,
            )
            for a in rows
        ]


@router.post("/alerts/{alert_id}/dismiss", response_model=ProactiveAlertSummary)
async def dismiss_proactive_alert(
    alert_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ProactiveAlertSummary:
    async with db.tenant_session(user_id) as session:
        alert = (
            await session.execute(select(ProactiveAlert).where(ProactiveAlert.id == alert_id))
        ).scalar_one_or_none()
        if alert is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")
        alert.is_dismissed = True
        await session.flush()
        return ProactiveAlertSummary(
            id=alert.id,
            alert_type=alert.alert_type,
            title=alert.title,
            body=alert.body,
            payload_json=dict(alert.payload_json or {}),
            dedup_key=alert.dedup_key,
            is_dismissed=alert.is_dismissed,
            created_at=alert.created_at,
        )


@router.post("/alerts/run-proactive", response_model=ProactiveCycleSummary)
async def trigger_proactive_cycle(
    as_of_date: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ProactiveCycleSummary:
    worker = ProactiveWorkerService(db=db, fx_service=FxService(settings=settings))
    return await worker.run_proactive_cycle_for_user(user_id=user_id, as_of_date=as_of_date)
