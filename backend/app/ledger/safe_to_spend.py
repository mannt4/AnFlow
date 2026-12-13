"""Deterministic Multi-Currency Safe-to-Spend Calculator (strict Decimal, 0% LLM arithmetic)."""

from __future__ import annotations

import calendar
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService, quantize_money

LIQUID_ACCOUNT_TYPES: frozenset[str] = frozenset({"bank", "e_wallet", "cash"})


class AccountBalanceItem(BaseModel):
    account_id: uuid.UUID
    name: str
    institution: str | None = None
    account_type: str
    currency: str
    balance_original: Decimal
    fx_rate_to_base: Decimal
    balance_base: Decimal
    fx_source: str
    included_in_liquid: bool


class UpcomingObligationItem(BaseModel):
    obligation_id: uuid.UUID
    name: str
    cadence: str
    next_due_date: date
    occurrences_in_cycle: int
    amount_original: Decimal
    currency: str
    fx_rate_to_base: Decimal
    total_amount_base: Decimal


class SafeToSpendResult(BaseModel):
    """Exact Decimal Safe-to-Spend calculation with multi-currency audit breakdown."""

    user_id: uuid.UUID
    as_of_date: date
    base_currency: str
    cycle_start_date: date
    cycle_end_date: date
    days_remaining: int
    liquid_balance_base: Decimal
    credit_card_balance_base: Decimal
    upcoming_obligations_base: Decimal
    monthly_savings_target_base: Decimal
    safe_to_spend_total: Decimal
    safe_to_spend_daily: Decimal
    safe_to_spend_weekly: Decimal
    cycle_spent_base: Decimal
    cycle_income_base: Decimal
    cycle_adjustments_base: Decimal
    excluded_transfers_count: int = 0
    excluded_duplicates_count: int = 0
    accounts: list[AccountBalanceItem] = Field(default_factory=list)
    upcoming_obligations: list[UpcomingObligationItem] = Field(default_factory=list)


def compute_cycle_bounds(as_of_date: date, cycle_start_day: int = 1) -> tuple[date, date]:
    """Compute inclusive `[cycle_start_date, cycle_end_date]` containing `as_of_date`."""
    start_day = max(1, min(28, int(cycle_start_day)))

    if start_day == 1:
        first = date(as_of_date.year, as_of_date.month, 1)
        last_dom = calendar.monthrange(as_of_date.year, as_of_date.month)[1]
        last = date(as_of_date.year, as_of_date.month, last_dom)
        return first, last

    if as_of_date.day >= start_day:
        start_y, start_m = as_of_date.year, as_of_date.month
        end_y = start_y + (1 if start_m == 12 else 0)
        end_m = 1 if start_m == 12 else start_m + 1
    else:
        end_y, end_m = as_of_date.year, as_of_date.month
        start_y = end_y - (1 if end_m == 1 else 0)
        start_m = 12 if end_m == 1 else end_m - 1

    start_dom = min(start_day, calendar.monthrange(start_y, start_m)[1])
    next_start_dom = min(start_day, calendar.monthrange(end_y, end_m)[1])
    cycle_start = date(start_y, start_m, start_dom)
    next_cycle_start = date(end_y, end_m, next_start_dom)
    cycle_end = next_cycle_start - timedelta(days=1)
    return cycle_start, cycle_end


def count_obligation_occurrences_in_window(
    *,
    next_due_date: date,
    cadence: str,
    window_start: date,
    window_end: date,
) -> int:
    """Count how many times a recurring obligation falls inside `[window_start, window_end]`."""
    if next_due_date > window_end or window_start > window_end:
        return 0
    if cadence == "weekly":
        count = 0
        cursor = next_due_date
        if cursor < window_start:
            delta_days = (window_start - cursor).days
            steps = (delta_days + 6) // 7
            cursor += timedelta(days=steps * 7)
        while cursor <= window_end:
            count += 1
            cursor += timedelta(days=7)
        return count
    # monthly / yearly: due once if next_due_date lies inside [window_start, window_end]
    return 1 if window_start <= next_due_date <= window_end else 0


def _parse_decimal_setting(raw: object, default: Decimal = Decimal("0")) -> Decimal:
    if raw is None:
        return quantize_money(default)
    try:
        dec = Decimal(str(raw))
        return quantize_money(dec) if dec.is_finite() else quantize_money(default)
    except (InvalidOperation, ValueError):
        return quantize_money(default)


class SafeToSpendCalculator:
    """Computes exact multi-currency Safe-to-Spend per remaining day and week."""

    def __init__(self, fx_service: FxService | None = None) -> None:
        self._fx = fx_service or FxService()

    async def calculate(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        as_of_date: date | None = None,
    ) -> SafeToSpendResult:
        """Compute Safe-to-Spend inside an RLS-scoped session (`anflow_app` or `readonly_agent`)."""
        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user_row is None:
            raise ValueError(f"User not found: {user_id}")

        base_currency = user_row.base_currency.upper()
        tz_name = user_row.timezone or "Asia/Tokyo"
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("UTC")

        effective_date = as_of_date or datetime.now(tz).date()
        settings_json = user_row.settings_json or {}
        cycle_start_day = int(settings_json.get("cycle_start_day", 1) or 1)
        monthly_savings_target = _parse_decimal_setting(
            settings_json.get("monthly_savings_target"), Decimal("0")
        )

        cycle_start, cycle_end = compute_cycle_bounds(effective_date, cycle_start_day)
        days_remaining = max(1, (cycle_end - effective_date).days + 1)

        # 1. Current Liquid Balances across all accounts converted to user's base_currency
        accounts = (
            (await session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        liquid_total = Decimal("0.0000")
        credit_card_total = Decimal("0.0000")
        account_items: list[AccountBalanceItem] = []

        for acct in accounts:
            bal_orig = quantize_money(Decimal(acct.current_balance))
            bal_base, quote = await self._fx.convert_amount(
                session,
                amount=bal_orig,
                from_currency=acct.currency,
                to_currency=base_currency,
                as_of_date=effective_date,
            )
            is_liquid = acct.account_type in LIQUID_ACCOUNT_TYPES
            if is_liquid:
                liquid_total += bal_base
            elif acct.account_type == "credit_card":
                credit_card_total += bal_base

            account_items.append(
                AccountBalanceItem(
                    account_id=acct.id,
                    name=acct.name,
                    institution=acct.institution,
                    account_type=acct.account_type,
                    currency=acct.currency.upper(),
                    balance_original=bal_orig,
                    fx_rate_to_base=quote.rate,
                    balance_base=bal_base,
                    fx_source=quote.source,
                    included_in_liquid=is_liquid,
                )
            )

        # 2. Upcoming Confirmed Recurring Obligations in [effective_date, cycle_end]
        obligations = (
            (
                await session.execute(
                    select(RecurringObligation)
                    .where(RecurringObligation.is_confirmed.is_(True))
                    .order_by(RecurringObligation.next_due_date.asc())
                )
            )
            .scalars()
            .all()
        )
        upcoming_total = Decimal("0.0000")
        upcoming_items: list[UpcomingObligationItem] = []

        for ob in obligations:
            occ = count_obligation_occurrences_in_window(
                next_due_date=ob.next_due_date,
                cadence=ob.cadence,
                window_start=effective_date,
                window_end=cycle_end,
            )
            if occ <= 0:
                continue
            amt_orig = quantize_money(Decimal(ob.amount))
            single_base, quote = await self._fx.convert_amount(
                session,
                amount=amt_orig,
                from_currency=ob.currency,
                to_currency=base_currency,
                as_of_date=effective_date,
            )
            total_ob_base = quantize_money(single_base * Decimal(occ))
            upcoming_total += total_ob_base
            upcoming_items.append(
                UpcomingObligationItem(
                    obligation_id=ob.id,
                    name=ob.name,
                    cadence=ob.cadence,
                    next_due_date=ob.next_due_date,
                    occurrences_in_cycle=occ,
                    amount_original=amt_orig,
                    currency=ob.currency.upper(),
                    fx_rate_to_base=quote.rate,
                    total_amount_base=total_ob_base,
                )
            )

        # 3. Safe-to-Spend exact Decimal arithmetic
        liquid_total = quantize_money(liquid_total)
        credit_card_total = quantize_money(credit_card_total)
        upcoming_total = quantize_money(upcoming_total)
        safe_total = quantize_money(liquid_total - upcoming_total - monthly_savings_target)
        safe_daily = (safe_total / Decimal(days_remaining)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        weekly_span = min(7, days_remaining)
        safe_weekly = (safe_total * Decimal(weekly_span) / Decimal(days_remaining)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )

        # 4. Cycle cash-flow totals (strictly excluding `transfer` and `merged_duplicate`!)
        cycle_start_dt = datetime(
            cycle_start.year, cycle_start.month, cycle_start.day, 0, 0, 0, tzinfo=tz
        ).astimezone(UTC)
        cycle_end_dt = datetime(
            effective_date.year,
            effective_date.month,
            effective_date.day,
            23,
            59,
            59,
            999999,
            tzinfo=tz,
        ).astimezone(UTC)

        tx_rows = (
            (
                await session.execute(
                    select(Transaction).where(
                        Transaction.occurred_at >= cycle_start_dt,
                        Transaction.occurred_at <= cycle_end_dt,
                    )
                )
            )
            .scalars()
            .all()
        )

        cycle_expenses = Decimal("0.0000")
        cycle_refunds = Decimal("0.0000")
        cycle_income = Decimal("0.0000")
        cycle_adjustments = Decimal("0.0000")
        excluded_transfers = 0
        excluded_duplicates = 0

        for tx in tx_rows:
            if tx.status == "merged_duplicate":
                excluded_duplicates += 1
                continue
            if tx.tx_type == "transfer":
                excluded_transfers += 1
                continue
            amt_b = quantize_money(Decimal(tx.amount_base))
            if tx.tx_type == "expense":
                cycle_expenses += amt_b
            elif tx.tx_type == "refund":
                cycle_refunds += amt_b
            elif tx.tx_type == "income":
                cycle_income += amt_b
            elif tx.tx_type == "adjustment":
                cycle_adjustments += amt_b

        cycle_spent = quantize_money(cycle_expenses - cycle_refunds)

        return SafeToSpendResult(
            user_id=user_id,
            as_of_date=effective_date,
            base_currency=base_currency,
            cycle_start_date=cycle_start,
            cycle_end_date=cycle_end,
            days_remaining=days_remaining,
            liquid_balance_base=liquid_total,
            credit_card_balance_base=credit_card_total,
            upcoming_obligations_base=upcoming_total,
            monthly_savings_target_base=monthly_savings_target,
            safe_to_spend_total=safe_total,
            safe_to_spend_daily=safe_daily,
            safe_to_spend_weekly=safe_weekly,
            cycle_spent_base=cycle_spent,
            cycle_income_base=quantize_money(cycle_income),
            cycle_adjustments_base=quantize_money(cycle_adjustments),
            excluded_transfers_count=excluded_transfers,
            excluded_duplicates_count=excluded_duplicates,
            accounts=account_items,
            upcoming_obligations=upcoming_items,
        )
