"""Phase 2: Unified Staging Intelligence (`SemanticResolutionPipeline`).

Implements ADR-001 Stage 3 (RESOLUTION_MODE=hybrid locked by Phase 0 Live Bake-Off):
- Runs ONCE during `Propose` and freezes `ResolvedStagedTransaction` rows for `Confirm`
  (0.0% Preview-vs-Confirm drift, zero LLM calls at Confirm time).
- 3-Layer Cost-Ordered Resolution:
  1. Tier 0a ($0, highest authority): `clarification_locked`, explicit `user_rules`
     (category + tx_type), `pgvector` `category_memory` (1 batch embedding call), and
     dynamic `user_accounts` cross-reference.
  2. Tier 0b ($0, active in `hybrid` mode): high-precision core 2-axis guardrails
     (known cards, NISA/securities, tracked wallets, untracked IC transit -> transport,
     public utilities/taxes -> never card_repayment, salary/interest/cashback, and
     high-confidence retail brand lexicon on POS/card_debit rails).
  3. Tier 1 (Batched LLM Semantic Classifier, 15-20 unique descriptors/call): invoked for
     unseen banks/cards/wallets/investments and unfamiliar merchants, returning BOTH
     `semantic_role` and `category_slug` + calibrated `confidence`.
- Tier 2 Post-Guardrails & Already-in-Ledger Dedup Preview ($0):
  - Never overrides `user_rules` or flips `salary` to `p2p_settlement`.
  - Flags ambiguous transfer-vs-expense items (`needs_role_review`) for 1-tap Role-Flip on UI.
  - Matches existing RLS-scoped `transactions` (1-to-1 matching so duplicate-amount genuine
    purchases on the same day are preserved) to compute `already_in_ledger_count`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, cast

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import (
    Account,
    Category,
    CategoryMemory,
    MerchantEntityMemory,
    Transaction,
    User,
    UserRule,
)
from app.ingestion.schemas import ExtractedTransactionItem, TxType
from app.ingestion.tabular import _BANK_INTEREST_RE, _CARD_CASHBACK_RE
from app.ingestion.zengin import normalize_zengin_descriptor
from app.intelligence.brand_lexicon import lookup_brand_lexicon, lookup_canonical_brand
from app.intelligence.entity_resolver import normalize_entity_key
from app.intelligence.memory import (
    _UNIVERSAL_CHAIN_SLUGS,
    ActiveLearningCategorizer,
    _rule_matches,
    normalize_merchant_key,
)
from app.intelligence.resolution import (
    _SALARY_GUARD_RE,
    _merchant_similarity,
    classify_rail_and_counterparty,
    resolve_single_leg_semantics,
)
from app.ledger.fx_service import FxQuote, FxService, quantize_money
from app.ledger.safe_to_spend import SafeToSpendCalculator
from app.ledger.service import LedgerService, resolve_user_tz, user_today
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import BYOKConfig, ModelTier

SemanticRole = Literal[
    "true_expense",
    "card_repayment",
    "ewallet_topup",
    "investment_savings",
    "internal_transfer",
    "remittance",
    "p2p_settlement",
    "income",
    "refund",
]

ResolutionTier = Literal[
    "user_rule",
    "pgvector_memory",
    "tier0_guardrail",
    "tier0_brand_lexicon",
    "llm_semantic_batch",
    "fallback",
]

NON_EXPENSE_CATEGORY_SLUGS: frozenset[str] = frozenset(
    {
        "internal_transfer",
        "card_repayment",
        "ewallet_topup",
        "investment_savings",
        "p2p_settlement",
    }
)

_QUICK_CATEGORY_CHOICES: tuple[str, ...] = (
    "food_dining",
    "groceries",
    "convenience_store",
    "shopping",
    "transport",
    "health_medical",
    "entertainment",
    "utilities",
    "other_expense",
)

# Strictly domain-general financial accounting prompt (ZERO unseen bank/card brand hardcoding)
_SEMANTIC_BATCH_SYSTEM_PROMPT = """\
You are AnFlow's financial transaction semantic role & category classifier for cross-border
Japan (JPY), Vietnam (VND), and international personal finance statements.

Given a JSON list of sanitized transaction descriptor groups AND the user's tracked accounts,
classify EACH group's `semantic_role` and `category_slug` using general accounting principles.

SEMANTIC ROLE DEFINITIONS:
1. `card_repayment` (NOT a real expense — prevents double-counting):
   - Bank direct debit or transfer paying off a credit card issuer / card finance bill.
   - CRITICAL GUARD: Utilities, telecom/internet billing affiliates, rent/housing management,
     rent guarantors, insurance, and gym direct debits are ALL `true_expense`,
     NEVER `card_repayment`.
2. `investment_savings` (NOT a real expense — wealth allocation):
   - Outflow into a brokerage/securities firm, robo-advisor, mutual fund, stock account,
     term deposit / fixed savings, foreign-currency deposit transfer, or goal savings pocket.
3. `ewallet_topup` (NOT a real expense ONLY when the target wallet is tracked):
   - Loading/charging an e-wallet or multi-currency balance listed in `user_tracked_accounts`
     (`account_type == 'e_wallet'`), OR an incoming `Top-Up` credit on an e-wallet itself.
   - CRITICAL GUARD: Topping up an UNTRACKED transit IC card (NOT in `user_tracked_accounts`)
     MUST be classified as `true_expense` (`transport`) so transit spending is counted.
   - CRITICAL GUARD: Contactless POS retail payments via mobile/card tap at a store are
     `true_expense`, NEVER `ewallet_topup`.
4. `internal_transfer` (NOT a real expense):
   - Explicit transfer between the user's own bank accounts.
5. `remittance` (COUNTED as expense / `family_support`):
   - Outgoing cross-border family remittance via an international money transfer provider
     (unless funding a tracked e-wallet in `user_tracked_accounts`).
6. `p2p_settlement` (Symmetric P2P wallet split/transfer — NOT consumption or income):
   - Incoming peer-to-peer split-bill reimbursement (`Money Received`, <= 30,000 JPY / <= 5,000,000
     VND / <= 200 USD) -> `refund`.
   - Outgoing peer-to-peer wallet transfer to an individual (`Money Sent`, `送った`, P2P split) ->
     `transfer`.
7. `income`:
   - Salary, payroll, wages, bank interest, or other genuine incoming earnings.
8. `refund`:
   - Merchant refund, card cashback, or error reversal credit.
9. `true_expense`:
   - All genuine consumption spending (dining, groceries, konbini, utilities, telecom, rent,
     insurance, clinics/pharmacies, shopping, transport, subscriptions, tuition, travel).
   - If a local shop/merchant's business type is genuinely unclear, use
     `category_slug="other_expense"` and set calibrated `confidence` between `0.55` and `0.72`
     so the user can tag it in 1 tap.

ALLOWED `category_slug` VALUES:
food_dining, groceries, convenience_store, shopping, transport, housing_rent, utilities,
health_medical, subscriptions, family_support, entertainment, other_expense,
salary, other_income, refund_cashback, p2p_settlement,
card_repayment, ewallet_topup, investment_savings, internal_transfer.

Also populate optional entity fields (zero extra cost):
- `canonical_brand`: clean language-neutral brand name (e.g. "Matsuya", "7-Eleven", "PayPay",
  "Matsuya Ginza") or null for generic/opaque local shops. NEVER merge distinct businesses
  (e.g. "松屋銀座" -> "Matsuya Ginza", NEVER "Matsuya"; "イオンカード" -> "AEON Card", NEVER
  "AEON").
- `multilingual_aliases`: 0-4 short search aliases across JP/EN/VN if helpful.

Return ONLY valid JSON matching `BatchedSemanticPredictionResponse` with EVERY `group_id` present.
"""


class SemanticGroupPrediction(BaseModel):
    """Single descriptor-group semantic role + category + entity prediction from Tier 1 LLM."""

    group_id: str = Field(min_length=1, max_length=64)
    semantic_role: SemanticRole
    category_slug: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    short_reason: str = Field(default="", max_length=160)
    canonical_brand: str | None = Field(default=None, max_length=120)
    multilingual_aliases: list[str] = Field(default_factory=list, max_length=6)


class BatchedSemanticPredictionResponse(BaseModel):
    """Batched Tier 1 LLM semantic resolution response (15-20 unique groups/call)."""

    predictions: list[SemanticGroupPrediction] = Field(default_factory=list)


class ResolvedStagedTransaction(BaseModel):
    """Frozen staged transaction produced ONCE at Propose and committed on Confirm."""

    row_index: int = Field(ge=0)
    external_ref: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)
    merchant_raw_sanitized: str = Field(min_length=1, max_length=255)
    merchant_normalized: str = Field(min_length=1, max_length=255)
    merchant_key: str = Field(min_length=1, max_length=255)
    canonical_brand: str | None = Field(default=None, max_length=120)
    multilingual_aliases: list[str] = Field(default_factory=list)
    tx_type: TxType
    semantic_role: SemanticRole
    category_slug: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    resolution_tier: ResolutionTier
    needs_role_review: bool = False
    needs_category_review: bool = False
    duplicate_of_tx_id: str | None = None
    account_id: str | None = None
    account_hint: str | None = None
    amount_original: Decimal
    currency_original: str = Field(min_length=3, max_length=3)
    amount_base: Decimal
    fx_rate_to_base: Decimal
    fx_source: str = "fallback"
    occurred_at: datetime
    occurred_date_local: str
    note: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    short_reason: str = ""


class SemanticStagingResult(BaseModel):
    """Complete frozen preview + staged rows returned by `SemanticResolutionPipeline`."""

    staged_rows: list[ResolvedStagedTransaction]
    base_currency: str
    today: date
    resolution_mode: Literal["hybrid", "llm_first"]
    true_expense_count: int = 0
    true_expense_total_base: Decimal = Field(default=Decimal("0.0000"))
    income_count: int = 0
    income_total_base: Decimal = Field(default=Decimal("0.0000"))
    filtered_non_expense_count: int = 0
    filtered_transfers_count: int = 0
    filtered_micro_or_p2p_count: int = 0
    already_in_ledger_count: int = 0
    ambiguous_role_merchants: list[dict[str, Any]] = Field(default_factory=list)
    ambiguous_merchants: list[dict[str, Any]] = Field(default_factory=list)
    safe_to_spend_before_total: Decimal = Field(default=Decimal("0.0000"))
    safe_to_spend_after_total: Decimal = Field(default=Decimal("0.0000"))
    safe_to_spend_before_daily: Decimal = Field(default=Decimal("0.0000"))
    safe_to_spend_after_daily: Decimal = Field(default=Decimal("0.0000"))
    safe_to_spend_delta_total: Decimal = Field(default=Decimal("0.0000"))
    days_remaining: int = 1
    llm_calls: int = 0
    llm_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    tier0_resolved_count: int = 0
    llm_resolved_count: int = 0


def role_to_tx_type(role: SemanticRole, fallback_tx_type: TxType = "expense") -> TxType:
    if role in ("card_repayment", "ewallet_topup", "investment_savings", "internal_transfer"):
        return "transfer"
    if role == "p2p_settlement":
        return "transfer" if fallback_tx_type in ("expense", "transfer") else "refund"
    if role == "refund":
        return "refund"
    if role == "income":
        return "income"
    if role in ("true_expense", "remittance"):
        return "expense"
    return fallback_tx_type


def role_default_category(role: SemanticRole) -> str:
    mapping: dict[SemanticRole, str] = {
        "card_repayment": "card_repayment",
        "ewallet_topup": "ewallet_topup",
        "investment_savings": "investment_savings",
        "internal_transfer": "internal_transfer",
        "remittance": "family_support",
        "p2p_settlement": "p2p_settlement",
        "refund": "refund_cashback",
        "income": "other_income",
        "true_expense": "other_expense",
    }
    return mapping[role]


def _compute_statement_idempotency_key(item: ExtractedTransactionItem, idx: int) -> str:
    if item.external_ref and item.external_ref.strip():
        return f"csv_pdf:{item.external_ref.strip()[:110]}"
    seed = (
        f"csv_pdf:{idx}:{item.occurred_at.isoformat()}:{item.amount}:"
        f"{item.currency}:{item.merchant}:{item.tx_type}"
    )
    return f"csv_pdf:{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]}"


def _daily_from_total(total: Decimal, days_remaining: int) -> Decimal:
    return (total / Decimal(max(1, days_remaining))).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


def _match_existing_duplicate(
    *,
    idem_key: str,
    tx_type: TxType,
    amount: Decimal,
    currency: str,
    occurred_at: datetime,
    merchant: str,
    metadata: dict[str, Any],
    existing_by_idem: dict[str, Transaction],
    existing_by_amt_ccy: dict[tuple[str, Decimal], list[Transaction]],
    used_existing_ids: set[uuid.UUID],
) -> Transaction | None:
    """Match an incoming statement row against existing RLS transactions (O(1) bucketed, 1-to-1)."""
    exact = existing_by_idem.get(idem_key)
    if exact is not None and exact.id not in used_existing_ids:
        return exact

    ccy = currency.upper()
    inc_ref = metadata.get("raw_ref_code")
    inc_bal = metadata.get("row_balance_after")
    candidates = existing_by_amt_ccy.get((ccy, amount), ())
    for ex in candidates:
        if ex.id in used_existing_ids or ex.status == "merged_duplicate":
            continue
        # Match either identical tx_type or same cash direction when existing was reclassified
        if ex.tx_type != tx_type and not (
            {ex.tx_type, tx_type} <= {"expense", "transfer"}
            or {ex.tx_type, tx_type} <= {"income", "refund"}
        ):
            continue
        dt_sec = abs((occurred_at - ex.occurred_at).total_seconds())
        if dt_sec > 24 * 3600:
            continue
        ex_meta = dict(ex.metadata_json or {})
        if inc_ref and ex_meta.get("raw_ref_code") == inc_ref:
            return ex
        if inc_bal and ex_meta.get("row_balance_after") == inc_bal:
            return ex
        sim = _merchant_similarity(
            ex.merchant_normalized or ex.merchant_raw_sanitized,
            merchant,
        )
        if sim >= 0.65:
            return ex
    return None


class SemanticResolutionPipeline:
    """Unified Stage 3 Pipeline: Tier 0 Truth/Guardrails + Batched LLM Semantic Classifier."""

    def __init__(
        self,
        *,
        gateway: LLMGateway | None = None,
        fx_service: FxService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._gateway = gateway or get_llm_gateway()
        self._fx = fx_service or FxService(settings=self._settings)
        self._sts = SafeToSpendCalculator(fx_service=self._fx)
        self._ledger = LedgerService(fx_service=self._fx)

    async def resolve_and_stage(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        items: list[ExtractedTransactionItem],
        filenames: list[str],
        skipped_points_count: int = 0,
        as_of_date: date | None = None,
        resolution_mode: Literal["hybrid", "llm_first"] | None = None,
        byok: BYOKConfig | None = None,
        on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> SemanticStagingResult:
        """Resolve all items ONCE under RLS, detect duplicates, and compute Decimal preview."""
        eff_mode: Literal["hybrid", "llm_first"] = resolution_mode or self._settings.resolution_mode
        threshold = self._settings.hitl_confidence_threshold

        # 1. O(1) Bulk Preload under PostgreSQL RLS
        user_row = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        base_ccy = user_row.base_currency.upper()
        tz_name = user_row.timezone or "Asia/Tokyo"
        tz = resolve_user_tz(tz_name)
        today = as_of_date or user_today(tz_name)
        before_sts = await self._sts.calculate(session, user_id=user_id, as_of_date=today)

        accounts = list(
            (await session.execute(select(Account).order_by(Account.created_at.asc())))
            .scalars()
            .all()
        )
        categories = list((await session.execute(select(Category))).scalars().all())
        cat_by_id = {c.id: c for c in categories}
        cat_by_slug = {c.slug: c for c in categories}

        user_rules = list(
            (
                await session.execute(
                    select(UserRule)
                    .where(UserRule.user_id == user_id)
                    .order_by(UserRule.priority.asc(), UserRule.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        cat_memories = list(
            (await session.execute(select(CategoryMemory).where(CategoryMemory.user_id == user_id)))
            .scalars()
            .all()
        )
        entity_memories = {
            m.merchant_key.lower(): m
            for m in (
                await session.execute(
                    select(MerchantEntityMemory).where(MerchantEntityMemory.user_id == user_id)
                )
            )
            .scalars()
            .all()
        }

        # Preload existing transactions in +/-72h window around statement dates for dedup preview
        existing_rows: list[Transaction] = []
        existing_by_idem: dict[str, Transaction] = {}
        if items:
            utc_times = [
                (
                    it.occurred_at.replace(tzinfo=UTC)
                    if it.occurred_at.tzinfo is None
                    else it.occurred_at.astimezone(UTC)
                )
                for it in items
            ]
            win_start = min(utc_times) - timedelta(hours=72)
            win_end = max(utc_times) + timedelta(hours=72)
            existing_rows = list(
                (
                    await session.execute(
                        select(Transaction).where(
                            Transaction.user_id == user_id,
                            Transaction.status != "merged_duplicate",
                            Transaction.occurred_at >= win_start,
                            Transaction.occurred_at <= win_end,
                        )
                    )
                )
                .scalars()
                .all()
            )
            # Also check exact idempotency keys across full history (chunked for 2,000+ rows)
            idem_keys = [_compute_statement_idempotency_key(it, i) for i, it in enumerate(items)]
            exact_rows: list[Transaction] = []
            for k_start in range(0, len(idem_keys), 500):
                chunk_keys = idem_keys[k_start : k_start + 500]
                exact_rows.extend(
                    (
                        await session.execute(
                            select(Transaction).where(
                                Transaction.user_id == user_id,
                                Transaction.idempotency_key.in_(chunk_keys),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            for tx in (*existing_rows, *exact_rows):
                if tx.idempotency_key:
                    existing_by_idem[tx.idempotency_key] = tx

        existing_by_amt_ccy: dict[tuple[str, Decimal], list[Transaction]] = defaultdict(list)
        for ex in existing_rows:
            existing_by_amt_ccy[(ex.currency_original.upper(), Decimal(ex.amount_original))].append(
                ex
            )

        # Collect tracked e-wallet institutions from user accounts + co-uploaded statement files
        session_insts: set[str] = set()
        for acct in accounts:
            if acct.account_type == "e_wallet":
                session_insts.add(acct.name.lower())
                if acct.institution:
                    session_insts.add(acct.institution.lower())
        for it in items:
            hint_low = (it.account_hint or "").strip().lower()
            if hint_low:
                session_insts.add(hint_low)
                if "paypay" in hint_low and "card" not in hint_low:
                    session_insts.add("paypay")
                for tok in ("pasmo", "suica", "momo", "zalopay", "wise"):
                    if tok in hint_low:
                        session_insts.add(tok)
        for fn in filenames:
            fn_low = fn.lower()
            if "paypay" in fn_low and "card" not in fn_low:
                session_insts.add("paypay")
            for tok in ("pasmo", "suica", "momo", "zalopay", "wise"):
                if tok in fn_low:
                    session_insts.add(tok)

        # 2. Pre-resolve exact pgvector memory matches (1 single batch embed call if memories exist)
        mem_hits_by_key: dict[str, tuple[str, float, str]] = {}
        if cat_memories and items:
            mem_by_lower: dict[str, CategoryMemory] = {}
            for m in cat_memories:
                mk = normalize_merchant_key(m.merchant_text).lower()
                if mk not in mem_by_lower or m.confirm_count > mem_by_lower[mk].confirm_count:
                    mem_by_lower[mk] = m
            unique_keys: list[str] = []
            unique_texts: list[str] = []
            seen_uk: set[str] = set()
            for it in items:
                disp = (it.merchant_normalized or it.merchant).strip()
                mk = normalize_merchant_key(disp).lower()
                if mk in mem_by_lower and mem_by_lower[mk].category_id in cat_by_id:
                    slug = cat_by_id[mem_by_lower[mk].category_id].slug
                    m_txt = mem_by_lower[mk].merchant_text
                    mem_hits_by_key[mk] = (slug, 0.96, f"exact_memory:{m_txt}")
                elif mk not in seen_uk:
                    seen_uk.add(mk)
                    unique_keys.append(mk)
                    unique_texts.append(normalize_merchant_key(disp))
            if unique_texts:
                emb_res = await self._gateway.embed(unique_texts, dimensions=768, byok=byok)
                mem_vecs = [(m, [float(x) for x in m.embedding]) for m in cat_memories]
                for mk, q_vec in zip(unique_keys, emb_res.embeddings, strict=True):
                    hit = ActiveLearningCategorizer._match_preloaded_memories(
                        q_vec=q_vec,
                        mem_vecs=mem_vecs,
                        cat_by_id=cat_by_id,
                    )
                    if hit is not None:
                        mem_hits_by_key[mk] = (hit.category_slug, hit.confidence, hit.reasoning)

        # 3. Pass 1: Tier 0a (User Rules + User-Taught Entity Memory + pgvector Memory) & Tier 0b
        prelim: dict[int, tuple[TxType, SemanticRole, str, float, ResolutionTier, str]] = {}
        item_canonical_brand: dict[int, str | None] = {}
        item_aliases: dict[int, list[str]] = {}
        llm_pending_groups: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
        item_accounts: dict[int, Account | None] = {}
        item_rails: dict[int, str] = {}
        tier0_count = 0

        for idx, item in enumerate(items):
            matched_acct = self._ledger.match_account_from_accounts(
                accounts,
                account_hint=item.account_hint,
                currency=item.currency,
            )
            item_accounts[idx] = matched_acct
            meta = dict(item.metadata or {})
            if item.account_hint and "account_hint" not in meta:
                meta["account_hint"] = item.account_hint

            merch_display = (item.merchant_normalized or item.merchant).strip()
            merch_key = normalize_merchant_key(merch_display).lower()
            analysis = classify_rail_and_counterparty(
                merchant=item.merchant,
                merchant_normalized=item.merchant_normalized,
                metadata=meta,
                user_accounts=accounts,
            )
            item_rails[idx] = analysis.rail

            # 3a. Adjustments
            if item.tx_type == "adjustment":
                prelim[idx] = (
                    "adjustment",
                    "internal_transfer",
                    "balance_adjustment",
                    1.0,
                    "tier0_guardrail",
                    "adjustment",
                )
                tier0_count += 1
                continue

            # 3b. Tier 0a: Explicit User Rules (highest authority in hybrid & llm_first)
            matched_rule = next(
                (
                    r
                    for r in user_rules
                    if _rule_matches(
                        r.match_condition_json or {},
                        merchant_raw=item.merchant,
                        merchant_normalized=item.merchant_normalized,
                        amount=item.amount,
                        currency=item.currency,
                        tx_type=item.tx_type,
                        source_channel="csv_pdf",
                    )
                ),
                None,
            )
            if matched_rule is not None:
                if matched_rule.target_category_id in cat_by_id:
                    rule_cat_slug = cat_by_id[matched_rule.target_category_id].slug
                elif matched_rule.target_tx_type == "transfer":
                    rule_cat_slug = "internal_transfer"
                else:
                    rule_cat_slug = "other_expense"
                valid_rule_tt = matched_rule.target_tx_type in (
                    "expense",
                    "income",
                    "transfer",
                    "refund",
                    "adjustment",
                )
                eff_t: TxType = (
                    matched_rule.target_tx_type  # type: ignore[assignment]
                    if valid_rule_tt
                    else (
                        "transfer" if rule_cat_slug in NON_EXPENSE_CATEGORY_SLUGS else item.tx_type
                    )
                )
                role = self._infer_role_from_tx_and_cat(eff_t, rule_cat_slug)
                prelim[idx] = (
                    eff_t,
                    role,
                    rule_cat_slug,
                    0.99,
                    "user_rule",
                    f"user_rule:{matched_rule.id}",
                )
                tier0_count += 1
                continue

            # 3b-ii. Tier 0a: User-taught MerchantEntityMemory (shared knowledge from Copilot!)
            ent_key = normalize_entity_key(item.merchant)
            ent_mem = entity_memories.get(ent_key)
            if ent_mem is not None and ent_mem.source == "user_taught":
                item_canonical_brand[idx] = ent_mem.canonical_brand or ent_mem.display_label
                item_aliases[idx] = list(ent_mem.aliases_json or [])
                if ent_mem.category_id and ent_mem.category_id in cat_by_id:
                    e_slug = cat_by_id[ent_mem.category_id].slug
                    ent_eff_t: TxType = (
                        cast(TxType, ent_mem.tx_type_hint)
                        if ent_mem.tx_type_hint
                        in ("expense", "income", "transfer", "refund", "adjustment")
                        else ("transfer" if e_slug in NON_EXPENSE_CATEGORY_SLUGS else item.tx_type)
                    )
                    role = self._infer_role_from_tx_and_cat(ent_eff_t, e_slug)
                    prelim[idx] = (
                        ent_eff_t,
                        role,
                        e_slug,
                        0.99,
                        "user_rule",
                        (
                            "user_taught_entity:"
                            f"{ent_mem.display_label or ent_mem.canonical_brand or ent_key}"
                        ),
                    )
                    tier0_count += 1
                    continue

            # 3c. Tier 0a: pgvector Category Memory (works in BOTH hybrid & llm_first!)
            if merch_key in mem_hits_by_key:
                m_slug, m_conf, m_reason = mem_hits_by_key[merch_key]
                eff_t = "transfer" if m_slug in NON_EXPENSE_CATEGORY_SLUGS else item.tx_type
                role = self._infer_role_from_tx_and_cat(eff_t, m_slug)
                prelim[idx] = (eff_t, role, m_slug, m_conf, "pgvector_memory", m_reason)
                tier0_count += 1
                continue

            # 3d. Tier 0b: High-Precision Core Guardrails (active in `hybrid` mode!)
            if eff_mode == "hybrid":
                t0_hit = self._try_tier0_hybrid_guardrail(
                    item=item,
                    meta=meta,
                    merch_display=merch_display,
                    analysis_rail=analysis.rail,
                    analysis_counterparty=analysis.counterparty,
                    remittance_provider=analysis.remittance_provider,
                    matched_acct=matched_acct,
                    accounts=accounts,
                    session_insts=session_insts,
                    cat_by_slug=cat_by_slug,
                )
                if t0_hit is not None:
                    prelim[idx] = t0_hit
                    tier0_count += 1
                    continue

            # Escalate unresolved descriptor group to Batched Tier 1 LLM Semantic Classifier
            z = normalize_zengin_descriptor(merch_display)
            g_key = (
                z.normalized_for_matching.lower() or merch_key,
                analysis.rail,
                item.tx_type,
                item.currency.upper(),
            )
            llm_pending_groups[g_key].append(idx)

        # 4. Pass 2: Tier 1 Batched Semantic Role & Category Classifier (15-20 unique groups/call)
        llm_calls = 0
        llm_cost = Decimal("0.000000")
        llm_resolved = 0

        if llm_pending_groups:
            group_entries = list(llm_pending_groups.items())
            group_preds, llm_calls, llm_cost = await self._run_batched_semantic_llm(
                group_entries=group_entries,
                items=items,
                accounts=accounts,
                byok=byok,
                on_progress=on_progress,
                rows_total=len(items),
                tier0_count=tier0_count,
            )
            for gid_idx, (_g_key, row_indices) in enumerate(group_entries, start=1):
                gid = f"g{gid_idx}"
                pred = group_preds.get(gid)
                for r_idx in row_indices:
                    it = items[r_idx]
                    if pred is not None:
                        role = pred.semantic_role
                        slug = (
                            pred.category_slug
                            if pred.category_slug in cat_by_slug
                            else role_default_category(role)
                        )
                        conf = pred.confidence
                        reason = pred.short_reason or "llm_semantic_batch"
                        # Hard safety post-guardrail: NEVER turn salary into p2p_settlement
                        if (
                            it.tx_type == "income"
                            and _SALARY_GUARD_RE.search(it.merchant)
                            and role == "p2p_settlement"
                        ):
                            role = "income"
                            slug = "salary"
                            conf = 0.96
                        eff_t = role_to_tx_type(role, fallback_tx_type=it.tx_type)
                        # Keep category consistent with non-expense role
                        if eff_t == "transfer" and slug not in NON_EXPENSE_CATEGORY_SLUGS:
                            slug = role_default_category(role)
                        prelim[r_idx] = (
                            eff_t,
                            role,
                            slug,
                            conf,
                            "llm_semantic_batch",
                            reason,
                        )
                        if pred.canonical_brand and pred.canonical_brand.strip():
                            item_canonical_brand[r_idx] = pred.canonical_brand.strip()[:120]
                        if pred.multilingual_aliases:
                            item_aliases[r_idx] = list(pred.multilingual_aliases)
                        llm_resolved += 1
                    else:
                        fb_role: SemanticRole = (
                            "income" if it.tx_type == "income" else "true_expense"
                        )
                        fb_slug = "other_income" if fb_role == "income" else "other_expense"
                        prelim[r_idx] = (
                            it.tx_type,
                            fb_role,
                            fb_slug,
                            0.55,
                            "fallback",
                            "llm_missing_group",
                        )

        # 5. Pass 3: FX Conversion (Decimal), Already-in-Ledger Dedup & Preview Totals
        fx_cache: dict[tuple[str, str, date], FxQuote] = {}
        used_existing_ids: set[uuid.UUID] = set()
        staged_rows: list[ResolvedStagedTransaction] = []

        true_expense_count = 0
        true_expense_total_base = Decimal("0.0000")
        income_count = 0
        income_total_base = Decimal("0.0000")
        filtered_transfers_count = 0
        filtered_micro_or_p2p_count = 0
        already_in_ledger_count = 0
        cycle_expense_delta_base = Decimal("0.0000")

        role_review_buckets: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "merchant_key": "",
                "merchant_display": "",
                "tx_count": 0,
                "total_amount_base": Decimal("0.0000"),
                "sample_amount_original": Decimal("0.0000"),
                "currency": base_ccy,
                "current_tx_type": "expense",
                "current_semantic_role": "true_expense",
                "current_category_slug": "other_expense",
                "confidence": 1.0,
                "short_reason": "",
            }
        )
        cat_review_buckets: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "merchant_key": "",
                "merchant_display": "",
                "tx_count": 0,
                "total_amount_base": Decimal("0.0000"),
                "sample_amount_original": Decimal("0.0000"),
                "currency": base_ccy,
            }
        )

        for idx, item in enumerate(items):
            eff_type, role, cat_slug, conf, res_tier, reason = prelim[idx]
            occ_utc = (
                item.occurred_at.replace(tzinfo=UTC)
                if item.occurred_at.tzinfo is None
                else item.occurred_at.astimezone(UTC)
            )
            occ_local_date = occ_utc.astimezone(tz).date()

            fx_key = (item.currency.upper(), base_ccy, occ_local_date)
            quote = fx_cache.get(fx_key)
            if quote is None:
                quote = await self._fx.get_rate(
                    session,
                    from_currency=item.currency,
                    to_currency=base_ccy,
                    as_of_date=occ_local_date,
                )
                fx_cache[fx_key] = quote
            amt_orig = quantize_money(Decimal(item.amount))
            amt_base = quantize_money(amt_orig * quote.rate)

            merch_display = (item.merchant_normalized or item.merchant).strip()
            merch_key = normalize_merchant_key(merch_display).lower()
            idem_key = _compute_statement_idempotency_key(item, idx)
            ext_ref = item.external_ref or idem_key
            meta = dict(item.metadata or {})
            meta["semantic_role"] = role
            meta["resolution_tier"] = res_tier
            meta["payment_rail"] = item_rails.get(idx, "pos_purchase")
            if role == "p2p_settlement":
                meta["p2p_settlement"] = True
                meta.setdefault("p2p_direction", "outflow" if eff_type == "transfer" else "inflow")
            if item.account_hint and "account_hint" not in meta:
                meta["account_hint"] = item.account_hint

            dup_tx = _match_existing_duplicate(
                idem_key=idem_key,
                tx_type=eff_type,
                amount=amt_orig,
                currency=item.currency,
                occurred_at=occ_utc,
                merchant=merch_display,
                metadata=meta,
                existing_by_idem=existing_by_idem,
                existing_by_amt_ccy=existing_by_amt_ccy,
                used_existing_ids=used_existing_ids,
            )
            dup_id_str: str | None = None
            if dup_tx is not None:
                used_existing_ids.add(dup_tx.id)
                dup_id_str = str(dup_tx.id)
                already_in_ledger_count += 1

            # Determine HITL quick-review flags (only for non-duplicate rows!)
            rail = item_rails.get(idx, "pos_purchase")
            is_unruled_p2p_outflow_review = (
                role == "p2p_settlement"
                and eff_type == "transfer"
                and res_tier == "tier0_guardrail"
                and conf < threshold
            )
            needs_role = dup_id_str is None and (
                is_unruled_p2p_outflow_review
                or (
                    res_tier in ("llm_semantic_batch", "fallback")
                    and conf < threshold
                    and (
                        eff_type == "transfer"
                        or rail in ("direct_debit", "bank_transfer", "wallet_charge", "p2p")
                    )
                )
            )
            needs_cat = (
                dup_id_str is None
                and not needs_role
                and eff_type == "expense"
                and (cat_slug == "other_expense" or conf < threshold)
            )

            matched_acct = item_accounts[idx]
            resolved_brand = item_canonical_brand.get(idx)
            resolved_aliases = list(item_aliases.get(idx) or [])
            if not resolved_brand:
                lex_canon = lookup_canonical_brand(
                    merch_display, currency=item.currency, tx_type=eff_type
                )
                if lex_canon is not None:
                    ent_mem_check = entity_memories.get(normalize_entity_key(item.merchant))
                    excl_low = {
                        str(b).lower()
                        for b in (
                            (ent_mem_check.excluded_brands_json if ent_mem_check else None) or []
                        )
                    }
                    if lex_canon.canonical_brand.lower() not in excl_low:
                        resolved_brand = lex_canon.canonical_brand
                        if not resolved_aliases:
                            resolved_aliases = list(lex_canon.aliases)

            staged_rows.append(
                ResolvedStagedTransaction(
                    row_index=idx,
                    external_ref=ext_ref[:128],
                    idempotency_key=idem_key[:128],
                    merchant_raw_sanitized=item.merchant[:255],
                    merchant_normalized=merch_display[:255],
                    merchant_key=merch_key[:255],
                    canonical_brand=resolved_brand,
                    multilingual_aliases=resolved_aliases,
                    tx_type=eff_type,
                    semantic_role=role,
                    category_slug=cat_slug,
                    confidence=round(conf, 4),
                    resolution_tier=res_tier,
                    needs_role_review=needs_role,
                    needs_category_review=needs_cat,
                    duplicate_of_tx_id=dup_id_str,
                    account_id=str(matched_acct.id) if matched_acct else None,
                    account_hint=item.account_hint,
                    amount_original=amt_orig,
                    currency_original=item.currency.upper(),
                    amount_base=amt_base,
                    fx_rate_to_base=quote.rate,
                    fx_source=quote.source,
                    occurred_at=occ_utc,
                    occurred_date_local=occ_local_date.isoformat(),
                    note=item.note,
                    metadata=meta,
                    short_reason=reason[:160],
                )
            )

            if dup_id_str is not None:
                continue

            # Tally exact Decimal preview totals (matching 100% of what Confirm will commit!)
            is_micro_noise = bool(
                meta.get("is_micro_interest")
                or meta.get("is_micro_cashback")
                or meta.get("record_type") in ("micro_interest", "micro_cashback", "points")
            )
            if eff_type == "transfer" or cat_slug in NON_EXPENSE_CATEGORY_SLUGS:
                filtered_transfers_count += 1
                if needs_role:
                    self._add_role_bucket(
                        role_review_buckets,
                        merch_key=merch_key,
                        merch_display=merch_display,
                        amt_base=amt_base,
                        amt_orig=amt_orig,
                        currency=item.currency.upper(),
                        eff_type=eff_type,
                        role=role,
                        cat_slug=cat_slug,
                        conf=conf,
                        reason=reason,
                    )
                continue
            if (
                eff_type == "adjustment"
                or is_micro_noise
                or (eff_type == "refund" and cat_slug in ("p2p_settlement", "refund_cashback"))
            ):
                filtered_micro_or_p2p_count += 1
                continue
            if eff_type == "income":
                income_count += 1
                income_total_base += amt_base
                continue

            if eff_type == "expense":
                true_expense_count += 1
                true_expense_total_base += amt_base
                if before_sts.cycle_start_date <= occ_local_date <= before_sts.as_of_date:
                    cycle_expense_delta_base -= amt_base
                if needs_role:
                    self._add_role_bucket(
                        role_review_buckets,
                        merch_key=merch_key,
                        merch_display=merch_display,
                        amt_base=amt_base,
                        amt_orig=amt_orig,
                        currency=item.currency.upper(),
                        eff_type=eff_type,
                        role=role,
                        cat_slug=cat_slug,
                        conf=conf,
                        reason=reason,
                    )
                elif needs_cat:
                    grp = cat_review_buckets[merch_key]
                    grp["merchant_key"] = merch_key
                    if not grp["merchant_display"]:
                        grp["merchant_display"] = merch_display
                    grp["tx_count"] += 1
                    grp["total_amount_base"] += amt_base
                    if grp["sample_amount_original"] == Decimal("0.0000"):
                        grp["sample_amount_original"] = amt_orig
                        grp["currency"] = item.currency.upper()

        filtered_non_expense_count = (
            int(skipped_points_count) + filtered_transfers_count + filtered_micro_or_p2p_count
        )
        true_expense_total_base = quantize_money(true_expense_total_base)
        income_total_base = quantize_money(income_total_base)

        role_sorted = sorted(
            role_review_buckets.values(),
            key=lambda g: (Decimal(g["total_amount_base"]), int(g["tx_count"])),
            reverse=True,
        )[:3]
        ambiguous_role_merchants = [
            {
                "merchant_key": g["merchant_key"],
                "merchant_display": g["merchant_display"],
                "tx_count": int(g["tx_count"]),
                "total_amount_base": str(quantize_money(Decimal(g["total_amount_base"]))),
                "sample_amount_original": str(quantize_money(Decimal(g["sample_amount_original"]))),
                "currency": g["currency"],
                "current_tx_type": g["current_tx_type"],
                "current_semantic_role": g["current_semantic_role"],
                "current_category_slug": g["current_category_slug"],
                "confidence": round(float(g["confidence"]), 2),
                "short_reason": g["short_reason"],
            }
            for g in role_sorted
        ]

        role_keys = {g["merchant_key"] for g in ambiguous_role_merchants}
        cat_sorted = sorted(
            (g for k, g in cat_review_buckets.items() if k not in role_keys),
            key=lambda g: (int(g["tx_count"]), Decimal(g["total_amount_base"])),
            reverse=True,
        )[:3]
        ambiguous_merchants = [
            {
                "merchant_key": g["merchant_key"],
                "merchant_display": g["merchant_display"],
                "tx_count": int(g["tx_count"]),
                "total_amount_base": str(quantize_money(Decimal(g["total_amount_base"]))),
                "sample_amount_original": str(quantize_money(Decimal(g["sample_amount_original"]))),
                "currency": g["currency"],
                "current_category_slug": "other_expense",
                "suggested_categories": [
                    slug for slug in _QUICK_CATEGORY_CHOICES if slug in cat_by_slug
                ][:6],
            }
            for g in cat_sorted
        ]

        sts_delta = (
            quantize_money(cycle_expense_delta_base)
            if before_sts.budget_mode == "paycheck_cycle"
            else Decimal("0.0000")
        )
        after_total = quantize_money(before_sts.safe_to_spend_total + sts_delta)
        after_daily = _daily_from_total(after_total, before_sts.days_remaining)

        return SemanticStagingResult(
            staged_rows=staged_rows,
            base_currency=base_ccy,
            today=today,
            resolution_mode=eff_mode,
            true_expense_count=true_expense_count,
            true_expense_total_base=true_expense_total_base,
            income_count=income_count,
            income_total_base=income_total_base,
            filtered_non_expense_count=filtered_non_expense_count,
            filtered_transfers_count=filtered_transfers_count,
            filtered_micro_or_p2p_count=filtered_micro_or_p2p_count,
            already_in_ledger_count=already_in_ledger_count,
            ambiguous_role_merchants=ambiguous_role_merchants,
            ambiguous_merchants=ambiguous_merchants,
            safe_to_spend_before_total=before_sts.safe_to_spend_total,
            safe_to_spend_after_total=after_total,
            safe_to_spend_before_daily=before_sts.safe_to_spend_daily,
            safe_to_spend_after_daily=after_daily,
            safe_to_spend_delta_total=sts_delta,
            days_remaining=before_sts.days_remaining,
            llm_calls=llm_calls,
            llm_cost_usd=llm_cost,
            tier0_resolved_count=tier0_count,
            llm_resolved_count=llm_resolved,
        )

    @staticmethod
    def _add_role_bucket(
        buckets: dict[str, dict[str, Any]],
        *,
        merch_key: str,
        merch_display: str,
        amt_base: Decimal,
        amt_orig: Decimal,
        currency: str,
        eff_type: TxType,
        role: SemanticRole,
        cat_slug: str,
        conf: float,
        reason: str,
    ) -> None:
        grp = buckets[merch_key]
        grp["merchant_key"] = merch_key
        if not grp["merchant_display"]:
            grp["merchant_display"] = merch_display
        grp["tx_count"] += 1
        grp["total_amount_base"] += amt_base
        if grp["sample_amount_original"] == Decimal("0.0000"):
            grp["sample_amount_original"] = amt_orig
            grp["currency"] = currency
            grp["current_tx_type"] = eff_type
            grp["current_semantic_role"] = role
            grp["current_category_slug"] = cat_slug
            grp["confidence"] = conf
            grp["short_reason"] = reason

    @staticmethod
    def _infer_role_from_tx_and_cat(tx_type: TxType, cat_slug: str) -> SemanticRole:
        if cat_slug == "card_repayment":
            return "card_repayment"
        if cat_slug == "ewallet_topup":
            return "ewallet_topup"
        if cat_slug == "investment_savings":
            return "investment_savings"
        if cat_slug == "internal_transfer" or tx_type == "transfer":
            return "internal_transfer"
        if cat_slug == "p2p_settlement":
            return "p2p_settlement"
        if tx_type == "refund":
            return "refund"
        if tx_type == "income":
            return "income"
        if cat_slug == "family_support":
            return "remittance"
        return "true_expense"

    def _try_tier0_hybrid_guardrail(
        self,
        *,
        item: ExtractedTransactionItem,
        meta: dict[str, Any],
        merch_display: str,
        analysis_rail: str,
        analysis_counterparty: str,
        remittance_provider: str | None,
        matched_acct: Account | None,
        accounts: list[Account],
        session_insts: set[str],
        cat_by_slug: dict[str, Category],
    ) -> tuple[TxType, SemanticRole, str, float, ResolutionTier, str] | None:
        """High-precision $0 Tier 0 Guardrails validated by Phase 0 Live Bake-Off."""
        tx_type = item.tx_type
        merch_text = f"{item.merchant} {meta.get('record_type') or ''}"

        # 1. Clear income subtypes (salary, cashback, bank interest)
        if tx_type == "income":
            if _CARD_CASHBACK_RE.search(merch_text):
                return (
                    "refund",
                    "refund",
                    "refund_cashback",
                    0.96,
                    "tier0_guardrail",
                    "tier0_cashback",
                )
            if _BANK_INTEREST_RE.search(merch_text):
                return (
                    "income",
                    "income",
                    "other_income",
                    0.96,
                    "tier0_guardrail",
                    "tier0_interest",
                )
            if _SALARY_GUARD_RE.search(merch_text):
                return ("income", "income", "salary", 0.97, "tier0_guardrail", "tier0_salary")

        # 2. Explicit non-UNKNOWN 2-Axis Rail x Counterparty matches
        if analysis_counterparty != "UNKNOWN":
            outcome = resolve_single_leg_semantics(
                tx_type=tx_type,
                amount=item.amount,
                currency=item.currency,
                merchant=item.merchant,
                merchant_normalized=item.merchant_normalized,
                metadata=meta,
                account_id=matched_acct.id if matched_acct else None,
                user_accounts=accounts,
                session_institutions=session_insts,
            )
            if outcome is not None:
                cat = outcome.override_category_slug or "other_expense"
                eff_t = outcome.override_tx_type or tx_type
                if cat == "family_support" and remittance_provider == "Wise":
                    # If user tracks a Wise e_wallet funded from another account -> top-up
                    wise_wallet = next(
                        (
                            a
                            for a in accounts
                            if a.account_type == "e_wallet"
                            and "wise" in (a.institution or a.name).lower()
                        ),
                        None,
                    )
                    if wise_wallet is not None and (
                        matched_acct is None
                        or matched_acct.id != wise_wallet.id
                        or analysis_rail == "wallet_charge"
                    ):
                        return (
                            "transfer",
                            "ewallet_topup",
                            "ewallet_topup",
                            0.93,
                            "tier0_guardrail",
                            "tier0_tracked_wise_ewallet",
                        )
                role = self._infer_role_from_tx_and_cat(eff_t, cat)
                return (eff_t, role, cat, outcome.confidence, "tier0_guardrail", outcome.reason)
            if analysis_counterparty == "BILLER_UTILITY_HOUSING_PUBLIC" and tx_type == "expense":
                cat = self._guess_biller_category(merch_display)
                return (
                    "expense",
                    "true_expense",
                    cat,
                    0.95,
                    "tier0_guardrail",
                    "tier0_public_biller",
                )

        # 3. Symmetric P2P settlements cleanly matched by rail (`Money Received` & `Money Sent`)
        if analysis_rail == "p2p" and tx_type in ("income", "expense", "transfer"):
            outcome = resolve_single_leg_semantics(
                tx_type=tx_type,
                amount=item.amount,
                currency=item.currency,
                merchant=item.merchant,
                merchant_normalized=item.merchant_normalized,
                metadata=meta,
                account_id=matched_acct.id if matched_acct else None,
                user_accounts=accounts,
                session_institutions=session_insts,
            )
            if outcome is not None and outcome.override_category_slug == "p2p_settlement":
                if outcome.override_tx_type == "refund":
                    return (
                        "refund",
                        "p2p_settlement",
                        "p2p_settlement",
                        outcome.confidence,
                        "tier0_guardrail",
                        outcome.reason,
                    )
                if outcome.override_tx_type == "transfer":
                    return (
                        "transfer",
                        "p2p_settlement",
                        "p2p_settlement",
                        outcome.confidence,
                        "tier0_guardrail",
                        outcome.reason,
                    )

        # 4. Explicit refund rows from tabular/extractor
        if tx_type == "refund":
            cat = (
                item.category_hint
                if item.category_hint and item.category_hint in cat_by_slug
                else "refund_cashback"
            )
            role = "p2p_settlement" if cat == "p2p_settlement" else "refund"
            return ("refund", role, cat, 0.92, "tier0_guardrail", "tier0_refund")

        # 5. High-confidence known retail brands on POS / card_debit rails ($0)
        if tx_type == "expense" and analysis_rail in ("pos_purchase", "card_debit"):
            lex = lookup_brand_lexicon(merch_display, currency=item.currency, tx_type=tx_type)
            if lex is not None and lex.confidence >= 0.90 and lex.category_slug in cat_by_slug:
                return (
                    "expense",
                    "true_expense",
                    lex.category_slug,
                    lex.confidence,
                    "tier0_brand_lexicon",
                    f"brand_lexicon:{lex.category_slug}",
                )
            low_m = unicodedata.normalize("NFKC", merch_display).lower()
            chain_hit = next((slug for tok, slug in _UNIVERSAL_CHAIN_SLUGS if tok in low_m), None)
            if chain_hit is not None and chain_hit in cat_by_slug:
                return (
                    "expense",
                    "true_expense",
                    chain_hit,
                    0.91,
                    "tier0_brand_lexicon",
                    f"universal_chain:{chain_hit}",
                )

        # Unseen bank/card/wallet/investment or unfamiliar merchant -> Batched Tier 1 LLM!
        return None

    @staticmethod
    def _guess_biller_category(merchant: str) -> str:
        low = unicodedata.normalize("NFKC", merchant).lower()
        rent_tokens = ("家賃", "賃料", "管理費", "共益費", "suumo", "tiền nhà", "thue nha")
        if any(k in low for k in rent_tokens):
            return "housing_rent"
        if any(k in low for k in ("国民健康保険", "健康保険", "bảo hiểm y tế")):
            return "health_medical"
        return "utilities"

    async def _run_batched_semantic_llm(
        self,
        *,
        group_entries: list[tuple[tuple[str, str, str, str], list[int]]],
        items: list[ExtractedTransactionItem],
        accounts: list[Account],
        byok: BYOKConfig | None,
        batch_size: int = 20,
        max_concurrency: int = 3,
        on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        rows_total: int = 0,
        tier0_count: int = 0,
    ) -> tuple[dict[str, SemanticGroupPrediction], int, Decimal]:
        acct_summary = [
            f"{a.account_type}:{a.institution or a.name} ({a.currency})" for a in accounts
        ]
        indexed_groups: list[tuple[str, ExtractedTransactionItem, str]] = []
        for idx, ((_norm_m, rail, _tt, _ccy), row_indices) in enumerate(group_entries, start=1):
            indexed_groups.append((f"g{idx}", items[row_indices[0]], rail))

        chunks = [
            indexed_groups[i : i + batch_size] for i in range(0, len(indexed_groups), batch_size)
        ]
        sem = asyncio.Semaphore(max_concurrency)
        batches_done = 0

        async def _call_chunk(
            c_idx: int, chunk: list[tuple[str, ExtractedTransactionItem, str]]
        ) -> tuple[list[SemanticGroupPrediction], Decimal]:
            nonlocal batches_done
            payload_items = []
            for gid, rep, rail in chunk:
                z = normalize_zengin_descriptor(rep.merchant_normalized or rep.merchant)
                meta = rep.metadata or {}
                payload_items.append(
                    {
                        "group_id": gid,
                        "tx_type_raw": rep.tx_type,
                        "amount": str(rep.amount),
                        "currency": rep.currency,
                        "source_institution": rep.account_hint or meta.get("account_hint") or "",
                        "payment_rail_hint": rail,
                        "rail_prefix": z.rail_prefix,
                        "merchant_raw": rep.merchant,
                        "merchant_normalized": z.normalized_for_matching,
                        "record_type": meta.get("record_type") or "",
                    }
                )
            user_msg = (
                f"user_tracked_accounts = {json.dumps(acct_summary, ensure_ascii=False)}\n\n"
                f"Transaction groups to classify ({len(payload_items)} items):\n"
                f"{json.dumps(payload_items, ensure_ascii=False)}"
            )
            messages = [
                {"role": "system", "content": _SEMANTIC_BATCH_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ]
            async with sem:
                parsed, res = await self._gateway.complete_structured(
                    messages=messages,
                    response_model=BatchedSemanticPredictionResponse,
                    tier=ModelTier.TIER_1_MULTIMODAL,
                    temperature=0.0,
                    byok=byok,
                    span_name=f"semantic_resolution_batch_{c_idx}",
                    metadata={
                        "task": "semantic_resolution_batch",
                        "batch_size": len(chunk),
                    },
                )
            batches_done += 1
            if on_progress is not None:
                pct = 72 + int(20 * batches_done / max(1, len(chunks)))
                await on_progress(
                    {
                        "event": "progress",
                        "stage": "resolving",
                        "percent": pct,
                        "message": f"Đang phân loại {rows_total} giao dịch...",
                        "meta": {
                            "rows_total": rows_total,
                            "tier0_count": tier0_count,
                            "llm_groups": len(indexed_groups),
                            "batches_done": batches_done,
                            "batches_total": len(chunks),
                        },
                    }
                )
            return parsed.predictions, res.usage.estimated_cost_usd

        results = await asyncio.gather(*(_call_chunk(i, ch) for i, ch in enumerate(chunks)))
        merged: dict[str, SemanticGroupPrediction] = {}
        total_cost = Decimal("0.000000")
        for preds, cost in results:
            total_cost += cost
            for p in preds:
                merged[p.group_id] = p
        return merged, len(chunks), total_cost


def apply_role_and_category_overrides_to_staged(
    *,
    staged_rows: list[ResolvedStagedTransaction],
    category_overrides: dict[str, str] | None,
    role_overrides: dict[str, Literal["expense", "transfer", "income", "refund"]] | None,
    excluded_row_refs: list[str] | None,
    cat_by_slug: dict[str, Category],
) -> tuple[list[ResolvedStagedTransaction], int, int, list[tuple[str, Category, str | None]]]:
    """Deterministically apply user overrides to frozen staged rows without calling any LLM.

    Returns `(updated_rows, overrides_applied_count, excluded_count, rules_to_learn)`.
    """
    excl_set = {str(r).strip() for r in (excluded_row_refs or []) if str(r).strip()}
    valid_cat_ov: dict[str, Category] = {}
    for raw_k, raw_slug in (category_overrides or {}).items():
        k_norm = normalize_merchant_key(str(raw_k)).lower()
        s_norm = str(raw_slug or "").strip().lower()
        if k_norm and s_norm in cat_by_slug:
            valid_cat_ov[k_norm] = cat_by_slug[s_norm]

    valid_role_ov: dict[str, Literal["expense", "transfer", "income", "refund"]] = {}
    for raw_k, raw_role in (role_overrides or {}).items():
        k_norm = normalize_merchant_key(str(raw_k)).lower()
        if k_norm and raw_role in ("expense", "transfer", "income", "refund"):
            valid_role_ov[k_norm] = raw_role

    updated: list[ResolvedStagedTransaction] = []
    overrides_applied = 0
    excluded_count = 0
    learned_map: dict[str, tuple[str, Category, str | None]] = {}

    for row in staged_rows:
        if row.external_ref in excl_set or row.idempotency_key in excl_set:
            excluded_count += 1
            continue

        keys = (row.merchant_key, normalize_merchant_key(row.merchant_raw_sanitized).lower())
        role_hit = next((valid_role_ov[k] for k in keys if k in valid_role_ov), None)
        cat_hit = next((valid_cat_ov[k] for k in keys if k in valid_cat_ov), None)

        new_tx_type: TxType = row.tx_type
        new_role: SemanticRole = row.semantic_role
        new_cat_slug = row.category_slug
        changed = False

        if role_hit is not None:
            new_tx_type = role_hit
            changed = True
            if role_hit == "transfer":
                if new_cat_slug not in NON_EXPENSE_CATEGORY_SLUGS:
                    new_cat_slug = (
                        "card_repayment"
                        if re.search(r"card|カード|thẻ|the", row.merchant_normalized, re.IGNORECASE)
                        else "internal_transfer"
                    )
                new_role = (
                    "card_repayment" if new_cat_slug == "card_repayment" else "internal_transfer"
                )
            elif role_hit == "expense":
                new_role = "true_expense"
                if new_cat_slug in NON_EXPENSE_CATEGORY_SLUGS:
                    new_cat_slug = "other_expense"
            elif role_hit == "income":
                new_role = "income"
                if new_cat_slug in NON_EXPENSE_CATEGORY_SLUGS or new_cat_slug == "other_expense":
                    new_cat_slug = "other_income"
            elif role_hit == "refund":
                new_role = "refund"
                new_cat_slug = "refund_cashback"

        if cat_hit is not None:
            new_cat_slug = cat_hit.slug
            changed = True
            if cat_hit.slug in NON_EXPENSE_CATEGORY_SLUGS:
                new_tx_type = "transfer" if cat_hit.slug != "p2p_settlement" else "refund"
                new_role = SemanticResolutionPipeline._infer_role_from_tx_and_cat(
                    new_tx_type, cat_hit.slug
                )

        if changed:
            overrides_applied += 1
            new_meta = dict(row.metadata)
            new_meta["clarification_locked"] = True
            new_meta["semantic_role"] = new_role
            row = row.model_copy(
                update={
                    "tx_type": new_tx_type,
                    "semantic_role": new_role,
                    "category_slug": new_cat_slug,
                    "confidence": 1.0,
                    "needs_role_review": False,
                    "needs_category_review": False,
                    "metadata": new_meta,
                }
            )
            target_cat = cat_by_slug.get(new_cat_slug)
            if target_cat is not None:
                is_role_rule = role_hit is not None or target_cat.kind == "transfer"
                target_tt = new_tx_type if is_role_rule else None
                learned_map[row.merchant_key] = (row.merchant_normalized, target_cat, target_tt)

        updated.append(row)

    return updated, overrides_applied, excluded_count, list(learned_map.values())
