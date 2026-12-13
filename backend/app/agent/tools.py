"""Pillar 4 Typed Deterministic Financial Tools (80% queries, 0% LLM arithmetic).

Every tool executes parameterized SQL inside PostgreSQL RLS sessions and performs all
arithmetic, percentages, and multi-currency FX conversions using exact Python `Decimal`.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Category, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.reconciliation import GuiltFreeReconciler, ReconciliationResult
from app.ledger.safe_to_spend import SafeToSpendCalculator, SafeToSpendResult
from app.ledger.service import LedgerService, SpendingBreakdownResult

_SUBSCRIPTION_HINT_TOKENS: tuple[str, ...] = (
    "netflix",
    "spotify",
    "icloud",
    "apple",
    "chatgpt",
    "openai",
    "claude",
    "anthropic",
    "github",
    "youtube",
    "amazon prime",
    "adobe",
    "notion",
    "dropbox",
    "gym",
    "fitness",
    "anytime",
    "docomo",
    "softbank",
    "au ",
    "rakuten mobile",
    "nhk",
    "hulu",
    "disney",
    "membership",
    "subscription",
)


class DetectedSubscriptionItem(BaseModel):
    merchant: str
    cadence: Literal["weekly", "monthly", "yearly"]
    average_amount_original: Decimal
    currency: str
    average_amount_base: Decimal
    occurrence_count: int
    last_charged_at: date
    predicted_next_due_date: date
    days_until_due: int
    is_confirmed_obligation: bool
    obligation_id: uuid.UUID | None = None
    is_ghost_candidate: bool = False
    reason: str = ""


class RecurringSubscriptionsResult(BaseModel):
    user_id: uuid.UUID
    as_of_date: date
    lookback_days: int
    base_currency: str
    total_monthly_equivalent_base: Decimal
    subscriptions: list[DetectedSubscriptionItem] = Field(default_factory=list)
    upcoming_within_3_days: list[DetectedSubscriptionItem] = Field(default_factory=list)


class SpendingAnomalyItem(BaseModel):
    anomaly_type: Literal["category_spike", "transaction_outlier"]
    title: str
    category_slug: str | None = None
    merchant: str | None = None
    transaction_id: uuid.UUID | None = None
    current_amount_base: Decimal
    baseline_amount_base: Decimal
    ratio: Decimal
    base_currency: str
    explanation: str


class SpendingAnomaliesResult(BaseModel):
    user_id: uuid.UUID
    as_of_date: date
    period_days: int
    baseline_days: int
    base_currency: str
    anomalies: list[SpendingAnomalyItem] = Field(default_factory=list)


def _median_decimal(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return Decimal("0.0000")
    mid = n // 2
    if n % 2 == 1:
        return quantize_money(ordered[mid])
    return quantize_money((ordered[mid - 1] + ordered[mid]) / Decimal("2"))


def _infer_cadence_days(
    avg_interval_days: Decimal,
) -> tuple[Literal["weekly", "monthly", "yearly"], int] | None:
    if Decimal("5") <= avg_interval_days <= Decimal("9"):
        return "weekly", 7
    if Decimal("25") <= avg_interval_days <= Decimal("35"):
        return "monthly", 30
    if Decimal("350") <= avg_interval_days <= Decimal("380"):
        return "yearly", 365
    return None


def _monthly_equivalent(amount: Decimal, cadence: str) -> Decimal:
    if cadence == "weekly":
        return quantize_money(amount * Decimal("52") / Decimal("12"))
    if cadence == "yearly":
        return quantize_money(amount / Decimal("12"))
    return quantize_money(amount)


class DeterministicFinancialTools:
    """Typed, RLS-enforced, 0%-LLM-arithmetic financial tool suite for Pillar 4."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        fx_service: FxService | None = None,
    ) -> None:
        self._db = db or get_db_manager()
        self._fx = fx_service or FxService()
        self._sts = SafeToSpendCalculator(fx_service=self._fx)
        self._ledger = LedgerService(fx_service=self._fx)
        self._reconciler = GuiltFreeReconciler(fx_service=self._fx)

    async def calculate_safe_to_spend(
        self,
        *,
        user_id: uuid.UUID,
        as_of_date: date | None = None,
    ) -> SafeToSpendResult:
        """Compute deterministic multi-currency Safe-to-Spend under readonly RLS session."""
        async with self._db.readonly_tenant_session(user_id) as session:
            return await self._sts.calculate(session, user_id=user_id, as_of_date=as_of_date)

    async def get_spending_breakdown(
        self,
        *,
        user_id: uuid.UUID,
        start_date: date,
        end_date: date,
        group_by: Literal["category", "merchant", "currency", "day"] = "category",
        currency_mode: Literal["base", "original"] = "base",
    ) -> SpendingBreakdownResult:
        """Compute deterministic spending breakdown under readonly RLS session."""
        async with self._db.readonly_tenant_session(user_id) as session:
            return await self._ledger.get_spending_breakdown(
                session,
                user_id=user_id,
                start_date=start_date,
                end_date=end_date,
                group_by=group_by,
                currency_mode=currency_mode,
            )

    async def detect_recurring_subscriptions(
        self,
        *,
        user_id: uuid.UUID,
        lookback_days: int = 120,
        as_of_date: date | None = None,
    ) -> RecurringSubscriptionsResult:
        """Detect recurring charges & ghost subscriptions using deterministic cadence analysis."""
        effective_date = as_of_date or datetime.now(UTC).date()
        start_dt = datetime.combine(
            effective_date - timedelta(days=max(14, lookback_days)),
            datetime.min.time(),
            tzinfo=UTC,
        )
        end_dt = datetime.combine(effective_date, datetime.max.time(), tzinfo=UTC)

        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            base_currency = user_row.base_currency.upper()

            tx_rows = list(
                (
                    await session.execute(
                        select(Transaction)
                        .where(
                            Transaction.tx_type == "expense",
                            Transaction.status != "merged_duplicate",
                            Transaction.occurred_at >= start_dt,
                            Transaction.occurred_at <= end_dt,
                        )
                        .order_by(Transaction.occurred_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            obligations = list((await session.execute(select(RecurringObligation))).scalars().all())
            cats = {c.id: c.slug for c in (await session.execute(select(Category))).scalars().all()}

            grouped: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
            for tx in tx_rows:
                merch_key = (tx.merchant_normalized or tx.merchant_raw_sanitized).strip().lower()
                grouped[(merch_key, tx.currency_original.upper())].append(tx)

            detected: list[DetectedSubscriptionItem] = []
            matched_ob_ids: set[uuid.UUID] = set()

            for (merch_key, ccy), txs in grouped.items():
                if len(txs) < 2:
                    continue
                txs.sort(key=lambda t: t.occurred_at)
                intervals = [
                    Decimal((txs[i].occurred_at.date() - txs[i - 1].occurred_at.date()).days)
                    for i in range(1, len(txs))
                    if (txs[i].occurred_at.date() - txs[i - 1].occurred_at.date()).days > 0
                ]
                if not intervals:
                    continue
                avg_interval = sum(intervals, Decimal("0")) / Decimal(len(intervals))
                cadence_info = _infer_cadence_days(avg_interval)
                if cadence_info is None:
                    continue
                cadence, step_days = cadence_info

                orig_amounts = [quantize_money(Decimal(t.amount_original)) for t in txs]
                base_amounts = [quantize_money(Decimal(t.amount_base)) for t in txs]
                avg_orig = quantize_money(
                    sum(orig_amounts, Decimal("0")) / Decimal(len(orig_amounts))
                )
                avg_base = quantize_money(
                    sum(base_amounts, Decimal("0")) / Decimal(len(base_amounts))
                )
                if avg_orig <= Decimal("0"):
                    continue

                # Consistency check: amounts within +/- 10% of average
                spread = max(orig_amounts) - min(orig_amounts)
                if spread / avg_orig > Decimal("0.10"):
                    continue

                last_date = txs[-1].occurred_at.date()
                next_due = last_date + timedelta(days=step_days)
                days_until = (next_due - effective_date).days

                # Match against existing recurring_obligations
                matched_ob = next(
                    (
                        ob
                        for ob in obligations
                        if ob.merchant_pattern.lower() in merch_key
                        or merch_key in ob.merchant_pattern.lower()
                    ),
                    None,
                )
                is_confirmed = False
                ob_id: uuid.UUID | None = None
                if matched_ob is not None:
                    matched_ob_ids.add(matched_ob.id)
                    is_confirmed = matched_ob.is_confirmed
                    ob_id = matched_ob.id
                    next_due = matched_ob.next_due_date
                    days_until = (next_due - effective_date).days

                cat_slug = cats.get(txs[-1].category_id) if txs[-1].category_id else None
                looks_like_sub = cat_slug == "subscriptions" or any(
                    tok in merch_key for tok in _SUBSCRIPTION_HINT_TOKENS
                )
                is_ghost = (not is_confirmed) or (looks_like_sub and 0 <= days_until <= 3)
                display_merchant = (
                    txs[-1].merchant_normalized or txs[-1].merchant_raw_sanitized
                ).strip()

                detected.append(
                    DetectedSubscriptionItem(
                        merchant=display_merchant,
                        cadence=cadence,
                        average_amount_original=avg_orig,
                        currency=ccy,
                        average_amount_base=avg_base,
                        occurrence_count=len(txs),
                        last_charged_at=last_date,
                        predicted_next_due_date=next_due,
                        days_until_due=days_until,
                        is_confirmed_obligation=is_confirmed,
                        obligation_id=ob_id,
                        is_ghost_candidate=is_ghost,
                        reason=(
                            f"Detected {len(txs)} {cadence} charges (~{avg_orig} {ccy}); "
                            f"next due {next_due.isoformat()}"
                        ),
                    )
                )

            # Include DB obligations not already matched by transaction history
            for ob in obligations:
                if ob.id in matched_ob_ids:
                    continue
                amt_orig = quantize_money(Decimal(ob.amount))
                amt_base, _ = await self._fx.convert_amount(
                    session,
                    amount=amt_orig,
                    from_currency=ob.currency,
                    to_currency=base_currency,
                    as_of_date=effective_date,
                )
                days_until = (ob.next_due_date - effective_date).days
                cadence_val: Literal["weekly", "monthly", "yearly"] = (
                    ob.cadence  # type: ignore[assignment]
                    if ob.cadence in ("weekly", "monthly", "yearly")
                    else "monthly"
                )
                detected.append(
                    DetectedSubscriptionItem(
                        merchant=ob.name,
                        cadence=cadence_val,
                        average_amount_original=amt_orig,
                        currency=ob.currency.upper(),
                        average_amount_base=amt_base,
                        occurrence_count=0,
                        last_charged_at=ob.next_due_date,
                        predicted_next_due_date=ob.next_due_date,
                        days_until_due=days_until,
                        is_confirmed_obligation=ob.is_confirmed,
                        obligation_id=ob.id,
                        is_ghost_candidate=(not ob.is_confirmed) or (0 <= days_until <= 3),
                        reason=(
                            f"Tracked recurring obligation ({ob.cadence}); due {ob.next_due_date}"
                        ),
                    )
                )

            detected.sort(key=lambda item: (item.days_until_due, -item.average_amount_base))
            total_monthly_base = quantize_money(
                sum(
                    (_monthly_equivalent(s.average_amount_base, s.cadence) for s in detected),
                    Decimal("0.0000"),
                )
            )
            upcoming_3d = [s for s in detected if 0 <= s.days_until_due <= 3]

            return RecurringSubscriptionsResult(
                user_id=user_id,
                as_of_date=effective_date,
                lookback_days=lookback_days,
                base_currency=base_currency,
                total_monthly_equivalent_base=total_monthly_base,
                subscriptions=detected,
                upcoming_within_3_days=upcoming_3d,
            )

    async def detect_spending_anomalies(
        self,
        *,
        user_id: uuid.UUID,
        period_days: int = 30,
        baseline_days: int = 90,
        as_of_date: date | None = None,
    ) -> SpendingAnomaliesResult:
        """Detect category spending spikes and outlier transactions using Decimal math."""
        effective_date = as_of_date or datetime.now(UTC).date()
        period_start = effective_date - timedelta(days=max(1, period_days) - 1)
        baseline_end = period_start - timedelta(days=1)
        baseline_start = baseline_end - timedelta(days=max(7, baseline_days) - 1)

        all_start_dt = datetime.combine(baseline_start, datetime.min.time(), tzinfo=UTC)
        all_end_dt = datetime.combine(effective_date, datetime.max.time(), tzinfo=UTC)
        period_start_dt = datetime.combine(period_start, datetime.min.time(), tzinfo=UTC)

        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            base_currency = user_row.base_currency.upper()

            cats = {c.id: c for c in (await session.execute(select(Category))).scalars().all()}
            txs = list(
                (
                    await session.execute(
                        select(Transaction).where(
                            Transaction.tx_type == "expense",
                            Transaction.status != "merged_duplicate",
                            Transaction.occurred_at >= all_start_dt,
                            Transaction.occurred_at <= all_end_dt,
                        )
                    )
                )
                .scalars()
                .all()
            )

        current_by_cat: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        baseline_by_cat: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        baseline_vals_by_cat: dict[str, list[Decimal]] = defaultdict(list)
        current_txs: list[Transaction] = []
        all_amounts: list[Decimal] = []

        for tx in txs:
            cat = cats.get(tx.category_id) if tx.category_id else None
            slug = cat.slug if cat else "other_expense"
            amt = quantize_money(Decimal(tx.amount_base))
            all_amounts.append(amt)
            if tx.occurred_at >= period_start_dt:
                current_by_cat[slug] += amt
                current_txs.append(tx)
            else:
                baseline_by_cat[slug] += amt
                baseline_vals_by_cat[slug].append(amt)

        anomalies: list[SpendingAnomalyItem] = []
        scale_factor = Decimal(period_days) / Decimal(max(1, baseline_days))

        # 1. Category-level spending spikes (>= 1.5x normalized baseline)
        for slug, cur_sum in current_by_cat.items():
            base_raw = baseline_by_cat.get(slug, Decimal("0.0000"))
            if base_raw <= Decimal("0"):
                continue
            expected_period = quantize_money(base_raw * scale_factor)
            if expected_period <= Decimal("0"):
                continue
            ratio = (cur_sum / expected_period).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if ratio >= Decimal("1.50"):
                anomalies.append(
                    SpendingAnomalyItem(
                        anomaly_type="category_spike",
                        title=f"Spending spike in {slug}",
                        category_slug=slug,
                        current_amount_base=quantize_money(cur_sum),
                        baseline_amount_base=expected_period,
                        ratio=ratio,
                        base_currency=base_currency,
                        explanation=(
                            f"Category '{slug}' reached {quantize_money(cur_sum)} {base_currency} "
                            f"over the last {period_days}d vs {expected_period} {base_currency} "
                            f"baseline ({ratio}x)."
                        ),
                    )
                )

        # 2. Single-transaction outliers (>= 2.5x overall median or >= 2.0x category baseline avg)
        overall_median = _median_decimal(all_amounts)
        for tx in current_txs:
            amt = quantize_money(Decimal(tx.amount_base))
            cat = cats.get(tx.category_id) if tx.category_id else None
            slug = cat.slug if cat else "other_expense"
            hist_vals = baseline_vals_by_cat.get(slug, [])

            ref_val: Decimal | None = None
            threshold = Decimal("2.50")
            if len(hist_vals) >= 3:
                ref_val = quantize_money(sum(hist_vals, Decimal("0")) / Decimal(len(hist_vals)))
                threshold = Decimal("2.00")
            elif len(all_amounts) >= 4 and overall_median > Decimal("0"):
                ref_val = overall_median
                threshold = Decimal("2.50")

            if ref_val is not None and ref_val > Decimal("0"):
                ratio = (amt / ref_val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if ratio >= threshold:
                    anomalies.append(
                        SpendingAnomalyItem(
                            anomaly_type="transaction_outlier",
                            title=f"Unusually large charge at {tx.merchant_raw_sanitized}",
                            category_slug=slug,
                            merchant=tx.merchant_raw_sanitized,
                            transaction_id=tx.id,
                            current_amount_base=amt,
                            baseline_amount_base=ref_val,
                            ratio=ratio,
                            base_currency=base_currency,
                            explanation=(
                                f"Charge of {amt} {base_currency} at {tx.merchant_raw_sanitized} "
                                f"is {ratio}x the typical {ref_val} {base_currency} baseline."
                            ),
                        )
                    )

        anomalies.sort(key=lambda a: a.ratio, reverse=True)
        return SpendingAnomaliesResult(
            user_id=user_id,
            as_of_date=effective_date,
            period_days=period_days,
            baseline_days=baseline_days,
            base_currency=base_currency,
            anomalies=anomalies[:20],
        )

    async def reconcile_account_balance(
        self,
        *,
        user_id: uuid.UUID,
        account_id: uuid.UUID,
        actual_balance: Decimal,
        note: str | None = None,
    ) -> ReconciliationResult:
        """Execute guilt-free account reconciliation inside RLS-enforced tenant session."""
        async with self._db.tenant_session(user_id) as session:
            return await self._reconciler.reconcile(
                session,
                user_id=user_id,
                account_id=account_id,
                actual_balance=actual_balance,
                note=note,
            )
