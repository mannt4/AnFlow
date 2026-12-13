"""Pillar 3 HITL Inbox & Explicit User Rules API (`/api/v1/hitl`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Category, Transaction, UserRule
from app.ingestion.schemas import TxType
from app.intelligence.memory import ActiveLearningCategorizer, HITLFeedbackResult
from app.llm.gateway import LLMGateway, get_llm_gateway

router = APIRouter(prefix="/api/v1/hitl", tags=["hitl"])


class PendingHITLItem(BaseModel):
    id: uuid.UUID
    tx_type: str
    amount_original: Decimal
    currency_original: str
    amount_base: Decimal
    occurred_at: datetime
    merchant_raw_sanitized: str
    merchant_normalized: str | None = None
    category_id: uuid.UUID | None = None
    category_slug: str | None = None
    category_name_en: str | None = None
    source_channel: str
    confidence_score: float
    status: str
    suggested_transfer_match_tx_id: str | None = None
    suggested_duplicate_tx_id: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class HITLConfirmRequest(BaseModel):
    category_id: uuid.UUID | None = None
    category_slug: str | None = None
    tx_type: TxType | None = None
    merchant_normalized: str | None = Field(default=None, max_length=255)
    link_transfer_tx_id: uuid.UUID | None = None
    create_rule: bool = False


class UserRuleCreateRequest(BaseModel):
    match_condition_json: dict[str, Any] = Field(min_length=1)
    target_category_id: uuid.UUID | None = None
    target_category_slug: str | None = None
    target_tx_type: TxType | None = None
    priority: int = Field(default=50, ge=1, le=1000)


class UserRuleResponse(BaseModel):
    id: uuid.UUID
    match_condition_json: dict[str, Any]
    target_category_id: uuid.UUID | None = None
    target_category_slug: str | None = None
    target_tx_type: str | None = None
    priority: int
    created_at: datetime


def get_categorizer(
    settings: Settings = Depends(get_settings),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> ActiveLearningCategorizer:
    return ActiveLearningCategorizer(gateway=gateway, settings=settings)


@router.get("/pending", response_model=list[PendingHITLItem])
async def list_pending_hitl_items(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[PendingHITLItem]:
    """List pending `status = 'needs_review'` transactions for 1-tap HITL confirmation."""
    async with db.readonly_tenant_session(user_id) as session:
        cats = {c.id: c for c in (await session.execute(select(Category))).scalars().all()}
        rows = (
            (
                await session.execute(
                    select(Transaction)
                    .where(Transaction.status == "needs_review")
                    .order_by(Transaction.occurred_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        items: list[PendingHITLItem] = []
        for tx in rows:
            cat = cats.get(tx.category_id) if tx.category_id else None
            meta = dict(tx.metadata_json or {})
            items.append(
                PendingHITLItem(
                    id=tx.id,
                    tx_type=tx.tx_type,
                    amount_original=tx.amount_original,
                    currency_original=tx.currency_original,
                    amount_base=tx.amount_base,
                    occurred_at=tx.occurred_at,
                    merchant_raw_sanitized=tx.merchant_raw_sanitized,
                    merchant_normalized=tx.merchant_normalized,
                    category_id=tx.category_id,
                    category_slug=cat.slug if cat else None,
                    category_name_en=cat.name_en if cat else None,
                    source_channel=tx.source_channel,
                    confidence_score=tx.confidence_score,
                    status=tx.status,
                    suggested_transfer_match_tx_id=meta.get("suggested_transfer_match_tx_id"),
                    suggested_duplicate_tx_id=meta.get("suggested_duplicate_tx_id"),
                    metadata_json=meta,
                )
            )
        return items


@router.post("/{tx_id}/confirm", response_model=HITLFeedbackResult)
async def confirm_hitl_transaction(
    tx_id: uuid.UUID,
    payload: HITLConfirmRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    categorizer: ActiveLearningCategorizer = Depends(get_categorizer),  # noqa: B008
) -> HITLFeedbackResult:
    """1-tap confirm/edit category or transfer link -> updates pgvector memory & suggests rules."""
    async with db.tenant_session(user_id) as session:
        try:
            return await categorizer.apply_hitl_feedback(
                session,
                user_id=user_id,
                transaction_id=tx_id,
                category_id=payload.category_id,
                category_slug=payload.category_slug,
                tx_type=payload.tx_type,
                merchant_normalized=payload.merchant_normalized,
                link_transfer_tx_id=payload.link_transfer_tx_id,
                create_rule=payload.create_rule,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc


@router.get("/rules", response_model=list[UserRuleResponse])
async def list_user_rules(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[UserRuleResponse]:
    async with db.readonly_tenant_session(user_id) as session:
        cats = {c.id: c.slug for c in (await session.execute(select(Category))).scalars().all()}
        rules = (
            (
                await session.execute(
                    select(UserRule).order_by(UserRule.priority.asc(), UserRule.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        return [
            UserRuleResponse(
                id=r.id,
                match_condition_json=dict(r.match_condition_json or {}),
                target_category_id=r.target_category_id,
                target_category_slug=cats.get(r.target_category_id)
                if r.target_category_id
                else None,
                target_tx_type=r.target_tx_type,
                priority=r.priority,
                created_at=r.created_at,
            )
            for r in rules
        ]


@router.post("/rules", response_model=UserRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_user_rule(
    payload: UserRuleCreateRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> UserRuleResponse:
    async with db.tenant_session(user_id) as session:
        target_cat: Category | None = None
        if payload.target_category_id is not None:
            target_cat = (
                await session.execute(
                    select(Category).where(Category.id == payload.target_category_id)
                )
            ).scalar_one_or_none()
        elif payload.target_category_slug is not None:
            target_cat = (
                await session.execute(
                    select(Category).where(Category.slug == payload.target_category_slug)
                )
            ).scalar_one_or_none()

        if (payload.target_category_id or payload.target_category_slug) and target_cat is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target category not found",
            )

        rule = UserRule(
            user_id=user_id,
            match_condition_json=dict(payload.match_condition_json),
            target_category_id=target_cat.id if target_cat else None,
            target_tx_type=payload.target_tx_type,
            priority=payload.priority,
        )
        session.add(rule)
        await session.flush()
        return UserRuleResponse(
            id=rule.id,
            match_condition_json=dict(rule.match_condition_json),
            target_category_id=rule.target_category_id,
            target_category_slug=target_cat.slug if target_cat else None,
            target_tx_type=rule.target_tx_type,
            priority=rule.priority,
            created_at=rule.created_at,
        )


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_rule(
    rule_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> None:
    async with db.tenant_session(user_id) as session:
        rule = (
            await session.execute(select(UserRule).where(UserRule.id == rule_id))
        ).scalar_one_or_none()
        if rule is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
        await session.delete(rule)
