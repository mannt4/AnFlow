"""Guilt-Free Balance Reconciliation: adjusts account drift cleanly without corrupting budgets."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, Category, Transaction, User
from app.ledger.fx_service import FxService, quantize_money


class ReconciliationResult(BaseModel):
    """Exact Decimal result of a guilt-free account balance reconciliation."""

    account_id: uuid.UUID
    account_name: str
    currency: str
    previous_balance: Decimal
    actual_balance: Decimal
    drift_original: Decimal
    base_currency: str
    fx_rate_to_base: Decimal
    drift_base: Decimal
    adjustment_tx_id: uuid.UUID | None
    category_slug: str = "balance_adjustment"
    reconciled_at: datetime
    message: str


class GuiltFreeReconciler:
    """Computes balance drift and records a clean `tx_type='adjustment'` transaction."""

    def __init__(self, fx_service: FxService | None = None) -> None:
        self._fx = fx_service or FxService()

    async def reconcile(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        account_id: uuid.UUID,
        actual_balance: Decimal,
        note: str | None = None,
        as_of: datetime | None = None,
    ) -> ReconciliationResult:
        """Reconcile `account_id` to `actual_balance` inside an RLS-scoped tenant session."""
        account = (
            await session.execute(select(Account).where(Account.id == account_id))
        ).scalar_one_or_none()
        if account is None:
            raise ValueError(f"Account not found: {account_id}")

        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user_row is None:
            raise ValueError(f"User not found: {user_id}")

        reconciled_at = as_of.astimezone(UTC) if as_of is not None else datetime.now(UTC)
        prev_bal = quantize_money(Decimal(account.current_balance))
        new_bal = quantize_money(Decimal(actual_balance))
        drift_orig = quantize_money(new_bal - prev_bal)
        base_currency = user_row.base_currency.upper()

        drift_base, quote = await self._fx.convert_amount(
            session,
            amount=drift_orig,
            from_currency=account.currency,
            to_currency=base_currency,
            as_of_date=reconciled_at.date(),
        )

        adjustment_tx_id: uuid.UUID | None = None
        if drift_orig != Decimal("0.0000"):
            adj_category = (
                await session.execute(
                    select(Category).where(
                        Category.slug == "balance_adjustment",
                        Category.user_id.is_(None),
                    )
                )
            ).scalar_one_or_none()

            direction = "outflow_drift" if drift_orig < Decimal("0") else "inflow_drift"
            tx = Transaction(
                user_id=user_id,
                account_id=account.id,
                tx_type="adjustment",
                amount_original=drift_orig,
                currency_original=account.currency.upper(),
                fx_rate_to_base=quote.rate,
                amount_base=drift_base,
                occurred_at=reconciled_at,
                merchant_raw_sanitized=f"Unlogged Cash / Drift ({account.name})"[:255],
                merchant_normalized="Unlogged Cash / Drift",
                category_id=adj_category.id if adj_category is not None else None,
                source_channel="reconciliation",
                confidence_score=1.0,
                status="auto_confirmed",
                metadata_json={
                    "guilt_free_reconciliation": True,
                    "drift_direction": direction,
                    "previous_balance": str(prev_bal),
                    "actual_balance": str(new_bal),
                    "fx_source": quote.source,
                    "note": note,
                },
            )
            session.add(tx)
            await session.flush()
            adjustment_tx_id = tx.id
            msg = (
                f"Reconciled {account.name} from {prev_bal} to {new_bal} {account.currency} "
                f"(drift {drift_orig:+} {account.currency}, recorded as Unlogged Cash / Drift)."
            )
        else:
            msg = f"{account.name} already matches {new_bal} {account.currency}; no drift recorded."

        account.current_balance = new_bal
        account.last_reconciled_at = reconciled_at
        await session.flush()

        return ReconciliationResult(
            account_id=account.id,
            account_name=account.name,
            currency=account.currency.upper(),
            previous_balance=prev_bal,
            actual_balance=new_bal,
            drift_original=drift_orig,
            base_currency=base_currency,
            fx_rate_to_base=quote.rate,
            drift_base=drift_base,
            adjustment_tx_id=adjustment_tx_id,
            category_slug="balance_adjustment",
            reconciled_at=reconciled_at,
            message=msg,
        )
