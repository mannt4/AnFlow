"""Deterministic Multi-Currency Safe-to-Spend Calculator (strict Decimal, 0% LLM arithmetic)."""

from __future__ import annotations

import calendar
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, Category, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService, quantize_money

LIQUID_ACCOUNT_TYPES: frozenset[str] = frozenset({"bank", "e_wallet", "cash"})
BudgetMode = Literal["paycheck_cycle", "liquid_balance"]
_FIXED_BILL_CATEGORIES: frozenset[str] = frozenset(
    {"housing_rent", "subscriptions", "utilities", "family_support"}
)
_GENERIC_OBLIGATION_PATTERNS: frozenset[str] = frozenset(
    {"onboarding_fixed_bills", "monthly fixed bills", "fixed bills"}
)


class AccountBalanceItem(BaseModel):
    account_id: uuid.UUID
    name: str
    institution: str | None = None
    account_type: str
    usage_mode: str = "daily"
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
    budget_mode: BudgetMode = "liquid_balance"
    cycle_start_date: date
    cycle_end_date: date
    days_remaining: int
    monthly_income_base: Decimal = Decimal("0.0000")
    liquid_balance_base: Decimal
    credit_card_balance_base: Decimal
    upcoming_obligations_base: Decimal
    total_cycle_fixed_obligations_base: Decimal = Decimal("0.0000")
    monthly_savings_target_base: Decimal
    safe_to_spend_total: Decimal
    safe_to_spend_daily: Decimal
    safe_to_spend_weekly: Decimal
    cycle_spent_base: Decimal
    cycle_variable_spent_base: Decimal = Decimal("0.0000")
    cycle_income_base: Decimal
    cycle_adjustments_base: Decimal
    cash_buffer_warning: bool = False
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


def _matches_fixed_obligation(
    *,
    tx: Transaction,
    category_slug: str | None,
    tx_amount_base: Decimal,
    obligation: RecurringObligation,
    obligation_single_base: Decimal,
) -> bool:
    """Return True if a cycle expense represents an already-paid confirmed fixed obligation."""
    tx_merch = (tx.merchant_normalized or tx.merchant_raw_sanitized or "").strip().lower()
    ob_pat = (obligation.merchant_pattern or "").strip().lower()
    ob_name = (obligation.name or "").strip().lower()

    # 1. Explicit merchant_pattern / obligation name match (within generous +/-30% utility drift)
    if ob_pat and len(ob_pat) >= 3 and ob_pat not in _GENERIC_OBLIGATION_PATTERNS:
        pattern_hit = (ob_pat in tx_merch) or (len(tx_merch) >= 3 and tx_merch in ob_pat)
        if not pattern_hit:
            tokens = [tok for tok in ob_pat.split() if len(tok) >= 3]
            if tokens and all(tok in tx_merch for tok in tokens):
                pattern_hit = True
        if pattern_hit:
            if obligation_single_base <= Decimal("0"):
                return True
            diff_ratio = abs(tx_amount_base - obligation_single_base) / obligation_single_base
            if diff_ratio <= Decimal("0.30"):
                return True

    if (
        ob_name
        and len(ob_name) >= 3
        and ob_name not in _GENERIC_OBLIGATION_PATTERNS
        and ob_name in tx_merch
        and obligation_single_base > Decimal("0")
    ):
        diff_ratio = abs(tx_amount_base - obligation_single_base) / obligation_single_base
        if diff_ratio <= Decimal("0.20"):
            return True

    # 2. Fixed-bill category match with amount within +/-10%
    return bool(
        category_slug in _FIXED_BILL_CATEGORIES
        and obligation_single_base > Decimal("0")
        and abs(tx_amount_base - obligation_single_base) / obligation_single_base <= Decimal("0.10")
    )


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
        settings_override: dict[str, object] | None = None,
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
        settings_json = dict(user_row.settings_json or {})
        if settings_override:
            settings_json.update(settings_override)
        cycle_start_day = int(settings_json.get("cycle_start_day", 1) or 1)
        monthly_savings_target = _parse_decimal_setting(
            settings_json.get("monthly_savings_target"), Decimal("0")
        )
        monthly_income_base = _parse_decimal_setting(
            settings_json.get("monthly_income"), Decimal("0")
        )
        raw_budget_mode = str(settings_json.get("budget_mode") or "liquid_balance").strip().lower()
        budget_mode: BudgetMode = (
            "paycheck_cycle"
            if raw_budget_mode == "paycheck_cycle" and monthly_income_base > Decimal("0")
            else "liquid_balance"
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
            acct_usage_mode = getattr(acct, "usage_mode", None) or "daily"
            is_liquid = (
                acct.account_type in LIQUID_ACCOUNT_TYPES
                and acct_usage_mode != "savings_investment"
            )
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
                    usage_mode=acct_usage_mode,
                    currency=acct.currency.upper(),
                    balance_original=bal_orig,
                    fx_rate_to_base=quote.rate,
                    balance_base=bal_base,
                    fx_source=quote.source,
                    included_in_liquid=is_liquid,
                )
            )

        # 2. Confirmed Recurring Obligations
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
        total_cycle_fixed = Decimal("0.0000")
        upcoming_items: list[UpcomingObligationItem] = []
        # Track active cycle obligation slots for double-count prevention in paycheck_cycle mode
        cycle_obligation_slots: list[tuple[RecurringObligation, Decimal, int]] = []

        for ob in obligations:
            if budget_mode == "paycheck_cycle":
                if ob.cadence == "monthly":
                    occ = 1
                else:
                    occ = count_obligation_occurrences_in_window(
                        next_due_date=ob.next_due_date,
                        cadence=ob.cadence,
                        window_start=cycle_start,
                        window_end=cycle_end,
                    )
            else:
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
            total_cycle_fixed += total_ob_base
            cycle_obligation_slots.append((ob, single_base, occ))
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

        # 3. Cycle cash-flow totals (strictly excluding `transfer` and `merged_duplicate`!)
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
                    select(Transaction)
                    .where(
                        Transaction.occurred_at >= cycle_start_dt,
                        Transaction.occurred_at <= cycle_end_dt,
                    )
                    .order_by(Transaction.occurred_at.asc())
                )
            )
            .scalars()
            .all()
        )

        cat_slug_by_id: dict[uuid.UUID, str] = {}
        if budget_mode == "paycheck_cycle" and tx_rows:
            cat_slug_by_id = {
                c.id: c.slug for c in (await session.execute(select(Category))).scalars().all()
            }

        cycle_expenses = Decimal("0.0000")
        cycle_variable_expenses = Decimal("0.0000")
        cycle_refunds = Decimal("0.0000")
        cycle_income = Decimal("0.0000")
        cycle_adjustments = Decimal("0.0000")
        excluded_transfers = 0
        excluded_duplicates = 0
        remaining_slots = [slots for _, _, slots in cycle_obligation_slots]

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
                if budget_mode == "paycheck_cycle":
                    cat_slug = cat_slug_by_id.get(tx.category_id) if tx.category_id else None
                    matched_fixed = False
                    for idx, (ob, ob_single_base, _occ) in enumerate(cycle_obligation_slots):
                        if remaining_slots[idx] <= 0:
                            continue
                        if _matches_fixed_obligation(
                            tx=tx,
                            category_slug=cat_slug,
                            tx_amount_base=amt_b,
                            obligation=ob,
                            obligation_single_base=ob_single_base,
                        ):
                            remaining_slots[idx] -= 1
                            matched_fixed = True
                            break
                    if not matched_fixed:
                        cycle_variable_expenses += amt_b
                else:
                    cycle_variable_expenses += amt_b
            elif tx.tx_type == "refund":
                cycle_refunds += amt_b
            elif tx.tx_type == "income":
                cycle_income += amt_b
            elif tx.tx_type == "adjustment":
                cycle_adjustments += amt_b

        cycle_spent = quantize_money(cycle_expenses - cycle_refunds)
        cycle_variable_spent = quantize_money(cycle_variable_expenses - cycle_refunds)

        # 4. Safe-to-Spend exact Decimal arithmetic (Paycheck-Cycle vs Liquid-Balance)
        liquid_total = quantize_money(liquid_total)
        credit_card_total = quantize_money(credit_card_total)
        upcoming_total = quantize_money(upcoming_total)
        total_cycle_fixed = quantize_money(total_cycle_fixed)

        if budget_mode == "paycheck_cycle":
            safe_total = quantize_money(
                monthly_income_base
                - total_cycle_fixed
                - monthly_savings_target
                - cycle_variable_spent
            )
            cash_buffer_warning = bool(liquid_total > Decimal("0") and liquid_total < safe_total)
        else:
            safe_total = quantize_money(liquid_total - upcoming_total - monthly_savings_target)
            cash_buffer_warning = False

        safe_daily = (safe_total / Decimal(days_remaining)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        weekly_span = min(7, days_remaining)
        safe_weekly = (safe_total * Decimal(weekly_span) / Decimal(days_remaining)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )

        return SafeToSpendResult(
            user_id=user_id,
            as_of_date=effective_date,
            base_currency=base_currency,
            budget_mode=budget_mode,
            cycle_start_date=cycle_start,
            cycle_end_date=cycle_end,
            days_remaining=days_remaining,
            monthly_income_base=monthly_income_base,
            liquid_balance_base=liquid_total,
            credit_card_balance_base=credit_card_total,
            upcoming_obligations_base=upcoming_total,
            total_cycle_fixed_obligations_base=total_cycle_fixed,
            monthly_savings_target_base=monthly_savings_target,
            safe_to_spend_total=safe_total,
            safe_to_spend_daily=safe_daily,
            safe_to_spend_weekly=safe_weekly,
            cycle_spent_base=cycle_spent,
            cycle_variable_spent_base=cycle_variable_spent,
            cycle_income_base=quantize_money(cycle_income),
            cycle_adjustments_base=quantize_money(cycle_adjustments),
            cash_buffer_warning=cash_buffer_warning,
            excluded_transfers_count=excluded_transfers,
            excluded_duplicates_count=excluded_duplicates,
            accounts=account_items,
            upcoming_obligations=upcoming_items,
        )
