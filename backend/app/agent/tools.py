"""Pillar 4 Typed Deterministic Financial Tools (80% queries, 0% LLM arithmetic).

Every tool executes parameterized SQL inside PostgreSQL RLS sessions and performs all
arithmetic, percentages, and multi-currency FX conversions using exact Python `Decimal`.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, RecurringObligation, Transaction, User
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.reconciliation import GuiltFreeReconciler, ReconciliationResult
from app.ledger.safe_to_spend import SafeToSpendCalculator, SafeToSpendResult
from app.ledger.service import (
    LedgerService,
    SpendingBreakdownResult,
    local_day_bounds_utc,
    resolve_user_tz,
    user_today,
)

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


class TransactionSearchItem(BaseModel):
    id: uuid.UUID
    occurred_at: str
    occurred_date: str
    merchant: str
    merchant_normalized: str | None = None
    category_slug: str | None = None
    category_label_vi: str | None = None
    category_label_en: str | None = None
    tx_type: str
    amount_original: Decimal
    currency_original: str
    amount_base: Decimal
    account_id: uuid.UUID | None = None
    account_name: str | None = None
    account_usage_mode: str = "daily"
    source_channel: str
    status: str


class TransactionSearchResult(BaseModel):
    user_id: uuid.UUID
    base_currency: str
    timezone: str
    total_matched: int
    items: list[TransactionSearchItem] = Field(default_factory=list)


def compute_period_comparison_delta(
    period_a: SpendingBreakdownResult,
    period_b: SpendingBreakdownResult,
    *,
    label_a: str | None = None,
    label_b: str | None = None,
) -> dict[str, Any]:
    """Deterministically compute exact Python Decimal comparison delta between 2 breakdowns."""
    # Place chronologically later period as `current` and earlier period as `baseline`
    if period_b.start_date > period_a.start_date:
        current, baseline = period_b, period_a
        cur_label = label_b or f"{period_b.start_date.isoformat()}..{period_b.end_date.isoformat()}"
        base_label = (
            label_a or f"{period_a.start_date.isoformat()}..{period_a.end_date.isoformat()}"
        )
    else:
        current, baseline = period_a, period_b
        cur_label = label_a or f"{period_a.start_date.isoformat()}..{period_a.end_date.isoformat()}"
        base_label = (
            label_b or f"{period_b.start_date.isoformat()}..{period_b.end_date.isoformat()}"
        )

    cur_total = quantize_money(current.total_net_spending_base)
    base_total = quantize_money(baseline.total_net_spending_base)
    diff_amount = quantize_money(cur_total - base_total)
    diff_pct: str | None = None
    if base_total > Decimal("0"):
        pct_val = ((diff_amount * Decimal("100")) / base_total).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
        diff_pct = str(pct_val)

    cur_buckets = {b.key: b for b in current.buckets}
    base_buckets = {b.key: b for b in baseline.buckets}
    all_keys = set(cur_buckets) | set(base_buckets)
    category_deltas: list[dict[str, Any]] = []
    for k in all_keys:
        c_val = quantize_money(cur_buckets[k].net_spending) if k in cur_buckets else Decimal("0")
        b_val = quantize_money(base_buckets[k].net_spending) if k in base_buckets else Decimal("0")
        d_val = quantize_money(c_val - b_val)
        c_pct: str | None = None
        if b_val > Decimal("0"):
            c_pct = str(
                ((d_val * Decimal("100")) / b_val).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            )
        lbl = cur_buckets[k].label if k in cur_buckets else base_buckets[k].label
        category_deltas.append(
            {
                "key": k,
                "label": lbl,
                "current_amount": str(c_val),
                "baseline_amount": str(b_val),
                "diff_amount": str(d_val),
                "diff_pct": c_pct,
            }
        )
    category_deltas.sort(key=lambda x: abs(Decimal(x["diff_amount"])), reverse=True)

    return {
        "base_currency": current.base_currency,
        "current_period": {
            "label": cur_label,
            "start_date": current.start_date.isoformat(),
            "end_date": current.end_date.isoformat(),
            "total_net_spending_base": str(cur_total),
            "transaction_count": current.transaction_count,
        },
        "baseline_period": {
            "label": base_label,
            "start_date": baseline.start_date.isoformat(),
            "end_date": baseline.end_date.isoformat(),
            "total_net_spending_base": str(base_total),
            "transaction_count": baseline.transaction_count,
        },
        "diff_amount": str(diff_amount),
        "diff_pct": diff_pct,
        "direction": (
            "higher"
            if diff_amount > Decimal("0")
            else ("lower" if diff_amount < Decimal("0") else "same")
        ),
        "top_category_deltas": category_deltas[:6],
    }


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
        include_trip_accounts: bool = False,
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
                include_trip_accounts=include_trip_accounts,
            )

    async def search_transactions(
        self,
        *,
        user_id: uuid.UUID,
        query: str | None = None,
        category_slug: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        currency: str | None = None,
        min_amount: Decimal | None = None,
        max_amount: Decimal | None = None,
        limit: int = 15,
        include_trip_accounts: bool = True,
    ) -> TransactionSearchResult:
        """Search user transactions deterministically under readonly RLS + user timezone."""
        capped_limit = max(1, min(50, int(limit or 15)))
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            tz_name = user_row.timezone or "Asia/Tokyo"
            tz = resolve_user_tz(tz_name)
            base_currency = user_row.base_currency.upper()

            cats = {c.id: c for c in (await session.execute(select(Category))).scalars().all()}
            accts = {a.id: a for a in (await session.execute(select(Account))).scalars().all()}

            stmt = select(Transaction).where(Transaction.status != "merged_duplicate")
            if start_date is not None:
                start_utc, _ = local_day_bounds_utc(start_date, start_date, tz_name)
                stmt = stmt.where(Transaction.occurred_at >= start_utc)
            if end_date is not None:
                _, end_utc = local_day_bounds_utc(end_date, end_date, tz_name)
                stmt = stmt.where(Transaction.occurred_at <= end_utc)
            if currency:
                stmt = stmt.where(Transaction.currency_original == currency.strip().upper())

            rows = list(
                (
                    await session.execute(
                        stmt.order_by(Transaction.occurred_at.desc()).limit(500)
                    )
                )
                .scalars()
                .all()
            )

        q_low = (query or "").strip().lower()
        cat_filter = (category_slug or "").strip().lower()
        matched: list[TransactionSearchItem] = []

        for tx in rows:
            acct = accts.get(tx.account_id) if tx.account_id else None
            acct_mode = getattr(acct, "usage_mode", "daily") if acct else "daily"
            if not include_trip_accounts and acct_mode == "occasional_trip":
                continue

            cat = cats.get(tx.category_id) if tx.category_id else None
            c_slug = cat.slug if cat else None
            if cat_filter and (c_slug or "").lower() != cat_filter:
                continue

            amt_orig = quantize_money(Decimal(tx.amount_original))
            amt_base = quantize_money(Decimal(tx.amount_base))
            if min_amount is not None and amt_orig < min_amount and amt_base < min_amount:
                continue
            if max_amount is not None and amt_orig > max_amount and amt_base > max_amount:
                continue

            if q_low:
                meta_note = str((tx.metadata_json or {}).get("note") or "")
                haystack = " ".join(
                    [
                        tx.merchant_raw_sanitized or "",
                        tx.merchant_normalized or "",
                        acct.name if acct else "",
                        acct.institution if (acct and acct.institution) else "",
                        c_slug or "",
                        cat.name_vi if cat else "",
                        cat.name_en if cat else "",
                        meta_note,
                    ]
                ).lower()
                tokens = [tok for tok in q_low.split() if tok]
                if not all(tok in haystack for tok in tokens):
                    continue

            occ_utc = (
                tx.occurred_at.replace(tzinfo=UTC)
                if tx.occurred_at.tzinfo is None
                else tx.occurred_at
            )
            occ_local = occ_utc.astimezone(tz)
            matched.append(
                TransactionSearchItem(
                    id=tx.id,
                    occurred_at=occ_local.isoformat(),
                    occurred_date=occ_local.date().isoformat(),
                    merchant=tx.merchant_normalized or tx.merchant_raw_sanitized,
                    merchant_normalized=tx.merchant_normalized,
                    category_slug=c_slug,
                    category_label_vi=cat.name_vi if cat else None,
                    category_label_en=cat.name_en if cat else None,
                    tx_type=tx.tx_type,
                    amount_original=amt_orig,
                    currency_original=tx.currency_original.upper(),
                    amount_base=amt_base,
                    account_id=tx.account_id,
                    account_name=acct.name if acct else None,
                    account_usage_mode=acct_mode,
                    source_channel=tx.source_channel,
                    status=tx.status,
                )
            )

        return TransactionSearchResult(
            user_id=user_id,
            base_currency=base_currency,
            timezone=tz_name,
            total_matched=len(matched),
            items=matched[:capped_limit],
        )

    async def detect_recurring_subscriptions(
        self,
        *,
        user_id: uuid.UUID,
        lookback_days: int = 120,
        as_of_date: date | None = None,
    ) -> RecurringSubscriptionsResult:
        """Detect recurring charges & ghost subscriptions using deterministic cadence analysis."""
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            tz_name = user_row.timezone or "Asia/Tokyo"
            tz = resolve_user_tz(tz_name)
            effective_date = as_of_date or user_today(tz_name)
            start_day = effective_date - timedelta(days=max(14, lookback_days))
            start_dt, end_dt = local_day_bounds_utc(start_day, effective_date, tz_name)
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
                local_dates = [
                    (
                        t.occurred_at.replace(tzinfo=UTC)
                        if t.occurred_at.tzinfo is None
                        else t.occurred_at
                    )
                    .astimezone(tz)
                    .date()
                    for t in txs
                ]
                intervals = [
                    Decimal((local_dates[i] - local_dates[i - 1]).days)
                    for i in range(1, len(local_dates))
                    if (local_dates[i] - local_dates[i - 1]).days > 0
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

                last_date = local_dates[-1]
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
        include_trip_accounts: bool = False,
    ) -> SpendingAnomaliesResult:
        """Detect category spending spikes and outlier transactions using Decimal math."""
        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            tz_name = user_row.timezone or "Asia/Tokyo"
            effective_date = as_of_date or user_today(tz_name)
            period_start = effective_date - timedelta(days=max(1, period_days) - 1)
            baseline_end = period_start - timedelta(days=1)
            baseline_start = baseline_end - timedelta(days=max(7, baseline_days) - 1)

            all_start_dt, all_end_dt = local_day_bounds_utc(baseline_start, effective_date, tz_name)
            period_start_dt, _ = local_day_bounds_utc(period_start, period_start, tz_name)
            base_currency = user_row.base_currency.upper()

            cats = {c.id: c for c in (await session.execute(select(Category))).scalars().all()}
            trip_account_ids: set[uuid.UUID] = set()
            if not include_trip_accounts:
                accounts = list((await session.execute(select(Account))).scalars().all())
                trip_account_ids = {
                    a.id
                    for a in accounts
                    if getattr(a, "usage_mode", "daily") == "occasional_trip"
                }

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
            if not include_trip_accounts and trip_account_ids:
                txs = [tx for tx in txs if tx.account_id not in trip_account_ids]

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
