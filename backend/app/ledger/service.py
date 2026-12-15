"""Multi-currency cash-flow ledger service: account matching and deterministic breakdowns."""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, Category, Transaction, User
from app.ledger.fx_service import FxService, quantize_money

_CARD_DIGITS_RE = re.compile(r"(\d{4})")

NON_EXPENSE_CATEGORY_SLUGS: frozenset[str] = frozenset(
    {
        "internal_transfer",
        "card_repayment",
        "ewallet_topup",
        "investment_savings",
        "p2p_settlement",
    }
)


def resolve_user_tz(tz_name: str | None) -> ZoneInfo:
    """Resolve user timezone safely, defaulting to Asia/Tokyo."""
    try:
        return ZoneInfo((tz_name or "Asia/Tokyo").strip() or "Asia/Tokyo")
    except Exception:
        return ZoneInfo("Asia/Tokyo")


def user_today(tz_name: str | None, now_utc: datetime | None = None) -> date:
    """Return current calendar date in the user's local timezone."""
    tz = resolve_user_tz(tz_name)
    ref = now_utc or datetime.now(UTC)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    return ref.astimezone(tz).date()


def local_day_bounds_utc(
    start_date: date,
    end_date: date,
    tz_name: str | None,
) -> tuple[datetime, datetime]:
    """Convert inclusive local calendar `[start_date, end_date]` into exact UTC timestamps."""
    tz = resolve_user_tz(tz_name)
    start_utc = datetime(
        start_date.year, start_date.month, start_date.day, 0, 0, 0, 0, tzinfo=tz
    ).astimezone(UTC)
    end_utc = datetime(
        end_date.year, end_date.month, end_date.day, 23, 59, 59, 999999, tzinfo=tz
    ).astimezone(UTC)
    return start_utc, end_utc


class SpendingGroupBucket(BaseModel):
    key: str
    label: str
    currency: str
    gross_expense: Decimal
    refunds: Decimal
    net_spending: Decimal
    transaction_count: int
    share_pct: Decimal


class CategoryBreakdownItem(BaseModel):
    """Decimal-exact category slice for Donut chart & Accordion breakdown."""

    category_slug: str
    name_vi: str
    name_en: str
    icon: str = "tag"
    total_base: Decimal
    share_pct: Decimal
    tx_count: int


class SpendingBreakdownResult(BaseModel):
    """Exact Decimal spending breakdown excluding transfers, adjustments, and merged duplicates."""

    user_id: uuid.UUID
    period: Literal["current_cycle", "previous_cycle", "custom"] = "custom"
    start_date: date
    end_date: date
    cycle_start_date: date
    cycle_end_date: date
    group_by: Literal["category", "merchant", "currency", "day"]
    currency_mode: Literal["base", "original"]
    base_currency: str
    total_spent_base: Decimal
    total_gross_expense_base: Decimal
    total_refunds_base: Decimal
    total_net_spending_base: Decimal
    transaction_count: int
    excluded_transfers_count: int
    excluded_duplicates_count: int
    excluded_adjustments_count: int
    excluded_trip_accounts_count: int = 0
    excluded_non_expense_count: int = 0
    buckets: list[SpendingGroupBucket] = Field(default_factory=list)
    categories: list[CategoryBreakdownItem] = Field(default_factory=list)


class LedgerService:
    """Core ledger query & account-resolution helpers (strictly Decimal math)."""

    def __init__(self, fx_service: FxService | None = None) -> None:
        self._fx = fx_service or FxService()

    def match_account_from_accounts(
        self,
        accounts: list[Account],
        *,
        account_hint: str | None,
        currency: str,
        sender_domain: str | None = None,
    ) -> Account | None:
        """Pure in-memory matcher against preloaded user accounts (O(1) SQL for batches)."""
        if not accounts:
            return None

        hint_text = (account_hint or "").strip()
        hint_lower = hint_text.lower()
        domain_lower = (sender_domain or "").lower()

        # 1. Exact last-4 digits match (e.g. `[CARD_9012]` vs `9012` / `****9012`)
        digit_match = _CARD_DIGITS_RE.search(hint_text)
        if digit_match:
            last4 = digit_match.group(1)
            for acct in accounts:
                if acct.last4_masked and last4 in acct.last4_masked:
                    return acct

        # 2. Match account name or institution token in hint or sender domain
        search_blob = f"{hint_lower} {domain_lower}".strip()
        if search_blob:
            scored: list[tuple[int, Account]] = []
            for acct in accounts:
                score = 0
                name_low = acct.name.lower()
                inst_low = (acct.institution or "").lower()
                if name_low and name_low in search_blob:
                    score += 4
                if inst_low and inst_low in search_blob:
                    score += 3
                if hint_lower and (hint_lower in name_low or (inst_low and hint_lower in inst_low)):
                    score += 3
                if score > 0 and acct.currency.upper() == currency.upper():
                    score += 1
                if score > 0:
                    scored.append((score, acct))
            if scored:
                scored.sort(key=lambda pair: pair[0], reverse=True)
                return scored[0][1]

        return None

    async def match_account_from_hint(
        self,
        session: AsyncSession,
        *,
        account_hint: str | None,
        currency: str,
        sender_domain: str | None = None,
    ) -> Account | None:
        """Resolve an existing user account from `[CARD_9012]`, institution, or account name."""
        accounts = list((await session.execute(select(Account))).scalars().all())
        return self.match_account_from_accounts(
            accounts,
            account_hint=account_hint,
            currency=currency,
            sender_domain=sender_domain,
        )

    async def get_spending_breakdown(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        start_date: date,
        end_date: date,
        group_by: Literal["category", "merchant", "currency", "day"] = "category",
        currency_mode: Literal["base", "original"] = "base",
        include_trip_accounts: bool = False,
        exclude_non_expense: bool = True,
        period: Literal["current_cycle", "previous_cycle", "custom"] = "custom",
    ) -> SpendingBreakdownResult:
        """Aggregate spending in user's local timezone excluding transfers/adjustments/dups."""
        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user_row is None:
            raise ValueError(f"User not found: {user_id}")
        base_currency = user_row.base_currency.upper()
        tz = resolve_user_tz(user_row.timezone)

        cats = {c.id: c for c in (await session.execute(select(Category))).scalars().all()}
        trip_account_ids: set[uuid.UUID] = set()
        if not include_trip_accounts:
            accounts = list((await session.execute(select(Account))).scalars().all())
            trip_account_ids = {
                a.id
                for a in accounts
                if getattr(a, "usage_mode", "daily") == "occasional_trip"
            }

        start_dt, end_dt = local_day_bounds_utc(start_date, end_date, user_row.timezone)

        tx_rows = (
            (
                await session.execute(
                    select(Transaction).where(
                        Transaction.occurred_at >= start_dt,
                        Transaction.occurred_at <= end_dt,
                    )
                )
            )
            .scalars()
            .all()
        )

        total_gross_base = Decimal("0.0000")
        total_refunds_base = Decimal("0.0000")
        tx_count = 0
        excluded_transfers = 0
        excluded_duplicates = 0
        excluded_adjustments = 0
        excluded_trip = 0
        excluded_non_expense = 0

        # Group key: (key, label, currency)
        gross_map: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.0000"))
        refund_map: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.0000"))
        count_map: dict[tuple[str, str, str], int] = defaultdict(int)
        base_net_map: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.0000"))

        # Category-level Decimal totals (always populated for Donut + Accordion)
        cat_total_map: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        cat_count_map: dict[str, int] = defaultdict(int)
        cat_meta_map: dict[str, tuple[str, str, str]] = {}

        for tx in tx_rows:
            if tx.status == "merged_duplicate":
                excluded_duplicates += 1
                continue
            if tx.tx_type == "transfer":
                excluded_transfers += 1
                excluded_non_expense += 1
                continue
            if tx.tx_type == "adjustment":
                excluded_adjustments += 1
                excluded_non_expense += 1
                continue
            if not include_trip_accounts and tx.account_id in trip_account_ids:
                excluded_trip += 1
                continue

            cat = cats.get(tx.category_id) if tx.category_id else None
            cat_slug = cat.slug if cat else "other_expense"

            if exclude_non_expense:
                if tx.tx_type != "expense":
                    if tx.tx_type == "refund":
                        excluded_non_expense += 1
                    continue
                if cat_slug in NON_EXPENSE_CATEGORY_SLUGS:
                    excluded_non_expense += 1
                    continue
            else:
                if tx.tx_type not in ("expense", "refund"):
                    continue

            amt_base = quantize_money(Decimal(tx.amount_base))
            amt_display = (
                amt_base if currency_mode == "base" else quantize_money(Decimal(tx.amount_original))
            )
            display_ccy = base_currency if currency_mode == "base" else tx.currency_original.upper()

            if cat is not None:
                cat_meta_map[cat_slug] = (cat.name_vi, cat.name_en, cat.icon)
            elif cat_slug not in cat_meta_map:
                cat_meta_map[cat_slug] = ("Khác", "Other", "tag")

            if group_by == "category":
                g_key = cat_slug
                g_label = cat.name_en if cat else "Uncategorized"
            elif group_by == "merchant":
                merch = (tx.merchant_normalized or tx.merchant_raw_sanitized).strip()
                g_key = merch.lower()
                g_label = merch
            elif group_by == "currency":
                g_key = tx.currency_original.upper()
                g_label = tx.currency_original.upper()
            else:  # day (in user's local timezone!)
                occ_local = (
                    tx.occurred_at.replace(tzinfo=UTC)
                    if tx.occurred_at.tzinfo is None
                    else tx.occurred_at
                ).astimezone(tz)
                day_str = occ_local.date().isoformat()
                g_key = day_str
                g_label = day_str

            bucket_id = (g_key, g_label, display_ccy)
            count_map[bucket_id] += 1
            tx_count += 1
            cat_count_map[cat_slug] += 1

            if tx.tx_type == "expense":
                total_gross_base += amt_base
                gross_map[bucket_id] += amt_display
                base_net_map[bucket_id] += amt_base
                cat_total_map[cat_slug] += amt_base
            else:
                total_refunds_base += amt_base
                refund_map[bucket_id] += amt_display
                base_net_map[bucket_id] -= amt_base
                cat_total_map[cat_slug] -= amt_base

        total_gross_base = quantize_money(total_gross_base)
        total_refunds_base = quantize_money(total_refunds_base)
        total_net_base = quantize_money(total_gross_base - total_refunds_base)

        buckets: list[SpendingGroupBucket] = []
        for bucket_id, cnt in count_map.items():
            g_key, g_label, display_ccy = bucket_id
            gross_val = quantize_money(gross_map[bucket_id])
            refund_val = quantize_money(refund_map[bucket_id])
            net_val = quantize_money(gross_val - refund_val)
            if total_net_base > Decimal("0"):
                share = (base_net_map[bucket_id] * Decimal("100") / total_net_base).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                share = Decimal("0.00")
            buckets.append(
                SpendingGroupBucket(
                    key=g_key,
                    label=g_label,
                    currency=display_ccy,
                    gross_expense=gross_val,
                    refunds=refund_val,
                    net_spending=net_val,
                    transaction_count=cnt,
                    share_pct=share,
                )
            )

        buckets.sort(key=lambda b: b.net_spending, reverse=True)

        categories_out: list[CategoryBreakdownItem] = []
        for c_slug, c_total_raw in cat_total_map.items():
            c_total = quantize_money(c_total_raw)
            name_vi, name_en, icon = cat_meta_map.get(c_slug, ("Khác", "Other", "tag"))
            if total_net_base > Decimal("0"):
                c_share = (c_total * Decimal("100") / total_net_base).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                c_share = Decimal("0.00")
            categories_out.append(
                CategoryBreakdownItem(
                    category_slug=c_slug,
                    name_vi=name_vi,
                    name_en=name_en,
                    icon=icon,
                    total_base=c_total,
                    share_pct=c_share,
                    tx_count=cat_count_map[c_slug],
                )
            )
        categories_out.sort(key=lambda c: c.total_base, reverse=True)

        return SpendingBreakdownResult(
            user_id=user_id,
            period=period,
            start_date=start_date,
            end_date=end_date,
            cycle_start_date=start_date,
            cycle_end_date=end_date,
            group_by=group_by,
            currency_mode=currency_mode,
            base_currency=base_currency,
            total_spent_base=total_net_base,
            total_gross_expense_base=total_gross_base,
            total_refunds_base=total_refunds_base,
            total_net_spending_base=total_net_base,
            transaction_count=tx_count,
            excluded_transfers_count=excluded_transfers,
            excluded_duplicates_count=excluded_duplicates,
            excluded_adjustments_count=excluded_adjustments,
            excluded_trip_accounts_count=excluded_trip,
            excluded_non_expense_count=excluded_non_expense,
            buckets=buckets,
            categories=categories_out,
        )
