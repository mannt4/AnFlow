"""Copilot v2 Composable Deterministic Ledger Query Engine (`query_ledger`).

Replaces rigid `search_transactions` (500-row pre-filter cap, no totals) and expense-only
`get_spending_breakdown` with a single RLS-enforced, 0%-LLM-arithmetic analytical tool:
- Filters directly in PostgreSQL across the user's FULL ledger (zero 500-row pre-truncation).
- Supports ALL `tx_type`s (`expense`, `income`, `transfer`, `refund`, `adjustment`).
- Matches Dashboard accounting rules (`Asia/Tokyo` local day bounds, `occasional_trip` gating,
  `NON_EXPENSE_CATEGORY_SLUGS`, `status != 'merged_duplicate'`).
- Deduplicates paired `transfer_group_id` legs deterministically (`dedup_transfer_pairs=True`)
  so e-wallet top-ups imported from both Bank + Wallet statements are NEVER double-counted!
- Always returns exact Python `Decimal` totals, multi-currency subtotals, flexible `group_by`
  buckets, per-raw-merchant `matched_merchants_breakdown` (feeding `EntityEvidenceStrip`),
  sample items, and preformatted `formatted_hints` for `numeric_guard`.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections import defaultdict
from datetime import UTC, date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.agent.tools import TransactionSearchItem
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, Transaction, User
from app.ingestion.zengin import normalize_zengin_descriptor
from app.intelligence.brand_lexicon import (
    _CARD_BILLING_GUARD_RE,
    expand_brand_family,
    lookup_canonical_brand,
)
from app.intelligence.entity_resolver import fold_vi_ascii
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.service import (
    NON_EXPENSE_CATEGORY_SLUGS,
    local_day_bounds_utc,
    resolve_user_tz,
)

LedgerGroupBy = Literal[
    "none",
    "month",
    "week",
    "day",
    "day_of_week",
    "hour_block",
    "category",
    "canonical_brand",
    "merchant_raw",
    "account",
    "tx_type",
    "currency",
]
LedgerTxType = Literal["expense", "income", "transfer", "refund", "adjustment"]

_ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"JPY", "VND", "KRW"})
_TRANSFER_CATEGORY_SLUGS: frozenset[str] = frozenset(
    {"ewallet_topup", "card_repayment", "internal_transfer", "investment_savings"}
)
_INCOME_CATEGORY_SLUGS: frozenset[str] = frozenset({"salary", "freelance_bonus", "other_income"})
_REFUND_CATEGORY_SLUGS: frozenset[str] = frozenset({"refund_cashback"})
_P2P_CATEGORY_SLUGS: frozenset[str] = frozenset({"p2p_settlement"})

_WEEKDAY_BUCKETS: dict[int, tuple[str, str]] = {
    0: ("0_mon", "Monday"),
    1: ("1_tue", "Tuesday"),
    2: ("2_wed", "Wednesday"),
    3: ("3_thu", "Thursday"),
    4: ("4_fri", "Friday"),
    5: ("5_sat", "Saturday"),
    6: ("6_sun", "Sunday"),
}


def _hour_block_for_hour(hour: int) -> tuple[str, str]:
    if 5 <= hour <= 10:
        return ("0_morning", "Morning (05:00-10:59)")
    if 11 <= hour <= 14:
        return ("1_lunch", "Lunch (11:00-14:59)")
    if 15 <= hour <= 17:
        return ("2_afternoon", "Afternoon (15:00-17:59)")
    if 18 <= hour <= 22:
        return ("3_evening", "Evening (18:00-22:59)")
    return ("4_late_night", "Late Night (23:00-04:59)")


def _fmt_money(value: Decimal, currency: str) -> str:
    ccy = (currency or "JPY").upper()
    sign = "-" if value < 0 else ""
    av = abs(value)
    if ccy in _ZERO_DECIMAL_CURRENCIES:
        rounded = av.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.0f}"
    else:
        rounded = av.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.2f}"
    sym = {"JPY": "¥", "VND": "₫", "USD": "$", "EUR": "€", "KRW": "₩"}.get(ccy)
    return f"{sign}{sym}{num_str}" if sym else f"{sign}{num_str} {ccy}"


class LedgerQueryBucket(BaseModel):
    key: str
    label: str
    currency: str
    amount_base: Decimal
    amount_original: Decimal
    tx_count: int
    share_pct: Decimal
    amount_formatted: str


class MerchantSubtotal(BaseModel):
    """Per-raw-merchant exact subtotal used for transparent EntityEvidenceStrip disclosure."""

    merchant_raw: str
    canonical_brand: str | None = None
    tx_count: int
    subtotal_base: Decimal
    subtotal_original: Decimal
    currency: str
    subtotal_formatted: str


class LedgerQueryResult(BaseModel):
    """Complete deterministic analytical result from `query_ledger` (0% LLM arithmetic)."""

    user_id: uuid.UUID
    base_currency: str
    timezone: str
    start_date: str | None = None
    end_date: str | None = None
    tx_types_applied: list[str] = Field(default_factory=list)
    group_by: LedgerGroupBy = "none"
    currency_mode: Literal["base", "original"] = "base"
    total_count: int = 0
    total_amount_base: Decimal = Field(default=Decimal("0.0000"))
    total_amount_base_formatted: str = "¥0"
    total_by_currency: dict[str, Decimal] = Field(default_factory=dict)
    total_by_currency_formatted: dict[str, str] = Field(default_factory=dict)
    days_in_range: int | None = None
    daily_average_base: Decimal | None = None
    daily_average_formatted: str | None = None
    avg_per_tx_base: Decimal = Field(default=Decimal("0.0000"))
    avg_per_tx_formatted: str = "¥0"
    deduped_transfer_pairs_count: int = 0
    excluded_trip_accounts_count: int = 0
    buckets: list[LedgerQueryBucket] = Field(default_factory=list)
    matched_merchants_breakdown: list[MerchantSubtotal] = Field(default_factory=list)
    sample_items: list[TransactionSearchItem] = Field(default_factory=list)
    formatted_hints: dict[str, Any] = Field(default_factory=dict)
    diagnostic_hint: str | None = None


def _infer_effective_tx_types(
    explicit_tx_types: list[str] | None,
    category_slugs: list[str] | None,
) -> list[str]:
    """Infer sensible tx_types when caller passes categories without explicit tx_types."""
    if explicit_tx_types:
        cleaned = [
            t.strip().lower()
            for t in explicit_tx_types
            if t and t.strip().lower() in ("expense", "income", "transfer", "refund", "adjustment")
        ]
        if cleaned:
            return list(dict.fromkeys(cleaned))

    if category_slugs:
        inferred: list[str] = []
        for raw_s in category_slugs:
            s = raw_s.strip().lower()
            if s in _P2P_CATEGORY_SLUGS:
                inferred.extend(["transfer", "refund"])
            elif s in _TRANSFER_CATEGORY_SLUGS:
                inferred.append("transfer")
            elif s in _INCOME_CATEGORY_SLUGS:
                inferred.append("income")
            elif s in _REFUND_CATEGORY_SLUGS:
                inferred.append("refund")
            elif s == "balance_adjustment":
                inferred.append("adjustment")
            else:
                inferred.append("expense")
        if inferred:
            return list(dict.fromkeys(inferred))

    return ["expense"]


class DeterministicLedgerQueryTool:
    """Unified, composable, 0%-LLM-arithmetic ledger query tool under PostgreSQL RLS."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        fx_service: FxService | None = None,
    ) -> None:
        self._db = db or get_db_manager()
        self._fx = fx_service or FxService()

    async def query_ledger(
        self,
        *,
        user_id: uuid.UUID,
        start_date: date | None = None,
        end_date: date | None = None,
        tx_types: list[str] | None = None,
        canonical_brands: list[str] | None = None,
        merchant_raw_in: list[str] | None = None,
        merchant_contains: str | None = None,
        merchant_or_account: str | None = None,
        category_slugs: list[str] | None = None,
        account_names_or_ids: list[str] | None = None,
        currency: str | None = None,
        min_amount: Decimal | None = None,
        max_amount: Decimal | None = None,
        include_trip_accounts: bool | None = None,
        dedup_transfer_pairs: bool = True,
        group_by: LedgerGroupBy = "none",
        currency_mode: Literal["base", "original"] = "base",
        include_sample_items: int = 10,
        as_of_date: date | None = None,
    ) -> LedgerQueryResult:
        """Execute parameterized RLS query & aggregate strictly in Python `Decimal`."""
        eff_tx_types = _infer_effective_tx_types(tx_types, category_slugs)
        clean_cats = [c.strip().lower() for c in (category_slugs or []) if c and c.strip()]
        clean_raw_in = [m.strip() for m in (merchant_raw_in or []) if m and m.strip()]
        clean_brands: list[str] = []
        for b in canonical_brands or []:
            if b and b.strip():
                for fam_b in expand_brand_family(b.strip()):
                    low_fb = fam_b.lower()
                    if low_fb not in clean_brands:
                        clean_brands.append(low_fb)
        clean_accts = [a.strip().lower() for a in (account_names_or_ids or []) if a and a.strip()]
        clean_ccy = currency.strip().upper() if currency and currency.strip() else None
        clean_contains = (merchant_contains or "").strip()
        clean_m_or_a = (merchant_or_account or "").strip()
        capped_samples = max(0, min(30, int(include_sample_items)))

        async with self._db.readonly_tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise ValueError(f"User not found: {user_id}")
            tz_name = user_row.timezone or "Asia/Tokyo"
            tz = resolve_user_tz(tz_name)
            base_currency = user_row.base_currency.upper()

            cats_list = list((await session.execute(select(Category))).scalars().all())
            cat_by_id = {c.id: c for c in cats_list}
            cat_by_slug = {c.slug.lower(): c for c in cats_list}
            accts_list = list(
                (await session.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            acct_by_id = {a.id: a for a in accts_list}

            # Resolve explicit account filter IDs (and detect if a trip account was explicitly
            # requested)
            explicit_acct_ids: set[uuid.UUID] = set()
            explicitly_requested_trip = False
            if clean_accts:
                for a in accts_list:
                    a_id_str = str(a.id).lower()
                    a_name_low = a.name.lower()
                    a_inst_low = (a.institution or "").lower()
                    if any(
                        tok == a_id_str or tok in a_name_low or (a_inst_low and tok in a_inst_low)
                        for tok in clean_accts
                    ):
                        explicit_acct_ids.add(a.id)
                        if getattr(a, "usage_mode", "daily") == "occasional_trip":
                            explicitly_requested_trip = True

            # Determine trip account inclusion (mirrors Dashboard default unless explicitly asked)
            if include_trip_accounts is not None:
                eff_include_trip = bool(include_trip_accounts)
            else:
                eff_include_trip = explicitly_requested_trip or bool(
                    clean_ccy and clean_ccy != base_currency
                )

            trip_account_ids = {
                a.id for a in accts_list if getattr(a, "usage_mode", "daily") == "occasional_trip"
            }

            # Build full-ledger SQL WHERE clause (NO arbitrary 500-row pre-filter truncation!)
            stmt = select(Transaction).where(
                Transaction.status != "merged_duplicate",
                Transaction.tx_type.in_(eff_tx_types),
            )
            if start_date is not None:
                start_utc, _ = local_day_bounds_utc(start_date, start_date, tz_name)
                stmt = stmt.where(Transaction.occurred_at >= start_utc)
            if end_date is not None:
                _, end_utc = local_day_bounds_utc(end_date, end_date, tz_name)
                stmt = stmt.where(Transaction.occurred_at <= end_utc)
            if clean_ccy:
                stmt = stmt.where(Transaction.currency_original == clean_ccy)
            if clean_cats:
                cat_ids = [cat_by_slug[s].id for s in clean_cats if s in cat_by_slug]
                if not cat_ids:
                    # Requested non-existent category -> empty result immediately
                    return LedgerQueryResult(
                        user_id=user_id,
                        base_currency=base_currency,
                        timezone=tz_name,
                        start_date=start_date.isoformat() if start_date else None,
                        end_date=end_date.isoformat() if end_date else None,
                        tx_types_applied=eff_tx_types,
                        group_by=group_by,
                        currency_mode=currency_mode,
                        total_amount_base_formatted=_fmt_money(Decimal("0"), base_currency),
                        diagnostic_hint=f"No matching category found for slugs={clean_cats}.",
                    )
                stmt = stmt.where(Transaction.category_id.in_(cat_ids))
            if clean_raw_in and not clean_brands:
                stmt = stmt.where(
                    or_(
                        Transaction.merchant_raw_sanitized.in_(clean_raw_in),
                        Transaction.merchant_normalized.in_(clean_raw_in),
                    )
                )
            if clean_accts and not clean_m_or_a:
                if not explicit_acct_ids:
                    return LedgerQueryResult(
                        user_id=user_id,
                        base_currency=base_currency,
                        timezone=tz_name,
                        start_date=start_date.isoformat() if start_date else None,
                        end_date=end_date.isoformat() if end_date else None,
                        tx_types_applied=eff_tx_types,
                        group_by=group_by,
                        currency_mode=currency_mode,
                        total_amount_base_formatted=_fmt_money(Decimal("0"), base_currency),
                        diagnostic_hint=f"No user account matched {account_names_or_ids}.",
                    )
                stmt = stmt.where(Transaction.account_id.in_(explicit_acct_ids))

            rows = list(
                (await session.execute(stmt.order_by(Transaction.occurred_at.desc())))
                .scalars()
                .all()
            )

        # In-memory exact filtering for canonical_brand live fallback, NFKC/Zengin substring,
        # merchant_or_account, non-expense category guard, trip-account exclusion & transfer dedup
        exclude_non_exp_cats = eff_tx_types == ["expense"] and not any(
            c in NON_EXPENSE_CATEGORY_SLUGS for c in clean_cats
        )
        m_or_a_fold = fold_vi_ascii(clean_m_or_a) if clean_m_or_a else ""
        contains_fold = fold_vi_ascii(clean_contains) if clean_contains else ""
        contains_nfkc = (
            unicodedata.normalize("NFKC", clean_contains).lower() if clean_contains else ""
        )
        raw_in_set = set(clean_raw_in)

        filtered: list[Transaction] = []
        excluded_trip_cnt = 0

        for tx in rows:
            if not eff_include_trip and tx.account_id in trip_account_ids:
                excluded_trip_cnt += 1
                continue

            cat = cat_by_id.get(tx.category_id) if tx.category_id else None
            c_slug = cat.slug if cat else "other_expense"
            if exclude_non_exp_cats and c_slug in NON_EXPENSE_CATEGORY_SLUGS:
                continue

            amt_orig = quantize_money(Decimal(tx.amount_original))
            amt_base = quantize_money(Decimal(tx.amount_base))
            if min_amount is not None and amt_orig < min_amount and amt_base < min_amount:
                continue
            if max_amount is not None and amt_orig > max_amount and amt_base > max_amount:
                continue

            acct = acct_by_id.get(tx.account_id) if tx.account_id else None

            # Canonical brand + merchant_raw_in filter
            if clean_brands or raw_in_set:
                matched_entity = False
                if raw_in_set and (
                    tx.merchant_raw_sanitized in raw_in_set
                    or (tx.merchant_normalized and tx.merchant_normalized in raw_in_set)
                ):
                    matched_entity = True
                if not matched_entity and clean_brands:
                    eff_brand = tx.canonical_brand
                    if not eff_brand:
                        lex = lookup_canonical_brand(
                            tx.merchant_raw_sanitized,
                            currency=tx.currency_original,
                            tx_type=tx.tx_type,
                        )
                        eff_brand = lex.canonical_brand if lex else None
                    if eff_brand and eff_brand.lower() in clean_brands:
                        matched_entity = True
                if not matched_entity:
                    continue

            # merchant_contains (NFKC + Zengin + Vietnamese accent-insensitive)
            if contains_fold:
                z = normalize_zengin_descriptor(tx.merchant_raw_sanitized)
                hay_nfkc = " ".join(
                    [
                        unicodedata.normalize("NFKC", tx.merchant_raw_sanitized).lower(),
                        unicodedata.normalize("NFKC", tx.merchant_normalized or "").lower(),
                        unicodedata.normalize("NFKC", tx.canonical_brand or "").lower(),
                        z.normalized_for_matching.lower(),
                    ]
                )
                hay_fold = fold_vi_ascii(hay_nfkc)
                if contains_nfkc not in hay_nfkc and contains_fold not in hay_fold:
                    continue

            # merchant_or_account OR-filter (ideal for PayPay top-up queries across MUFG & PayPay)
            if m_or_a_fold:
                # Guard: never merge credit-card repayments (e.g. `PayPay Card`, `AEON Card`)
                # into e-wallet/retail brand queries like `merchant_or_account="PayPay"` unless
                # the caller explicitly asks for card repayments!
                query_mentions_card = bool(
                    _CARD_BILLING_GUARD_RE.search(clean_m_or_a) or "card_repayment" in clean_cats
                )
                if not query_mentions_card:
                    row_brand = tx.canonical_brand
                    if not row_brand:
                        lex_m = lookup_canonical_brand(
                            tx.merchant_raw_sanitized,
                            currency=tx.currency_original,
                            tx_type=tx.tx_type,
                        )
                        row_brand = lex_m.canonical_brand if lex_m else None
                    if c_slug == "card_repayment" or (
                        row_brand and _CARD_BILLING_GUARD_RE.search(row_brand)
                    ):
                        continue

                z = normalize_zengin_descriptor(tx.merchant_raw_sanitized)
                hay_all = fold_vi_ascii(
                    " ".join(
                        [
                            tx.merchant_raw_sanitized,
                            tx.merchant_normalized or "",
                            tx.canonical_brand or "",
                            z.normalized_for_matching,
                            acct.name if acct else "",
                            (acct.institution or "") if acct else "",
                        ]
                    )
                )
                if m_or_a_fold not in hay_all:
                    continue

            filtered.append(tx)

        # Deterministic Transfer-Pair Deduplication (prevents double-counting paired PayPay
        # top-ups!)
        # Pass 1: Explicit `transfer_group_id` pairs.
        # Pass 2: Unlinked (`transfer_group_id IS NULL`) cross-account transfer pairs sharing exact
        #         `(amount_original, currency_original)` on distinct accounts within 48h with a
        #         positive semantic link (same brand, cross-account text ref, or complementary
        #         transfer category) and NO conflicting canonical brand.
        deduped_pairs_cnt = 0
        final_rows: list[Transaction] = []
        if dedup_transfer_pairs and "transfer" in eff_tx_types:
            seen_transfer_groups: set[uuid.UUID] = set()

            # Deterministic preference order: bank/card leg first, then stable UUID
            def _leg_rank(t: Transaction) -> tuple[int, str]:
                a = acct_by_id.get(t.account_id) if t.account_id else None
                a_type = a.account_type if a else ""
                pref = 0 if a_type in ("bank", "credit_card") else 1
                return (pref, str(t.id))

            def _to_utc(dt: Any) -> Any:
                return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

            ordered_for_dedup = sorted(filtered, key=_leg_rank)
            pass1_kept: list[Transaction] = []
            for tx in ordered_for_dedup:
                if tx.tx_type == "transfer" and tx.transfer_group_id is not None:
                    if tx.transfer_group_id in seen_transfer_groups:
                        deduped_pairs_cnt += 1
                        continue
                    seen_transfer_groups.add(tx.transfer_group_id)
                pass1_kept.append(tx)

            # Pass 2: Greedy 1-to-1 cross-account dedup for unlinked transfer legs
            # Strictly exempt P2P settlements so distinct friend splits are never collapsed.
            unlinked_transfers = [
                tx
                for tx in pass1_kept
                if tx.tx_type == "transfer"
                and tx.transfer_group_id is None
                and tx.account_id is not None
                and (
                    (
                        cat_by_id[tx.category_id].slug
                        if tx.category_id and tx.category_id in cat_by_id
                        else ""
                    )
                    != "p2p_settlement"
                )
            ]
            dropped_unlinked_ids: set[uuid.UUID] = set()
            if len(unlinked_transfers) >= 2:
                # Precompute lightweight metadata per unlinked transfer leg
                leg_meta: dict[uuid.UUID, dict[str, Any]] = {}
                by_amt_ccy: dict[tuple[Decimal, str], list[Transaction]] = defaultdict(list)
                for tx in unlinked_transfers:
                    amt_key = quantize_money(Decimal(tx.amount_original))
                    ccy_key = tx.currency_original.upper()
                    by_amt_ccy[(amt_key, ccy_key)].append(tx)

                    acct = acct_by_id.get(tx.account_id) if tx.account_id else None
                    cat = cat_by_id.get(tx.category_id) if tx.category_id else None
                    c_slug = cat.slug if cat else ""
                    eff_brand = tx.canonical_brand
                    if not eff_brand:
                        lex = lookup_canonical_brand(
                            tx.merchant_raw_sanitized, currency=ccy_key, tx_type=tx.tx_type
                        )
                        eff_brand = lex.canonical_brand if lex else None
                    z = normalize_zengin_descriptor(tx.merchant_raw_sanitized)
                    desc_blob = fold_vi_ascii(
                        " ".join(
                            [
                                tx.merchant_raw_sanitized,
                                tx.merchant_normalized or "",
                                eff_brand or "",
                                z.normalized_for_matching,
                                getattr(tx, "note", None) or "",
                            ]
                        )
                    )
                    acct_tokens = [
                        tok
                        for tok in (
                            fold_vi_ascii(acct.name) if acct and acct.name else "",
                            fold_vi_ascii(acct.institution) if acct and acct.institution else "",
                        )
                        if len(tok) >= 3
                    ]
                    leg_meta[tx.id] = {
                        "utc": _to_utc(tx.occurred_at),
                        "acct_id": tx.account_id,
                        "acct_type": acct.account_type if acct else "",
                        "cat_slug": c_slug,
                        "brand_low": eff_brand.lower() if eff_brand else "",
                        "desc_blob": desc_blob,
                        "acct_tokens": acct_tokens,
                        "rank": _leg_rank(tx),
                    }

                # Collect all valid cross-account candidate pairs, sorted by closest timestamp
                candidate_pairs: list[
                    tuple[float, tuple[int, str], tuple[int, str], uuid.UUID, uuid.UUID]
                ] = []
                for group_txs in by_amt_ccy.values():
                    if len(group_txs) < 2:
                        continue
                    for i in range(len(group_txs)):
                        tx_a = group_txs[i]
                        ma = leg_meta[tx_a.id]
                        for j in range(i + 1, len(group_txs)):
                            tx_b = group_txs[j]
                            mb = leg_meta[tx_b.id]
                            if ma["acct_id"] == mb["acct_id"]:
                                continue
                            diff_sec = abs((ma["utc"] - mb["utc"]).total_seconds())
                            if diff_sec > 48 * 3600:
                                continue
                            # Hard reject if both have distinct known canonical brands (e.g. PayPay
                            # vs Suica)
                            if (
                                ma["brand_low"]
                                and mb["brand_low"]
                                and ma["brand_low"] != mb["brand_low"]
                            ):
                                continue

                            same_brand = bool(
                                ma["brand_low"] and ma["brand_low"] == mb["brand_low"]
                            )
                            cross_ref = any(t in ma["desc_blob"] for t in mb["acct_tokens"]) or any(
                                t in mb["desc_blob"] for t in ma["acct_tokens"]
                            )
                            same_transfer_cat = bool(
                                ma["cat_slug"]
                                and ma["cat_slug"] == mb["cat_slug"]
                                and ma["cat_slug"] in _TRANSFER_CATEGORY_SLUGS
                            )
                            complementary_types = (
                                ma["acct_type"] != mb["acct_type"]
                                or ma["cat_slug"] == "internal_transfer"
                            )
                            if not (
                                same_brand
                                or cross_ref
                                or (same_transfer_cat and complementary_types)
                            ):
                                continue

                            # Keep the leg with better rank (bank/card preferred over e-wallet)
                            if ma["rank"] <= mb["rank"]:
                                keep_id, drop_id = tx_a.id, tx_b.id
                                keep_r, drop_r = ma["rank"], mb["rank"]
                            else:
                                keep_id, drop_id = tx_b.id, tx_a.id
                                keep_r, drop_r = mb["rank"], ma["rank"]
                            candidate_pairs.append((diff_sec, keep_r, drop_r, keep_id, drop_id))

                candidate_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
                paired_ids: set[uuid.UUID] = set()
                for _diff_sec, _kr, _dr, keep_id, drop_id in candidate_pairs:
                    if keep_id in paired_ids or drop_id in paired_ids:
                        continue
                    paired_ids.add(keep_id)
                    paired_ids.add(drop_id)
                    dropped_unlinked_ids.add(drop_id)
                    deduped_pairs_cnt += 1

            kept_ids = {tx.id for tx in pass1_kept if tx.id not in dropped_unlinked_ids}
            final_rows = [tx for tx in filtered if tx.id in kept_ids]
        else:
            final_rows = filtered

        # Exact Python Decimal aggregation
        total_base = Decimal("0.0000")
        by_ccy: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        # group bucket key: (key, label, currency)
        b_base: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.0000"))
        b_orig: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal("0.0000"))
        b_cnt: dict[tuple[str, str, str], int] = defaultdict(int)

        # per-raw-merchant evidence breakdown
        m_base: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        m_orig: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        m_cnt: dict[str, int] = defaultdict(int)
        m_ccy: dict[str, str] = {}
        m_brand: dict[str, str | None] = {}

        sample_items: list[TransactionSearchItem] = []

        for tx in final_rows:
            amt_orig = quantize_money(Decimal(tx.amount_original))
            amt_base = quantize_money(Decimal(tx.amount_base))
            ccy_orig = tx.currency_original.upper()
            total_base += amt_base
            by_ccy[ccy_orig] += amt_orig

            occ_utc = (
                tx.occurred_at.replace(tzinfo=UTC)
                if tx.occurred_at.tzinfo is None
                else tx.occurred_at
            )
            occ_local = occ_utc.astimezone(tz)
            local_d = occ_local.date()

            cat = cat_by_id.get(tx.category_id) if tx.category_id else None
            c_slug = cat.slug if cat else "other_expense"
            acct = acct_by_id.get(tx.account_id) if tx.account_id else None
            eff_brand = tx.canonical_brand
            if not eff_brand:
                lex = lookup_canonical_brand(
                    tx.merchant_raw_sanitized, currency=ccy_orig, tx_type=tx.tx_type
                )
                eff_brand = lex.canonical_brand if lex else None

            # Per-raw-merchant breakdown
            m_raw = tx.merchant_raw_sanitized
            m_base[m_raw] += amt_base
            m_orig[m_raw] += amt_orig
            m_cnt[m_raw] += 1
            m_ccy.setdefault(m_raw, ccy_orig)
            if eff_brand and not m_brand.get(m_raw):
                m_brand[m_raw] = eff_brand

            # Group bucket
            if group_by != "none":
                disp_ccy = base_currency if currency_mode == "base" else ccy_orig
                if group_by == "month":
                    g_key = f"{local_d.year:04d}-{local_d.month:02d}"
                    g_label = g_key
                elif group_by == "week":
                    wk_start = local_d - timedelta(days=local_d.weekday())
                    g_key = wk_start.isoformat()
                    g_label = f"Week of {g_key}"
                elif group_by == "day":
                    g_key = local_d.isoformat()
                    g_label = g_key
                elif group_by == "day_of_week":
                    g_key, g_label = _WEEKDAY_BUCKETS[local_d.weekday()]
                elif group_by == "hour_block":
                    g_key, g_label = _hour_block_for_hour(occ_local.hour)
                elif group_by == "category":
                    g_key = c_slug
                    g_label = cat.name_en if cat else "Other"
                elif group_by == "canonical_brand":
                    g_label = eff_brand or tx.merchant_normalized or m_raw
                    g_key = g_label.lower()
                elif group_by == "merchant_raw":
                    g_key = m_raw
                    g_label = m_raw
                elif group_by == "account":
                    g_label = acct.name if acct else "Unassigned"
                    g_key = str(acct.id) if acct else "unassigned"
                elif group_by == "tx_type":
                    g_key = tx.tx_type
                    g_label = tx.tx_type
                else:  # currency
                    g_key = ccy_orig
                    g_label = ccy_orig
                    disp_ccy = ccy_orig

                b_tuple = (g_key, g_label, disp_ccy)
                b_base[b_tuple] += amt_base
                b_orig[b_tuple] += amt_orig
                b_cnt[b_tuple] += 1

            if len(sample_items) < capped_samples:
                sample_items.append(
                    TransactionSearchItem(
                        id=tx.id,
                        occurred_at=occ_local.isoformat(),
                        occurred_date=local_d.isoformat(),
                        merchant=tx.merchant_normalized or m_raw,
                        merchant_normalized=tx.merchant_normalized,
                        category_slug=c_slug,
                        category_label_vi=cat.name_vi if cat else None,
                        category_label_en=cat.name_en if cat else None,
                        tx_type=tx.tx_type,
                        amount_original=amt_orig,
                        currency_original=ccy_orig,
                        amount_base=amt_base,
                        account_id=tx.account_id,
                        account_name=acct.name if acct else None,
                        account_usage_mode=getattr(acct, "usage_mode", "daily")
                        if acct
                        else "daily",
                        source_channel=tx.source_channel,
                        status=tx.status,
                    )
                )

        total_base = quantize_money(total_base)
        total_by_ccy_q = {k: quantize_money(v) for k, v in sorted(by_ccy.items())}
        total_by_ccy_fmt = {k: _fmt_money(v, k) for k, v in total_by_ccy_q.items()}

        buckets: list[LedgerQueryBucket] = []
        for (g_key, g_label, disp_ccy), b_val in b_base.items():
            b_val_q = quantize_money(b_val)
            o_val_q = quantize_money(b_orig[(g_key, g_label, disp_ccy)])
            disp_amt = b_val_q if (currency_mode == "base" and group_by != "currency") else o_val_q
            share = (
                ((b_val_q * Decimal("100")) / total_base).quantize(
                    Decimal("0.1"), rounding=ROUND_HALF_UP
                )
                if total_base > Decimal("0")
                else Decimal("0.0")
            )
            buckets.append(
                LedgerQueryBucket(
                    key=g_key,
                    label=g_label,
                    currency=disp_ccy,
                    amount_base=b_val_q,
                    amount_original=o_val_q,
                    tx_count=b_cnt[(g_key, g_label, disp_ccy)],
                    share_pct=share,
                    amount_formatted=_fmt_money(disp_amt, disp_ccy),
                )
            )
        if group_by in ("month", "week", "day", "day_of_week", "hour_block"):
            buckets.sort(key=lambda b: b.key)
        else:
            buckets.sort(key=lambda b: b.amount_base, reverse=True)

        merchant_breakdown: list[MerchantSubtotal] = []
        for m_raw, sub_b in m_base.items():
            sub_b_q = quantize_money(sub_b)
            sub_o_q = quantize_money(m_orig[m_raw])
            ccy_m = m_ccy[m_raw]
            disp_val = sub_b_q if currency_mode == "base" else sub_o_q
            disp_c = base_currency if currency_mode == "base" else ccy_m
            merchant_breakdown.append(
                MerchantSubtotal(
                    merchant_raw=m_raw,
                    canonical_brand=m_brand.get(m_raw),
                    tx_count=m_cnt[m_raw],
                    subtotal_base=sub_b_q,
                    subtotal_original=sub_o_q,
                    currency=ccy_m,
                    subtotal_formatted=_fmt_money(disp_val, disp_c),
                )
            )
        merchant_breakdown.sort(key=lambda x: x.subtotal_base, reverse=True)

        diag_hint: str | None = None
        if not final_rows:
            hints = ["0 matching rows found."]
            if excluded_trip_cnt > 0:
                hints.append(
                    f"{excluded_trip_cnt} row(s) were excluded from occasional_trip accounts; "
                    "pass include_trip_accounts=true if the user asked about travel/Vietnam "
                    "accounts."
                )
            if eff_tx_types == ["expense"]:
                hints.append(
                    "Only tx_type='expense' was queried; check resolve_entities or pass "
                    "tx_types=['transfer','income','refund'] if this might be a wallet top-up, "
                    "transfer, income, or refund."
                )
            elif eff_tx_types == ["transfer"]:
                hints.append(
                    "Only tx_type='transfer' was queried; remittances, rent, or bank transfers "
                    "(e.g. 'chuyển tiền', '振込', DCOM) are often recorded as tx_type='expense' — "
                    "retry with tx_types=['expense','transfer'] or check resolve_entities without "
                    "tx_types."
                )
            diag_hint = " ".join(hints)

        # Compute deterministic single-period derived metrics (0% LLM arithmetic)
        days_in_range: int | None = None
        if start_date is not None and end_date is not None and end_date >= start_date:
            eff_end = (
                min(end_date, as_of_date)
                if as_of_date is not None and start_date <= as_of_date < end_date
                else end_date
            )
            days_in_range = (eff_end - start_date).days + 1
        elif (
            start_date is not None
            and end_date is None
            and as_of_date is not None
            and as_of_date >= start_date
        ):
            days_in_range = (as_of_date - start_date).days + 1

        daily_avg_base: Decimal | None = None
        daily_avg_fmt: str | None = None
        if days_in_range is not None and days_in_range > 0:
            daily_avg_base = quantize_money(total_base / Decimal(days_in_range))
            daily_avg_fmt = _fmt_money(daily_avg_base, base_currency)

        avg_per_tx_base = (
            quantize_money(total_base / Decimal(len(final_rows)))
            if final_rows
            else Decimal("0.0000")
        )
        avg_per_tx_fmt = _fmt_money(avg_per_tx_base, base_currency)
        peak_bucket = max(buckets, key=lambda b: b.amount_base) if buckets else None

        formatted_hints: dict[str, Any] = {
            "total_amount_base_fmt": _fmt_money(total_base, base_currency),
            "total_count": len(final_rows),
            "total_by_currency_fmt": total_by_ccy_fmt,
            "avg_per_tx_fmt": avg_per_tx_fmt,
            **(
                {
                    "days_in_range": days_in_range,
                    "daily_average_fmt": daily_avg_fmt,
                }
                if days_in_range is not None and daily_avg_fmt is not None
                else {}
            ),
            **(
                {
                    "peak_bucket": {
                        "label": peak_bucket.label,
                        "amount_fmt": peak_bucket.amount_formatted,
                        "tx_count": peak_bucket.tx_count,
                        "share_pct": f"{peak_bucket.share_pct}%",
                    }
                }
                if peak_bucket is not None
                else {}
            ),
            "buckets_fmt": [
                {
                    "label": b.label,
                    "amount_fmt": b.amount_formatted,
                    "tx_count": b.tx_count,
                    "share_pct": f"{b.share_pct}%",
                }
                for b in buckets[:15]
            ],
            "merchants_fmt": [
                {
                    "merchant_raw": m.merchant_raw,
                    "canonical_brand": m.canonical_brand,
                    "tx_count": m.tx_count,
                    "subtotal_fmt": m.subtotal_formatted,
                }
                for m in merchant_breakdown[:12]
            ],
        }

        return LedgerQueryResult(
            user_id=user_id,
            base_currency=base_currency,
            timezone=tz_name,
            start_date=start_date.isoformat() if start_date else None,
            end_date=end_date.isoformat() if end_date else None,
            tx_types_applied=eff_tx_types,
            group_by=group_by,
            currency_mode=currency_mode,
            total_count=len(final_rows),
            total_amount_base=total_base,
            total_amount_base_formatted=_fmt_money(total_base, base_currency),
            total_by_currency=total_by_ccy_q,
            total_by_currency_formatted=total_by_ccy_fmt,
            days_in_range=days_in_range,
            daily_average_base=daily_avg_base,
            daily_average_formatted=daily_avg_fmt,
            avg_per_tx_base=avg_per_tx_base,
            avg_per_tx_formatted=avg_per_tx_fmt,
            deduped_transfer_pairs_count=deduped_pairs_cnt,
            excluded_trip_accounts_count=excluded_trip_cnt,
            buckets=buckets[:50],
            matched_merchants_breakdown=merchant_breakdown[:30],
            sample_items=sample_items,
            formatted_hints=formatted_hints,
            diagnostic_hint=diag_hint,
        )
