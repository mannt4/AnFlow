"""Pillar 2: Cross-Account Entity Resolution & Multi-Currency Deduplication.

2-Stage Architecture:
- Stage 1 (Deterministic Candidate Blocking, $0): Fast RLS-scoped SQL blocking by `user_id`,
  time window, and exact or FX-adjusted amount band (+/-5% fee tolerance for cross-currency).
- Stage 2 (Tier 1 LLM Tie-Breaker): Invoked ONLY for ambiguous candidate pairs; medium-confidence
  matches route cleanly to the 1-tap HITL queue.

Handles:
(a) Receipt + Bank/Card merge (`status = 'merged_duplicate'`, `primary_tx_id`, preserving richer
    merchant and item metadata regardless of arrival order).
(b) Batch screenshot / CSV vs. existing email idempotent dedup (e.g., PayPay CSV/screenshot +
    PayPay Card email).
(c) Cross-currency internal transfers (e.g., Wise JPY -> VCB VND) and domestic repayments/top-ups
    (e.g., MUFG -> PayPay Card repayment, MUFG/PayPay Card -> PayPay/PASMO charge) via shared
    `transfer_group_id` and `tx_type = 'transfer'`.
(d) Negative near-duplicate protection: two distinct real-world purchases (e.g., two coffees
    20 minutes apart on the same channel/card) MUST NOT falsely merge.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import Account, Category, Transaction
from app.ingestion.schemas import SourceChannel, TxType
from app.ledger.fx_service import FxService
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier

ResolutionAction = Literal[
    "none",
    "merged_duplicate",
    "linked_transfer",
    "single_leg_transfer",
    "needs_review_match",
]

EvidenceRole = Literal["receipt", "bank_card", "statement_history", "manual"]

# Merchant / receipt email domains (NOT bank/card payment rails)
_RECEIPT_DOMAIN_TOKENS: tuple[str, ...] = (
    "grab.com",
    "grabtaxi",
    "amazon.",
    "shopee.",
    "uber.com",
    "ubereats",
    "apple.com",
    "mercari.",
    "deliveroo",
    "wolt.",
    "demae-can",
    "foodpanda",
    "lazada.",
    "tiki.vn",
    "baemin",
    "receipt",
)

# Payment rail / bank / credit-card sender domain indicators
_BANK_CARD_DOMAIN_TOKENS: tuple[str, ...] = (
    "rakuten-card",
    "paypay-card",
    "smbc",
    "mufg",
    "bk.mufg",
    "mizuhobank",
    "jcb",
    "visa",
    "mastercard",
    "amex",
    "vietcombank",
    "vcb",
    "techcombank",
    "mbbank",
    "tpb",
    "vpbank",
    "acb",
    "wise.com",
    "transferwise",
)

_CROSS_CURRENCY_TRANSFER_KEYWORDS: tuple[str, ...] = (
    "wise",
    "transferwise",
    "remit",
    "remittance",
    "wire transfer",
    "swift",
    "海外送金",
    "外国送金",
    "chuyển tiền",
    "kiều hối",
    "internal transfer",
    "self transfer",
    "口座間振替",
    "chuyển khoản nội bộ",
)

_CARD_REPAYMENT_KEYWORDS: tuple[str, ...] = (
    "card repayment",
    "card payment",
    "credit card payment",
    "paypay card",
    "paypayカード",
    "ペイペイカード",
    "rakuten card",
    "楽天カード",
    "smbc card",
    "三井住友カード",
    "口座振替",
    "カード引き落とし",
    "引き落とし",
    "thanh toán thẻ",
    "trả nợ thẻ",
)

_EWALLET_TOPUP_KEYWORDS: tuple[str, ...] = (
    "paypay charge",
    "paypayチャージ",
    "paypay チャージ",
    "paypay top",
    "pasmo",
    "モバイルpasmo",
    "suica",
    "モバイルsuica",
    "チャージ",
    "top-up",
    "top up",
    "topup",
    "nạp ví",
    "nạp tiền",
    "momo top",
    "wallet charge",
)

_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff\u00c0-\u024f\u1e00-\u1eff]+")

_STOP_TOKENS: frozenset[str] = frozenset(
    {
        "co",
        "jp",
        "vn",
        "inc",
        "ltd",
        "llc",
        "kk",
        "payment",
        "purchase",
        "debit",
        "credit",
        "card",
        "bank",
        "tokyo",
        "vietnam",
        "japan",
        "store",
        "shop",
        "pos",
        "the",
        "and",
        "for",
    }
)


class ResolutionCandidate(BaseModel):
    """Normalized incoming transaction descriptor evaluated prior to / during persistence."""

    user_id: uuid.UUID
    tx_type: TxType
    amount_original: Decimal
    currency_original: str
    occurred_at: datetime
    merchant_raw_sanitized: str
    merchant_normalized: str | None = None
    source_channel: SourceChannel
    account_id: uuid.UUID | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class EntityResolutionDecision(BaseModel):
    """Structured Stage 2 Tier 1 LLM tie-breaker output."""

    relation: Literal["duplicate_merge", "internal_transfer", "distinct"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=300)


class ResolutionOutcome(BaseModel):
    """Result of running Pillar 2 entity resolution on an incoming transaction."""

    action: ResolutionAction = "none"
    matched_tx_id: uuid.UUID | None = None
    primary_tx_id: uuid.UUID | None = None
    transfer_group_id: uuid.UUID | None = None
    override_tx_type: TxType | None = None
    override_category_slug: str | None = None
    override_status: Literal["auto_confirmed", "needs_review", "merged_duplicate"] | None = None
    confidence: float = 1.0
    used_llm_tie_breaker: bool = False
    llm_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    reason: str = ""
    extra_metadata: dict[str, Any] = Field(default_factory=dict)


def _normalize_tokens(text: str) -> set[str]:
    lowered = (text or "").lower().strip()
    raw_tokens = [t for t in _TOKEN_SPLIT_RE.split(lowered) if len(t) >= 2]
    filtered = {t for t in raw_tokens if t not in _STOP_TOKENS}
    return filtered or set(raw_tokens)


def _merchant_similarity(a: str, b: str) -> float:
    """Compute hybrid token + character 3-gram similarity in [0.0, 1.0]."""
    norm_a = re.sub(r"\s+", " ", (a or "").lower()).strip()
    norm_b = re.sub(r"\s+", " ", (b or "").lower()).strip()
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    if norm_a in norm_b or norm_b in norm_a:
        return 0.90

    tok_a = _normalize_tokens(norm_a)
    tok_b = _normalize_tokens(norm_b)
    token_overlap = 0.0
    if tok_a and tok_b:
        # Check prefix/substring token overlap (e.g. "grab" vs "grabfood", "paypay" vs "paypaycard")
        matched_a_tokens = [
            ta
            for ta in tok_a
            if any(ta == tb or (len(ta) >= 4 and (ta in tb or tb in ta)) for tb in tok_b)
        ]
        matched_b_tokens = [
            tb
            for tb in tok_b
            if any(tb == ta or (len(tb) >= 4 and (tb in ta or ta in tb)) for ta in tok_a)
        ]
        dice = (len(matched_a_tokens) + len(matched_b_tokens)) / (len(tok_a) + len(tok_b))
        # Containment coefficient for short POS card descriptors vs verbose itemized receipts
        shorter_ratio = max(
            len(matched_a_tokens) / len(tok_a),
            len(matched_b_tokens) / len(tok_b),
        )
        has_strong_brand_token = any(len(t) >= 4 for t in (*matched_a_tokens, *matched_b_tokens))
        containment = shorter_ratio * 0.85 if has_strong_brand_token else 0.0
        token_overlap = max(dice, containment)

    comp_a = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]", "", norm_a)
    comp_b = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]", "", norm_b)
    if len(comp_a) >= 3 and len(comp_b) >= 3:
        g_a = {comp_a[i : i + 3] for i in range(len(comp_a) - 2)}
        g_b = {comp_b[i : i + 3] for i in range(len(comp_b) - 2)}
        gram_jaccard = len(g_a & g_b) / max(1, len(g_a | g_b))
    else:
        gram_jaccard = 0.0

    return round(max(token_overlap, gram_jaccard), 4)


def _classify_evidence_role(
    *,
    source_channel: str,
    metadata: dict[str, Any],
    merchant: str,
) -> EvidenceRole:
    if source_channel == "receipt_photo":
        return "receipt"
    if source_channel in ("csv_pdf", "batch_screenshot"):
        return "statement_history"
    if source_channel in ("quick_text", "voice"):
        return "manual"

    # For `email`, distinguish merchant receipt vs bank/card alert
    if metadata.get("is_receipt") is True or metadata.get("doc_kind") == "receipt":
        return "receipt"
    if metadata.get("items") or metadata.get("order_id") or metadata.get("receipt_no"):
        return "receipt"

    domain = str(metadata.get("sender_domain") or "").lower()
    if any(tok in domain for tok in _BANK_CARD_DOMAIN_TOKENS):
        return "bank_card"
    if any(tok in domain for tok in _RECEIPT_DOMAIN_TOKENS):
        return "receipt"

    # Check if merchant text explicitly carries itemized receipt structure
    lower_m = (merchant or "").lower()
    if "receipt" in lower_m and "card" not in lower_m:
        return "receipt"

    return "bank_card"


def _is_midnight_date_only(dt: datetime) -> bool:
    return dt.hour == 0 and dt.minute == 0 and dt.second == 0


def _merge_richer_metadata(primary: Transaction, incoming: ResolutionCandidate) -> None:
    """Preserve the richer merchant description, line items, and account link on `primary`."""
    prim_meta = dict(primary.metadata_json or {})
    inc_meta = dict(incoming.metadata_json or {})

    # Preserve line items / order_id / receipt metadata from whichever side is richer
    for key in ("items", "line_items", "order_id", "receipt_no", "receipt_details", "note"):
        if inc_meta.get(key) and not prim_meta.get(key):
            prim_meta[key] = inc_meta[key]

    merged_channels: list[str] = list(prim_meta.get("merged_channels") or [primary.source_channel])
    if incoming.source_channel not in merged_channels:
        merged_channels.append(incoming.source_channel)
    prim_meta["merged_channels"] = merged_channels

    prim_role = _classify_evidence_role(
        source_channel=primary.source_channel,
        metadata=prim_meta,
        merchant=primary.merchant_raw_sanitized,
    )
    inc_role = _classify_evidence_role(
        source_channel=incoming.source_channel,
        metadata=inc_meta,
        merchant=incoming.merchant_raw_sanitized,
    )

    # Prefer richer descriptive merchant string (e.g., receipt over cryptic POS code)
    inc_merchant = incoming.merchant_raw_sanitized.strip()
    prim_merchant = primary.merchant_raw_sanitized.strip()
    prefer_incoming_merchant = (
        (inc_role == "receipt" and prim_role != "receipt" and len(inc_merchant) >= 3)
        or (len(inc_merchant) > len(prim_merchant) + 3 and "*" not in inc_merchant)
        or ("*" in prim_merchant and "*" not in inc_merchant)
    )
    if prefer_incoming_merchant:
        prim_meta["alternate_merchant"] = prim_merchant
        primary.merchant_raw_sanitized = inc_merchant[:255]
        primary.merchant_normalized = (incoming.merchant_normalized or inc_merchant)[:255]
    elif inc_merchant and inc_merchant != prim_merchant:
        prim_meta["alternate_merchant"] = inc_merchant

    if inc_role == "receipt":
        prim_meta["has_receipt_enrichment"] = True
        prim_meta["merged_receipt_count"] = int(prim_meta.get("merged_receipt_count", 0)) + 1

    # Preserve bank/card account_id if primary lacked one
    if primary.account_id is None and incoming.account_id is not None:
        primary.account_id = incoming.account_id
    if inc_meta.get("account_hint") and not prim_meta.get("account_hint"):
        prim_meta["account_hint"] = inc_meta["account_hint"]

    primary.metadata_json = prim_meta


def _is_outflow(tx_type: str, metadata: dict[str, Any]) -> bool:
    if tx_type == "expense":
        return True
    return tx_type == "transfer" and metadata.get("transfer_role") != "inflow"


def _is_inflow(tx_type: str, metadata: dict[str, Any]) -> bool:
    if tx_type in ("income", "refund"):
        return True
    return tx_type == "transfer" and metadata.get("transfer_role") == "inflow"


def _has_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = (text or "").lower()
    return any(kw in lowered for kw in keywords)


class EntityResolutionEngine:
    """2-stage Pillar 2 resolver: deterministic candidate blocking + Tier 1 LLM tie-breaker."""

    def __init__(
        self,
        *,
        fx_service: FxService | None = None,
        gateway: LLMGateway | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._fx = fx_service or FxService()
        self._gateway = gateway or get_llm_gateway()
        self._settings = settings or get_settings()

    async def resolve(
        self,
        session: AsyncSession,
        *,
        candidate: ResolutionCandidate,
    ) -> ResolutionOutcome:
        """Resolve incoming transaction against existing RLS-scoped user transactions."""
        if candidate.tx_type == "adjustment" or candidate.source_channel == "reconciliation":
            return ResolutionOutcome(action="none", reason="reconciliation_exempt")

        # Stage 1: Load active (non-merged) candidate transactions in +/- 72h window
        window_start = candidate.occurred_at - timedelta(hours=72)
        window_end = candidate.occurred_at + timedelta(hours=72)

        existing_rows = list(
            (
                await session.execute(
                    select(Transaction)
                    .where(
                        Transaction.user_id == candidate.user_id,
                        Transaction.status != "merged_duplicate",
                        Transaction.occurred_at >= window_start,
                        Transaction.occurred_at <= window_end,
                    )
                    .order_by(Transaction.occurred_at.desc())
                )
            )
            .scalars()
            .all()
        )

        # Load category IDs for transfer tagging
        cat_rows = (await session.execute(select(Category))).scalars().all()
        cat_by_slug = {c.slug: c.id for c in cat_rows}

        # ------------------------------------------------------------------
        # Pass 1: Duplicate / Receipt+Card / Batch-vs-Email Dedup Detection
        # ------------------------------------------------------------------
        dedup_outcome = await self._check_duplicate_candidates(
            existing_rows=existing_rows,
            candidate=candidate,
        )
        if dedup_outcome is not None:
            return dedup_outcome

        # ------------------------------------------------------------------
        # Pass 2: Cross-Currency Internal Transfer & Domestic Repayment/Top-Up
        # ------------------------------------------------------------------
        transfer_outcome = await self._check_transfer_candidates(
            session=session,
            existing_rows=existing_rows,
            candidate=candidate,
            cat_by_slug=cat_by_slug,
        )
        if transfer_outcome is not None:
            return transfer_outcome

        # ------------------------------------------------------------------
        # Pass 3: Single-leg recognized card repayment or tracked e-wallet top-up
        # ------------------------------------------------------------------
        single_leg = await self._check_single_leg_transfer(
            session=session,
            candidate=candidate,
        )
        if single_leg is not None:
            return single_leg

        return ResolutionOutcome(action="none", reason="distinct_transaction")

    async def _check_duplicate_candidates(
        self,
        *,
        existing_rows: list[Transaction],
        candidate: ResolutionCandidate,
    ) -> ResolutionOutcome | None:
        inc_role = _classify_evidence_role(
            source_channel=candidate.source_channel,
            metadata=candidate.metadata_json,
            merchant=candidate.merchant_raw_sanitized,
        )

        for existing in existing_rows:
            # Must match exact currency, exact amount, and same tx_type
            if existing.currency_original.upper() != candidate.currency_original.upper():
                continue
            if Decimal(existing.amount_original) != candidate.amount_original:
                continue
            if existing.tx_type != candidate.tx_type:
                continue

            ex_meta = dict(existing.metadata_json or {})
            ex_role = _classify_evidence_role(
                source_channel=existing.source_channel,
                metadata=ex_meta,
                merchant=existing.merchant_raw_sanitized,
            )

            dt_delta_sec = abs((candidate.occurred_at - existing.occurred_at).total_seconds())
            same_day_date_only = (
                _is_midnight_date_only(candidate.occurred_at)
                or _is_midnight_date_only(existing.occurred_at)
            ) and dt_delta_sec <= 86400

            # NEGATIVE NEAR-DUPLICATE GUARD:
            # Two distinct purchases on the same payment rail / same non-receipt channel
            # (e.g., two coffees 20 minutes apart) MUST NEVER merge!
            if inc_role == ex_role and inc_role in (
                "bank_card",
                "manual",
                "receipt",
                "statement_history",
            ):
                # Only exact same-channel retry (< 60s AND identical merchant & no distinct ref)
                # or cross-channel CSV vs screenshot could overlap.
                is_cross_history = (
                    inc_role == "statement_history"
                    and existing.source_channel != candidate.source_channel
                )
                if not is_cross_history:
                    continue

            # Eligibility check by evidentiary pair:
            is_receipt_pair = (inc_role == "receipt" and ex_role != "receipt") or (
                ex_role == "receipt" and inc_role != "receipt"
            )
            is_history_vs_other = (
                inc_role == "statement_history"
                and ex_role in ("bank_card", "receipt", "manual", "statement_history")
                and existing.source_channel != candidate.source_channel
            ) or (
                ex_role == "statement_history"
                and inc_role in ("bank_card", "receipt", "manual")
                and existing.source_channel != candidate.source_channel
            )
            is_manual_vs_bank = (inc_role == "manual" and ex_role == "bank_card") or (
                ex_role == "manual" and inc_role == "bank_card"
            )

            if not (is_receipt_pair or is_history_vs_other or is_manual_vs_bank):
                continue

            # Prevent double-merging a second distinct transaction onto an already-paired receipt
            if is_receipt_pair and int(ex_meta.get("merged_receipt_count", 0)) >= 1:
                continue

            # Enforce channel-specific time windows
            if is_receipt_pair:
                max_window_sec = 48 * 3600  # Card posting lag up to 48h
            elif is_history_vs_other:
                max_window_sec = 24 * 3600 if same_day_date_only else 12 * 3600
            else:  # manual vs bank
                max_window_sec = 4 * 3600

            if dt_delta_sec > max_window_sec:
                continue

            sim = _merchant_similarity(
                existing.merchant_raw_sanitized,
                candidate.merchant_raw_sanitized,
            )

            # High-confidence deterministic merge ($0 LLM)
            if sim >= 0.45:
                _merge_richer_metadata(existing, candidate)
                return ResolutionOutcome(
                    action="merged_duplicate",
                    matched_tx_id=existing.id,
                    primary_tx_id=existing.id,
                    override_status="merged_duplicate",
                    confidence=round(min(0.99, 0.78 + sim * 0.21), 4),
                    used_llm_tie_breaker=False,
                    reason=(
                        f"deterministic_{inc_role}_x_{ex_role}_merge "
                        f"(sim={sim:.2f}, dt={int(dt_delta_sec)}s)"
                    ),
                    extra_metadata={
                        "resolution_rule": "receipt_card_merge"
                        if is_receipt_pair
                        else "cross_channel_dedup",
                        "merchant_similarity": sim,
                    },
                )

            # Ambiguous merchant names on an otherwise tight receipt/card or history/email pair:
            # invoke Stage 2 Tier 1 LLM tie-breaker ONLY here!
            if (is_receipt_pair or is_history_vs_other) and dt_delta_sec <= 6 * 3600:
                decision, cost = await self._llm_tie_breaker(
                    existing=existing,
                    candidate=candidate,
                    context_kind="duplicate_or_receipt",
                )
                if decision.relation == "duplicate_merge" and decision.confidence >= 0.80:
                    _merge_richer_metadata(existing, candidate)
                    return ResolutionOutcome(
                        action="merged_duplicate",
                        matched_tx_id=existing.id,
                        primary_tx_id=existing.id,
                        override_status="merged_duplicate",
                        confidence=decision.confidence,
                        used_llm_tie_breaker=True,
                        llm_cost_usd=cost,
                        reason=f"llm_tie_breaker_merge: {decision.reason}",
                        extra_metadata={
                            "resolution_rule": "llm_tie_breaker_merge",
                            "llm_reason": decision.reason,
                        },
                    )
                if decision.relation == "duplicate_merge" and decision.confidence >= 0.60:
                    return ResolutionOutcome(
                        action="needs_review_match",
                        matched_tx_id=existing.id,
                        override_status="needs_review",
                        confidence=decision.confidence,
                        used_llm_tie_breaker=True,
                        llm_cost_usd=cost,
                        reason=f"ambiguous_duplicate_hitl: {decision.reason}",
                        extra_metadata={
                            "suggested_duplicate_tx_id": str(existing.id),
                            "llm_reason": decision.reason,
                        },
                    )

        return None

    async def _check_transfer_candidates(
        self,
        *,
        session: AsyncSession,
        existing_rows: list[Transaction],
        candidate: ResolutionCandidate,
        cat_by_slug: dict[str, uuid.UUID],
    ) -> ResolutionOutcome | None:
        inc_out = _is_outflow(candidate.tx_type, candidate.metadata_json)
        inc_in = _is_inflow(candidate.tx_type, candidate.metadata_json)
        if not (inc_out or inc_in):
            return None

        tolerance = Decimal(str(self._settings.fx_transfer_tolerance_pct))

        for existing in existing_rows:
            if existing.transfer_group_id is not None:
                continue

            ex_meta = dict(existing.metadata_json or {})
            ex_out = _is_outflow(existing.tx_type, ex_meta)
            ex_in = _is_inflow(existing.tx_type, ex_meta)

            # Must be opposite cash-flow legs (one outflow, one inflow)
            if not ((inc_out and ex_in) or (inc_in and ex_out)):
                continue

            # Must not be the exact same account if both account_ids are known
            if (
                existing.account_id is not None
                and candidate.account_id is not None
                and existing.account_id == candidate.account_id
            ):
                continue

            dt_delta_sec = abs((candidate.occurred_at - existing.occurred_at).total_seconds())
            same_currency = (
                existing.currency_original.upper() == candidate.currency_original.upper()
            )

            if not same_currency:
                # Cross-currency internal transfer (Wise JPY -> VCB VND within 72h, +/-5% FX band)
                if dt_delta_sec > 72 * 3600:
                    continue

                if inc_out:
                    out_amt, out_ccy, out_dt = (
                        candidate.amount_original,
                        candidate.currency_original.upper(),
                        candidate.occurred_at.date(),
                    )
                    in_amt, in_ccy = (
                        Decimal(existing.amount_original),
                        existing.currency_original.upper(),
                    )
                else:
                    out_amt, out_ccy, out_dt = (
                        Decimal(existing.amount_original),
                        existing.currency_original.upper(),
                        existing.occurred_at.date(),
                    )
                    in_amt, in_ccy = (
                        candidate.amount_original,
                        candidate.currency_original.upper(),
                    )

                expected_in, fx_quote = await self._fx.convert_amount(
                    session,
                    amount=out_amt,
                    from_currency=out_ccy,
                    to_currency=in_ccy,
                    as_of_date=out_dt,
                )
                if expected_in <= Decimal("0"):
                    continue

                diff_pct = abs(in_amt - expected_in) / expected_in
                if diff_pct > tolerance:
                    continue

                ex_dom = ex_meta.get("sender_domain", "")
                inc_dom = candidate.metadata_json.get("sender_domain", "")
                ex_hint = ex_meta.get("account_hint", "")
                inc_hint = candidate.metadata_json.get("account_hint", "")
                combined_text = (
                    f"{existing.merchant_raw_sanitized} {candidate.merchant_raw_sanitized} "
                    f"{ex_dom} {inc_dom} {ex_hint} {inc_hint}"
                )
                has_transfer_signal = _has_keyword(combined_text, _CROSS_CURRENCY_TRANSFER_KEYWORDS)

                if has_transfer_signal:
                    group_id = uuid.uuid4()
                    self._apply_transfer_link(
                        existing=existing,
                        group_id=group_id,
                        existing_role="inflow" if inc_out else "outflow",
                        cat_id=cat_by_slug.get("internal_transfer"),
                        extra={"fx_diff_pct": f"{(diff_pct * Decimal('100')):.2f}%"},
                    )
                    return ResolutionOutcome(
                        action="linked_transfer",
                        matched_tx_id=existing.id,
                        transfer_group_id=group_id,
                        override_tx_type="transfer",
                        override_category_slug="internal_transfer",
                        override_status="auto_confirmed",
                        confidence=round(float(Decimal("0.96") - diff_pct), 4),
                        used_llm_tie_breaker=False,
                        reason=(
                            f"cross_currency_transfer_{out_ccy}_to_{in_ccy} "
                            f"(fx_diff={diff_pct * Decimal('100'):.2f}%, rate={fx_quote.rate})"
                        ),
                        extra_metadata={
                            "transfer_role": "outflow" if inc_out else "inflow",
                            "paired_tx_id": str(existing.id),
                            "fx_diff_pct": f"{(diff_pct * Decimal('100')):.2f}%",
                            "resolution_rule": "cross_currency_fx_transfer",
                        },
                    )

                # Ambiguous cross-currency opposite-leg pair within +/-5% -> Tier 1 LLM tie-breaker
                decision, cost = await self._llm_tie_breaker(
                    existing=existing,
                    candidate=candidate,
                    context_kind="cross_currency_transfer",
                    extra_context=f"fx_diff_pct={(diff_pct * Decimal('100')):.2f}%",
                )
                if decision.relation == "internal_transfer" and decision.confidence >= 0.80:
                    group_id = uuid.uuid4()
                    self._apply_transfer_link(
                        existing=existing,
                        group_id=group_id,
                        existing_role="inflow" if inc_out else "outflow",
                        cat_id=cat_by_slug.get("internal_transfer"),
                        extra={"llm_reason": decision.reason},
                    )
                    return ResolutionOutcome(
                        action="linked_transfer",
                        matched_tx_id=existing.id,
                        transfer_group_id=group_id,
                        override_tx_type="transfer",
                        override_category_slug="internal_transfer",
                        override_status="auto_confirmed",
                        confidence=decision.confidence,
                        used_llm_tie_breaker=True,
                        llm_cost_usd=cost,
                        reason=f"llm_cross_currency_transfer: {decision.reason}",
                        extra_metadata={
                            "transfer_role": "outflow" if inc_out else "inflow",
                            "paired_tx_id": str(existing.id),
                            "resolution_rule": "llm_cross_currency_transfer",
                        },
                    )
                if decision.relation == "internal_transfer" and decision.confidence >= 0.60:
                    return ResolutionOutcome(
                        action="needs_review_match",
                        matched_tx_id=existing.id,
                        override_status="needs_review",
                        confidence=decision.confidence,
                        used_llm_tie_breaker=True,
                        llm_cost_usd=cost,
                        reason=f"ambiguous_transfer_hitl: {decision.reason}",
                        extra_metadata={
                            "suggested_transfer_match_tx_id": str(existing.id),
                            "llm_reason": decision.reason,
                        },
                    )
            else:
                # Domestic repayment or e-wallet/transit top-up (same currency, <=1% fee)
                if dt_delta_sec > 72 * 3600:
                    continue
                ex_amt = Decimal(existing.amount_original)
                inc_amt = candidate.amount_original
                if ex_amt <= Decimal("0"):
                    continue
                diff_pct = abs(inc_amt - ex_amt) / ex_amt
                if diff_pct > Decimal("0.01"):
                    continue

                ex_dom = ex_meta.get("sender_domain", "")
                inc_dom = candidate.metadata_json.get("sender_domain", "")
                ex_hint = ex_meta.get("account_hint", "")
                inc_hint = candidate.metadata_json.get("account_hint", "")
                combined_text = (
                    f"{existing.merchant_raw_sanitized} {candidate.merchant_raw_sanitized} "
                    f"{ex_dom} {inc_dom} {ex_hint} {inc_hint}"
                )
                is_repayment = _has_keyword(combined_text, _CARD_REPAYMENT_KEYWORDS)
                is_topup = _has_keyword(combined_text, _EWALLET_TOPUP_KEYWORDS)
                is_explicit_transfer = (
                    existing.tx_type == "transfer"
                    or candidate.tx_type == "transfer"
                    or _has_keyword(combined_text, _CROSS_CURRENCY_TRANSFER_KEYWORDS)
                )

                if is_repayment or is_topup or is_explicit_transfer:
                    cat_slug = "card_repayment" if is_repayment else "internal_transfer"
                    group_id = uuid.uuid4()
                    self._apply_transfer_link(
                        existing=existing,
                        group_id=group_id,
                        existing_role="inflow" if inc_out else "outflow",
                        cat_id=cat_by_slug.get(cat_slug),
                        extra={"resolution_rule": "domestic_transfer_link"},
                    )
                    return ResolutionOutcome(
                        action="linked_transfer",
                        matched_tx_id=existing.id,
                        transfer_group_id=group_id,
                        override_tx_type="transfer",
                        override_category_slug=cat_slug,
                        override_status="auto_confirmed",
                        confidence=0.95,
                        used_llm_tie_breaker=False,
                        reason=f"domestic_{cat_slug}_link (dt={int(dt_delta_sec)}s)",
                        extra_metadata={
                            "transfer_role": "outflow" if inc_out else "inflow",
                            "paired_tx_id": str(existing.id),
                            "resolution_rule": f"domestic_{cat_slug}_link",
                        },
                    )

                # Different accounts, same amount, opposite direction, no keyword -> LLM tie-breaker
                if (
                    existing.account_id is not None
                    and candidate.account_id is not None
                    and existing.account_id != candidate.account_id
                    and dt_delta_sec <= 24 * 3600
                ):
                    decision, cost = await self._llm_tie_breaker(
                        existing=existing,
                        candidate=candidate,
                        context_kind="domestic_transfer",
                    )
                    if decision.relation == "internal_transfer" and decision.confidence >= 0.80:
                        group_id = uuid.uuid4()
                        self._apply_transfer_link(
                            existing=existing,
                            group_id=group_id,
                            existing_role="inflow" if inc_out else "outflow",
                            cat_id=cat_by_slug.get("internal_transfer"),
                            extra={"llm_reason": decision.reason},
                        )
                        return ResolutionOutcome(
                            action="linked_transfer",
                            matched_tx_id=existing.id,
                            transfer_group_id=group_id,
                            override_tx_type="transfer",
                            override_category_slug="internal_transfer",
                            override_status="auto_confirmed",
                            confidence=decision.confidence,
                            used_llm_tie_breaker=True,
                            llm_cost_usd=cost,
                            reason=f"llm_domestic_transfer: {decision.reason}",
                            extra_metadata={
                                "transfer_role": "outflow" if inc_out else "inflow",
                                "paired_tx_id": str(existing.id),
                                "resolution_rule": "llm_domestic_transfer",
                            },
                        )

        return None

    async def _check_single_leg_transfer(
        self,
        *,
        session: AsyncSession,
        candidate: ResolutionCandidate,
    ) -> ResolutionOutcome | None:
        """Tag clear single-leg credit-card repayments or tracked e-wallet charges as transfers."""
        if candidate.tx_type != "expense":
            return None

        blob = (
            f"{candidate.merchant_raw_sanitized} {candidate.metadata_json.get('account_hint', '')}"
        ).lower()

        if _has_keyword(blob, _CARD_REPAYMENT_KEYWORDS):
            # Only tag as repayment if clearly a bank debit / repayment phrasing
            repayment_strong = any(
                k in blob
                for k in (
                    "repayment",
                    "口座振替",
                    "引き落とし",
                    "thanh toán thẻ",
                    "trả nợ thẻ",
                    "card payment",
                )
            )
            if repayment_strong:
                return ResolutionOutcome(
                    action="single_leg_transfer",
                    override_tx_type="transfer",
                    override_category_slug="card_repayment",
                    confidence=0.90,
                    reason="single_leg_card_repayment",
                    extra_metadata={"transfer_role": "outflow"},
                )

        # If user tracks an e-wallet (PayPay / PASMO / Suica / MoMo) and this charges it
        if _has_keyword(blob, _EWALLET_TOPUP_KEYWORDS):
            ewallets = (
                (await session.execute(select(Account).where(Account.account_type == "e_wallet")))
                .scalars()
                .all()
            )
            for wallet in ewallets:
                w_name = wallet.name.lower()
                w_inst = (wallet.institution or "").lower()
                if (
                    (w_name and w_name in blob) or (w_inst and w_inst in blob)
                ) and candidate.account_id != wallet.id:
                    return ResolutionOutcome(
                        action="single_leg_transfer",
                        override_tx_type="transfer",
                        override_category_slug="internal_transfer",
                        confidence=0.90,
                        reason=f"single_leg_ewallet_topup:{wallet.name}",
                        extra_metadata={
                            "transfer_role": "outflow",
                            "target_wallet_account_id": str(wallet.id),
                        },
                    )

        return None

    @staticmethod
    def _apply_transfer_link(
        *,
        existing: Transaction,
        group_id: uuid.UUID,
        existing_role: str,
        cat_id: uuid.UUID | None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        existing.tx_type = "transfer"
        existing.transfer_group_id = group_id
        if cat_id is not None:
            existing.category_id = cat_id
        existing.status = "auto_confirmed"
        meta = dict(existing.metadata_json or {})
        meta["transfer_role"] = existing_role
        if extra:
            meta.update(extra)
        existing.metadata_json = meta

    async def _llm_tie_breaker(
        self,
        *,
        existing: Transaction,
        candidate: ResolutionCandidate,
        context_kind: str,
        extra_context: str = "",
    ) -> tuple[EntityResolutionDecision, Decimal]:
        """Stage 2 Tier 1 LLM tie-breaker for ambiguous candidate pairs only."""
        messages = [
            {
                "role": "system",
                "content": (
                    "You are AnFlow's Entity Resolution tie-breaker. Decide whether two sanitized "
                    "financial transactions represent:\n"
                    "- 'duplicate_merge': the exact same purchase recorded twice "
                    "(e.g., merchant receipt + card debit, or CSV + email).\n"
                    "- 'internal_transfer': two legs of an internal transfer, cross-currency "
                    "remittance, card repayment, or wallet top-up.\n"
                    "- 'distinct': two separate real-world transactions (e.g., two coffees).\n"
                    "Return strict JSON matching EntityResolutionDecision."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Context: {context_kind} {extra_context}\n"
                    f"Transaction A (existing): type={existing.tx_type}, "
                    f"amount={existing.amount_original} {existing.currency_original}, "
                    f"occurred_at={existing.occurred_at.isoformat()}, "
                    f"merchant={existing.merchant_raw_sanitized!r}, "
                    f"channel={existing.source_channel}\n"
                    f"Transaction B (incoming): type={candidate.tx_type}, "
                    f"amount={candidate.amount_original} {candidate.currency_original}, "
                    f"occurred_at={candidate.occurred_at.isoformat()}, "
                    f"merchant={candidate.merchant_raw_sanitized!r}, "
                    f"channel={candidate.source_channel}"
                ),
            },
        ]
        decision, result = await self._gateway.complete_structured(
            messages=messages,
            response_model=EntityResolutionDecision,
            tier=ModelTier.TIER_1_MULTIMODAL,
            span_name="entity_resolution_tie_breaker",
            metadata={
                "task": "entity_resolution_tie_breaker",
                "context_kind": context_kind,
            },
        )
        return decision, result.usage.estimated_cost_usd
