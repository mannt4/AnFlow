"""Pillar 2: Cross-Account Entity Resolution, 2-Axis Rail×Counterparty & Multi-Currency Dedup.

2-Stage Architecture:
- Stage 1 (Deterministic Candidate Blocking, $0): Fast RLS-scoped SQL (or preloaded in-memory)
  blocking by `user_id`, time window, and exact or FX-adjusted amount band (+/-5% fee tolerance).
- Stage 2 (Tier 1 LLM Tie-Breaker): Invoked ONLY for ambiguous candidate pairs; medium-confidence
  matches route cleanly to the 1-tap HITL queue.

2-Axis `PaymentRail × CounterpartyClass` Resolution:
- `(direct_debit | bank_transfer) × CARD_ISSUER` -> `transfer` / `card_repayment`
- `(direct_debit | bank_transfer | card_debit | wallet_charge) × EWALLET_OR_TRANSIT` ->
  `transfer` / `ewallet_topup` when target wallet/transit is tracked or co-uploaded;
  keeps `expense` / `transport` for untracked IC transit cards.
- `(direct_debit | bank_transfer) × INVESTMENT_SAVINGS` -> `transfer` / `investment_savings`
- `direct_debit × (BILLER_UTILITY_HOUSING_PUBLIC | UNKNOWN)` -> stays `expense` (NEVER forced to
  `card_repayment`).
- Small P2P settlements (`<= 30,000 JPY` / `<= 5,000,000 VND`, non-salary) -> `refund` /
  `p2p_settlement`; larger P2P inflows -> `needs_review`.
- Vietnam-Japan Remittances (Wise, Smiles, SBI Remit, DCOM / デイコミユニケーシヨンス).
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import Account, Category, Transaction
from app.ingestion.schemas import SourceChannel, TxType
from app.ingestion.zengin import normalize_zengin_descriptor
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

PaymentRail = Literal[
    "direct_debit",
    "bank_transfer",
    "card_debit",
    "wallet_charge",
    "p2p",
    "pos_purchase",
]

CounterpartyClass = Literal[
    "CARD_ISSUER",
    "EWALLET_OR_TRANSIT",
    "INVESTMENT_SAVINGS",
    "REMITTANCE_PROVIDER",
    "BILLER_UTILITY_HOUSING_PUBLIC",
    "UNKNOWN",
]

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

# --- Axis 1: PaymentRail indicators ---
_DIRECT_DEBIT_RE = re.compile(
    r"(?:口座振替|自動振替|自振|引き落とし|引落|direct\s+debit|auto\s+debit|"
    r"trích\s+nợ\s+tự\s+động|trich\s+no\s+tu\s+dong)",
    re.IGNORECASE,
)
_BANK_TRANSFER_RE = re.compile(
    r"(?:振込|振替|ibft|napas|mbvcb|chuyển\s+khoản|chuyen\s+khoan|chuyển\s+tiền|chuyen\s+tien|"
    r"wire\s+transfer|swift|海外送金|外国送金|internal\s+transfer|self\s+transfer|口座間振替|"
    r"remittance|\bremit\b|card\s+repayment|"
    r"thanh\s+toán\s+(?:dư\s+nợ\s+|sao\s+kê\s+)?thẻ|thanh\s+toan\s+(?:du\s+no\s+|sao\s+ke\s+)?the|"
    r"trả\s+nợ\s+thẻ|tra\s+no\s+the)",
    re.IGNORECASE,
)
_CARD_DEBIT_RE = re.compile(
    r"(?:デビット|\bdebit\b|passthrough_card|card_purchase|カード利用)",
    re.IGNORECASE,
)
_WALLET_CHARGE_RE = re.compile(
    r"(?:チャージ|top[- ]?up|topup|wallet_charge|カード\s*モバイル|nạp\s+ví|nap\s+vi|"
    r"nạp\s+tiền|nap\s+tien|wallet\s+charge)",
    re.IGNORECASE,
)
_P2P_RAIL_RE = re.compile(
    r"(?:money\s+received|money\s+sent|送った|受け取った|送る|受け取る|\bp2p\b|chia\s+tiền|chia\s+tien|split\s+bill|"
    r"chuyen\s+tien\s+qua\s+momo)",
    re.IGNORECASE,
)

# --- Axis 2: CounterpartyClass indicators ---
_CARD_ISSUER_RE = re.compile(
    r"(?:paypay\s*card|paypay\s*カ[ー\-−]ド|ペイペイ\s*カ[ー\-−]ド|"
    r"rakuten\s*card|楽天カ[ー\-−]ド|ラクテンカ[ー\-−]ド|"
    r"smbc\s*card|三井住友カ[ー\-−]ド|イオンカ[ー\-−]ド|エポスカ[ー\-−]ド|"
    r"ビューカ[ー\-−]ド|dカ[ー\-−]ド|au\s*payカ[ー\-−]ド|"
    r"クレジット(?:カ[ー\-−]ド)?|credit\s+card|card\s+repayment|card\s+payment|"
    r"thanh\s+toán\s+(?:dư\s+nợ\s+|sao\s+kê\s+)?thẻ|thanh\s+toan\s+(?:du\s+no\s+|sao\s+ke\s+)?the|"
    r"trả\s+nợ\s+thẻ|tra\s+no\s+the|thẻ\s+tín\s+dụng|the\s+tin\s+dung|"
    r"trích\s+nợ\s+tự\s+động\s+thẻ|trich\s+no\s+tu\s+dong\s+the|"
    r"\bjcb\b|\bamex\b|\bdiners\b|\bvpass\b|"
    r"オリコ|セゾンカ[ー\-−]ド|ジャックス|カ[ー\-−]ドサ[ー\-−]ビ)",
    re.IGNORECASE,
)

_EWALLET_BRAND_TOKENS: tuple[tuple[str, str], ...] = (
    ("paypay", "PayPay"),
    ("ペイペイ", "PayPay"),
    ("momo", "MoMo"),
    ("zalopay", "ZaloPay"),
    ("shopeepay", "ShopeePay"),
    ("vnpay", "VNPay"),
    ("line pay", "LINE Pay"),
    ("merpay", "Merpay"),
)
_IC_TRANSIT_BRAND_TOKENS: tuple[tuple[str, str], ...] = (
    ("pasmo", "PASMO"),
    ("パスモ", "PASMO"),
    ("mobile p", "PASMO"),
    ("モバイルp", "PASMO"),
    ("suica", "Suica"),
    ("スイカ", "Suica"),
    ("smart su", "Suica"),
    ("スマートsu", "Suica"),
    ("icoca", "ICOCA"),
)

_INVESTMENT_SAVINGS_RE = re.compile(
    r"(?:証券|シヨウケン|ショウケン|\bnisa\b|つみたて|積立|\bideco\b|定期預金|投資信託|"
    r"tiết\s+kiệm|tiet\s+kiem|tích\s+lũy|tich\s+luy|gửi\s+tiết\s+kiệm|"
    r"chứng\s+khoán|chung\s+khoan|\bvndirect\b|\bssi\b|\btcbs\b|\bvps\b|"
    r"finhay|tikop|dragon\s+capital|vanguard|fidelity)",
    re.IGNORECASE,
)

_REMITTANCE_PROVIDER_RE = re.compile(
    r"(?:\bwise\b|transferwise|ワイズ|\bsmiles\b|sbi\s*remit|sbiレミット|\bdcom\b|"
    r"ディコミュニケ[ー\-−]ションズ|デイコミ[ユュ]ニケ[ー\-−]シ[ヨョ]ンス|kyodai|キョウダイ|"
    r"western\s+union|remitly|worldremit|海外送金|外国送金|kiều\s+hối|kieu\s+hoi|仕送り)",
    re.IGNORECASE,
)

_BILLER_UTILITY_HOUSING_RE = re.compile(
    r"(?:水道局|下水道|電力|ガス|電気|東京電力|東京ガス|tepco|octopus\s+energy|"
    r"\bnhk\b|docomo|ドコモ|softbank|ソフトバンク|kddi|rakuten\s+mobile|楽天モバイル|"
    r"iijmio|ahamo|povo|linemo|\bntt\b|家賃|賃料|管理費|共益費|suumo|"
    r"税金|区民税|市民税|住民税|国民健康保険|年金|"
    r"cấp\s+nước|cap\s+nuoc|điện\s+lực|dien\s+luc|\bevn\b|sawaco|"
    r"viettel|vnpt|fpt\s+telecom|mobifone|vinaphone)",
    re.IGNORECASE,
)

_SALARY_GUARD_RE = re.compile(
    r"(?:salary|payroll|lương|luong|給与|給料|キユウヨ|キュウヨ|月給|賞与|bonus|thưởng|利息|tra\s+lai)",
    re.IGNORECASE,
)

_CROSS_CURRENCY_TRANSFER_KEYWORDS: tuple[str, ...] = (
    "wise",
    "transferwise",
    "smiles",
    "sbi remit",
    "dcom",
    "ディコミュニケーションズ",
    "デイコミユニケーシヨンス",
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

# P2P small split-bill settlement ceilings
_P2P_MAX_THRESHOLDS: dict[str, Decimal] = {
    "JPY": Decimal("30000"),
    "VND": Decimal("5000000"),
    "USD": Decimal("200"),
    "EUR": Decimal("200"),
}

# P2P outflow 1-tap role-review threshold (above this, surface in ambiguous_role_merchants)
_P2P_OUTFLOW_REVIEW_THRESHOLDS: dict[str, Decimal] = {
    "JPY": Decimal("5000"),
    "VND": Decimal("1000000"),
    "USD": Decimal("50"),
    "EUR": Decimal("50"),
}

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


@dataclass(slots=True)
class RailCounterpartyAnalysis:
    """Result of 2-axis `PaymentRail × CounterpartyClass` classification."""

    rail: PaymentRail
    counterparty: CounterpartyClass
    target_wallet_name: str | None = None
    is_ic_transit: bool = False
    remittance_provider: str | None = None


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


# ---------------------------------------------------------------------------
# 2-Axis `PaymentRail × CounterpartyClass` Classifier ($0)
# ---------------------------------------------------------------------------


def _build_full_context_blob(
    *,
    merchant: str,
    merchant_normalized: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Build `(merchant_plus_note_nfkc, full_blob_nfkc)` after Zengin normalization."""
    meta = metadata or {}
    z_m = normalize_zengin_descriptor(merchant or "")
    z_n = normalize_zengin_descriptor(merchant_normalized or "") if merchant_normalized else None
    parts = [
        z_m.original_nfkc,
        z_m.core_merchant,
        z_m.normalized_for_matching,
        z_n.normalized_for_matching if z_n else "",
        str(meta.get("note") or ""),
        str(meta.get("record_type") or ""),
        str(meta.get("rail_prefix") or ""),
        str(meta.get("funding_rail") or ""),
        str(meta.get("funding_source_hint") or ""),
    ]
    merchant_note_blob = unicodedata.normalize("NFKC", " ".join(p for p in parts if p)).strip()
    full_parts = [
        merchant_note_blob,
        str(meta.get("account_hint") or ""),
        str(meta.get("sender_domain") or ""),
    ]
    full_blob = unicodedata.normalize("NFKC", " ".join(p for p in full_parts if p)).strip()
    return merchant_note_blob, full_blob


def classify_rail_and_counterparty(
    *,
    merchant: str,
    merchant_normalized: str | None = None,
    metadata: dict[str, Any] | None = None,
    user_accounts: list[Account] | None = None,
) -> RailCounterpartyAnalysis:
    """Deterministically classify `(PaymentRail, CounterpartyClass)` from NFKC full context."""
    meta = metadata or {}
    merch_blob, full_blob = _build_full_context_blob(
        merchant=merchant,
        merchant_normalized=merchant_normalized,
        metadata=meta,
    )
    merch_low = merch_blob.lower()
    full_low = full_blob.lower()
    funding_rail = str(meta.get("funding_rail") or "").lower()
    record_type = str(meta.get("record_type") or "").lower()

    # 1. Axis 1: PaymentRail
    rail: PaymentRail = "pos_purchase"
    if funding_rail == "wallet_charge" or _WALLET_CHARGE_RE.search(merch_blob):
        rail = "wallet_charge"
    elif _P2P_RAIL_RE.search(merch_blob) or record_type in (
        "money received",
        "money sent",
        "送った",
        "受け取った",
        "送る",
        "受け取る",
    ):
        rail = "p2p"
    elif _DIRECT_DEBIT_RE.search(merch_blob):
        rail = "direct_debit"
    elif _BANK_TRANSFER_RE.search(merch_blob) or _REMITTANCE_PROVIDER_RE.search(merch_blob):
        rail = "bank_transfer"
    elif funding_rail == "passthrough_card" or _CARD_DEBIT_RE.search(merch_blob):
        rail = "card_debit"

    # 2. Axis 2: CounterpartyClass (check merchant+note+record_type first so passthrough
    #    payments like `7-Eleven` via `PayPay Card` don't get misclassified as `CARD_ISSUER`!)
    is_passthrough_pos = funding_rail == "passthrough_card" and not _WALLET_CHARGE_RE.search(
        merch_blob
    )

    # 2a. Investment / Savings (`*証券`, `*シヨウケン`, `NISA`, `つみたて`, `tiết kiệm`, ...)
    if _INVESTMENT_SAVINGS_RE.search(merch_blob):
        return RailCounterpartyAnalysis(rail=rail, counterparty="INVESTMENT_SAVINGS")

    # 2b. Credit Card Issuer (repayment counterparty, NOT passthrough POS or wallet top-up!)
    if not is_passthrough_pos and rail != "wallet_charge" and _CARD_ISSUER_RE.search(merch_blob):
        return RailCounterpartyAnalysis(rail=rail, counterparty="CARD_ISSUER")

    # Also check user's registered `credit_card` accounts if merchant mentions that card directly
    if not is_passthrough_pos and user_accounts and rail in ("direct_debit", "bank_transfer"):
        for acct in user_accounts:
            if acct.account_type != "credit_card":
                continue
            a_name = unicodedata.normalize("NFKC", acct.name).lower()
            a_inst = unicodedata.normalize("NFKC", acct.institution or "").lower()
            if (a_name and len(a_name) >= 4 and a_name in merch_low) or (
                a_inst and len(a_inst) >= 4 and a_inst in merch_low
            ):
                return RailCounterpartyAnalysis(rail=rail, counterparty="CARD_ISSUER")

    # 2c. Remittance Providers (Wise, Smiles, SBI Remit, DCOM)
    if _REMITTANCE_PROVIDER_RE.search(merch_blob):
        prov = "Remittance"
        if "wise" in merch_low or "transferwise" in merch_low or "ワイズ" in merch_blob:
            prov = "Wise"
        elif (
            "dcom" in merch_low
            or "ディコミュニケーションズ" in merch_blob
            or "デイコミユニケーシヨンス" in merch_blob
        ):
            prov = "DCOM"
        elif "sbi" in merch_low:
            prov = "SBI Remit"
        elif "smiles" in merch_low:
            prov = "Smiles"
        return RailCounterpartyAnalysis(
            rail=rail,
            counterparty="REMITTANCE_PROVIDER",
            remittance_provider=prov,
        )

    # 2d. E-Wallet or IC Transit Top-Up target
    # Strip explicit `paypay card` / `ペイペイカード` before matching PayPay e-wallet!
    merch_no_pp_card = re.sub(
        r"paypay\s*card|paypay\s*カ[ー\-−]ド|ペイペイ\s*カ[ー\-−]ド", " ", merch_low
    )
    for tok, w_name in _IC_TRANSIT_BRAND_TOKENS:
        if tok in merch_no_pp_card:
            return RailCounterpartyAnalysis(
                rail=rail,
                counterparty="EWALLET_OR_TRANSIT",
                target_wallet_name=w_name,
                is_ic_transit=True,
            )

    # Only match e-wallet as counterparty on charge/debit/transfer rails (NOT regular POS store
    # purchases paid via PayPay Balance where account_hint="PayPay"!)
    if rail in ("direct_debit", "bank_transfer", "card_debit", "wallet_charge"):
        for tok, w_name in _EWALLET_BRAND_TOKENS:
            if tok in merch_no_pp_card or (rail == "wallet_charge" and tok in full_low):
                return RailCounterpartyAnalysis(
                    rail=rail,
                    counterparty="EWALLET_OR_TRANSIT",
                    target_wallet_name=w_name,
                    is_ic_transit=False,
                )

    # 2e. Biller / Utility / Housing / Public Agency (NEVER becomes card_repayment!)
    if _BILLER_UTILITY_HOUSING_RE.search(merch_blob):
        return RailCounterpartyAnalysis(rail=rail, counterparty="BILLER_UTILITY_HOUSING_PUBLIC")

    return RailCounterpartyAnalysis(rail=rail, counterparty="UNKNOWN")


def resolve_single_leg_semantics(
    *,
    tx_type: TxType,
    amount: Decimal,
    currency: str,
    merchant: str,
    merchant_normalized: str | None = None,
    metadata: dict[str, Any] | None = None,
    account_id: uuid.UUID | None = None,
    user_accounts: list[Account] | None = None,
    session_institutions: set[str] | None = None,
) -> ResolutionOutcome | None:
    """Apply 2-axis `PaymentRail × CounterpartyClass`, P2P & Remittance rules to a single leg."""
    meta = metadata or {}
    if meta.get("clarification_locked"):
        return None
    analysis = classify_rail_and_counterparty(
        merchant=merchant,
        merchant_normalized=merchant_normalized,
        metadata=meta,
        user_accounts=user_accounts,
    )
    merch_blob, _ = _build_full_context_blob(
        merchant=merchant, merchant_normalized=merchant_normalized, metadata=meta
    )
    ccy = currency.upper()
    tracked_insts: set[str] = {s.lower() for s in (session_institutions or set())}
    if user_accounts:
        for acct in user_accounts:
            if acct.account_type == "e_wallet":
                tracked_insts.add(acct.name.lower())
                if acct.institution:
                    tracked_insts.add(acct.institution.lower())

    # 1. `(direct_debit | bank_transfer) × CARD_ISSUER` -> `transfer` / `card_repayment`
    if (
        tx_type == "expense"
        and analysis.rail in ("direct_debit", "bank_transfer")
        and analysis.counterparty == "CARD_ISSUER"
    ):
        return ResolutionOutcome(
            action="single_leg_transfer",
            override_tx_type="transfer",
            override_category_slug="card_repayment",
            confidence=0.93,
            reason=f"rail_counterparty:{analysis.rail}_x_CARD_ISSUER",
            extra_metadata={
                "transfer_role": "outflow",
                "payment_rail": analysis.rail,
                "counterparty_class": analysis.counterparty,
            },
        )

    # 2. Investment / Savings outflows (`*証券`, `NISA`, `つみたて`, `定期預金`, `tiết kiệm online`)
    if tx_type == "expense" and analysis.counterparty == "INVESTMENT_SAVINGS":
        return ResolutionOutcome(
            action="single_leg_transfer",
            override_tx_type="transfer",
            override_category_slug="investment_savings",
            confidence=0.94,
            reason=f"rail_counterparty:{analysis.rail}_x_INVESTMENT_SAVINGS",
            extra_metadata={
                "transfer_role": "outflow",
                "payment_rail": analysis.rail,
                "counterparty_class": analysis.counterparty,
            },
        )

    # 3. `(direct_debit | bank_transfer | card_debit | wallet_charge) × EWALLET_OR_TRANSIT`
    if (
        analysis.rail in ("direct_debit", "bank_transfer", "card_debit", "wallet_charge")
        and analysis.counterparty == "EWALLET_OR_TRANSIT"
    ):
        w_name = (analysis.target_wallet_name or "").lower()
        target_wallet_acct = next(
            (
                a
                for a in (user_accounts or [])
                if a.account_type == "e_wallet"
                and w_name
                and (
                    w_name in a.name.lower() or w_name in (a.institution or "").lower()
                )
            ),
            None,
        )
        is_tracked = (
            target_wallet_acct is not None
            or (w_name and any(w_name in inst or inst in w_name for inst in tracked_insts))
        )

        # Inflow leg on the e-wallet/transit card itself (`Top-Up`, `PASMO カード モバイル +3000`)
        if tx_type == "income" and analysis.rail == "wallet_charge":
            return ResolutionOutcome(
                action="single_leg_transfer",
                override_tx_type="transfer",
                override_category_slug="ewallet_topup",
                confidence=0.93,
                reason=f"wallet_charge_inflow:{analysis.target_wallet_name or 'ewallet'}",
                extra_metadata={
                    "transfer_role": "inflow",
                    "payment_rail": analysis.rail,
                    "counterparty_class": analysis.counterparty,
                },
            )

        # Outflow leg from bank/card into an e-wallet or IC transit card
        if tx_type == "expense":
            if (
                analysis.is_ic_transit
                and str(meta.get("transit_ic_mode") or "").lower() == "topup_as_transport"
            ):
                return ResolutionOutcome(
                    action="none",
                    override_tx_type="expense",
                    override_category_slug="transport",
                    confidence=0.92,
                    reason=f"topup_as_transport_ic_transit:{analysis.target_wallet_name}",
                    extra_metadata={
                        "payment_rail": analysis.rail,
                        "counterparty_class": analysis.counterparty,
                        "transit_ic_mode": "topup_as_transport",
                    },
                )
            if is_tracked and (target_wallet_acct is None or account_id != target_wallet_acct.id):
                extra: dict[str, Any] = {
                    "transfer_role": "outflow",
                    "payment_rail": analysis.rail,
                    "counterparty_class": analysis.counterparty,
                }
                if target_wallet_acct is not None:
                    extra["target_wallet_account_id"] = str(target_wallet_acct.id)
                return ResolutionOutcome(
                    action="single_leg_transfer",
                    override_tx_type="transfer",
                    override_category_slug="ewallet_topup",
                    confidence=0.92,
                    reason=f"tracked_ewallet_topup:{analysis.target_wallet_name or 'ewallet'}",
                    extra_metadata=extra,
                )
            # Untracked IC transit charge (PASMO/Suica not tracked separately) -> expense/transport!
            if analysis.is_ic_transit:
                return ResolutionOutcome(
                    action="none",
                    override_tx_type="expense",
                    override_category_slug="transport",
                    confidence=0.91,
                    reason=f"untracked_ic_transit_expense:{analysis.target_wallet_name}",
                    extra_metadata={
                        "payment_rail": analysis.rail,
                        "counterparty_class": analysis.counterparty,
                    },
                )

    # 4. `direct_debit × (BILLER_UTILITY_HOUSING_PUBLIC | UNKNOWN)` -> explicitly stay `expense`!
    if (
        tx_type == "expense"
        and analysis.rail == "direct_debit"
        and analysis.counterparty in ("BILLER_UTILITY_HOUSING_PUBLIC", "UNKNOWN")
    ):
        return None

    # 5. Small P2P split-bill inflows (`Money Received`, MoMo P2P, IBFT small split)
    is_p2p_inflow = (
        tx_type == "income"
        and not _SALARY_GUARD_RE.search(merch_blob)
        and (
            analysis.rail == "p2p"
            or (
                analysis.rail == "bank_transfer"
                and bool(
                    re.search(
                        r"\b(?:ibft|chuyen\s+tien|chuyển\s+tiền)\b",
                        merch_blob,
                        re.IGNORECASE,
                    )
                )
                and not _REMITTANCE_PROVIDER_RE.search(merch_blob)
            )
        )
    )
    if is_p2p_inflow:
        max_small = _P2P_MAX_THRESHOLDS.get(ccy, Decimal("200"))
        if amount <= max_small:
            return ResolutionOutcome(
                action="none",
                override_tx_type="refund",
                override_category_slug="p2p_settlement",
                override_status="auto_confirmed",
                confidence=0.88,
                reason=f"small_p2p_settlement_refund ({amount} {ccy} <= {max_small})",
                extra_metadata={
                    "payment_rail": analysis.rail,
                    "p2p_settlement": True,
                    "p2p_direction": "inflow",
                },
            )
        return ResolutionOutcome(
            action="none",
            override_status="needs_review",
            confidence=0.55,
            reason=f"large_p2p_inflow_needs_review ({amount} {ccy} > {max_small})",
            extra_metadata={
                "payment_rail": analysis.rail,
                "large_p2p_inflow": True,
                "p2p_direction": "inflow",
            },
        )

    # 5b. Symmetric P2P outflows (`Money Sent`, MoMo P2P sent -> transfer / p2p_settlement)
    rec_low = str(meta.get("record_type") or "").strip().lower()
    is_p2p_outflow = (
        tx_type in ("expense", "transfer")
        and analysis.rail == "p2p"
        and rec_low not in ("money received", "受け取った", "受け取る")
        and str(meta.get("p2p_direction") or "").lower() != "inflow"
        and not _REMITTANCE_PROVIDER_RE.search(merch_blob)
    )
    if is_p2p_outflow:
        review_thr = _P2P_OUTFLOW_REVIEW_THRESHOLDS.get(ccy, Decimal("50"))
        needs_role_check = amount > review_thr
        return ResolutionOutcome(
            action="single_leg_transfer",
            override_tx_type="transfer",
            override_category_slug="p2p_settlement",
            override_status="needs_review" if needs_role_check else "auto_confirmed",
            confidence=0.72 if needs_role_check else 0.88,
            reason=(
                f"p2p_outflow_large_needs_role_review ({amount} {ccy} > {review_thr})"
                if needs_role_check
                else f"p2p_outflow_settlement ({amount} {ccy} <= {review_thr})"
            ),
            extra_metadata={
                "payment_rail": "p2p",
                "p2p_settlement": True,
                "p2p_direction": "outflow",
            },
        )

    # 6. Single-leg Vietnam-Japan remittance outflow (DCOM, Smiles, SBI Remit, Wise when unpaired)
    if tx_type == "expense" and analysis.counterparty == "REMITTANCE_PROVIDER":
        return ResolutionOutcome(
            action="none",
            override_category_slug="family_support",
            confidence=0.89,
            reason=f"remittance_provider_outflow:{analysis.remittance_provider}",
            extra_metadata={
                "payment_rail": analysis.rail,
                "counterparty_class": analysis.counterparty,
                "remittance_provider": analysis.remittance_provider,
            },
        )

    return None


# ---------------------------------------------------------------------------
# Similarity & Evidence Helpers
# ---------------------------------------------------------------------------


def _normalize_tokens(text: str) -> set[str]:
    lowered = unicodedata.normalize("NFKC", text or "").lower().strip()
    raw_tokens = [t for t in _TOKEN_SPLIT_RE.split(lowered) if len(t) >= 2]
    filtered = {t for t in raw_tokens if t not in _STOP_TOKENS}
    return filtered or set(raw_tokens)


def _merchant_similarity(a: str, b: str) -> float:
    """Compute hybrid token + character 3-gram similarity in [0.0, 1.0]."""
    norm_a = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", a or "").lower()).strip()
    norm_b = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", b or "").lower()).strip()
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

    if metadata.get("is_receipt") is True or metadata.get("doc_kind") == "receipt":
        return "receipt"
    if metadata.get("items") or metadata.get("order_id") or metadata.get("receipt_no"):
        return "receipt"

    domain = str(metadata.get("sender_domain") or "").lower()
    if any(tok in domain for tok in _BANK_CARD_DOMAIN_TOKENS):
        return "bank_card"
    if any(tok in domain for tok in _RECEIPT_DOMAIN_TOKENS):
        return "receipt"

    lower_m = (merchant or "").lower()
    if "receipt" in lower_m and "card" not in lower_m:
        return "receipt"

    return "bank_card"


def _is_date_only(dt: datetime, metadata: dict[str, Any]) -> bool:
    return bool(metadata.get("time_estimated")) or (
        dt.hour == 0 and dt.minute == 0 and dt.second == 0
    )


def _merge_richer_metadata(primary: Transaction, incoming: ResolutionCandidate) -> None:
    """Preserve the richer merchant description, line items, and account link on `primary`."""
    prim_meta = dict(primary.metadata_json or {})
    inc_meta = dict(incoming.metadata_json or {})

    for key in (
        "items",
        "line_items",
        "order_id",
        "receipt_no",
        "receipt_details",
        "note",
        "split_tender",
        "points_redeemed_amount",
        "cash_or_card_amount",
        "overseas_amount",
        "overseas_currency",
        "row_balance_after",
    ):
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
    lowered = unicodedata.normalize("NFKC", text or "").lower()
    return any(kw in lowered for kw in keywords)


# ---------------------------------------------------------------------------
# Entity Resolution Engine
# ---------------------------------------------------------------------------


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
        preloaded_existing_rows: list[Transaction] | None = None,
        preloaded_accounts: list[Account] | None = None,
        preloaded_cat_by_slug: dict[str, uuid.UUID] | None = None,
        session_institutions: set[str] | None = None,
    ) -> ResolutionOutcome:
        """Resolve incoming transaction against existing RLS-scoped user transactions."""
        if candidate.tx_type == "adjustment" or candidate.source_channel == "reconciliation":
            return ResolutionOutcome(action="none", reason="reconciliation_exempt")

        # Stage 1: Load active (non-merged) candidate transactions in +/- 72h window
        window_start = candidate.occurred_at - timedelta(hours=72)
        window_end = candidate.occurred_at + timedelta(hours=72)

        if preloaded_existing_rows is not None:
            existing_rows = [
                tx
                for tx in preloaded_existing_rows
                if tx.status != "merged_duplicate"
                and window_start <= tx.occurred_at <= window_end
            ]
        else:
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

        if preloaded_cat_by_slug is not None:
            cat_by_slug = preloaded_cat_by_slug
        else:
            cat_rows = (await session.execute(select(Category))).scalars().all()
            cat_by_slug = {c.slug: c.id for c in cat_rows}

        if preloaded_accounts is not None:
            user_accounts = preloaded_accounts
        else:
            user_accounts = list((await session.execute(select(Account))).scalars().all())

        # Pass 1: Duplicate / Receipt+Card / Batch-vs-Email / CSV-vs-Screenshot Dedup Detection
        dedup_outcome = await self._check_duplicate_candidates(
            existing_rows=existing_rows,
            candidate=candidate,
        )
        if dedup_outcome is not None:
            return dedup_outcome

        # Pass 2: Cross-Currency Internal Transfer & Domestic Repayment/Top-Up/Investment
        transfer_outcome = await self._check_transfer_candidates(
            session=session,
            existing_rows=existing_rows,
            candidate=candidate,
            cat_by_slug=cat_by_slug,
            user_accounts=user_accounts,
        )
        if transfer_outcome is not None:
            return transfer_outcome

        # Pass 3: Single-leg 2-Axis `PaymentRail × CounterpartyClass` / P2P / Remittance
        single_leg = resolve_single_leg_semantics(
            tx_type=candidate.tx_type,
            amount=candidate.amount_original,
            currency=candidate.currency_original,
            merchant=candidate.merchant_raw_sanitized,
            merchant_normalized=candidate.merchant_normalized,
            metadata=candidate.metadata_json,
            account_id=candidate.account_id,
            user_accounts=user_accounts,
            session_institutions=session_institutions,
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
        inc_batch_id = candidate.metadata_json.get("source_batch_id")

        for existing in existing_rows:
            ex_meta = dict(existing.metadata_json or {})

            # HARD INVARIANT: NEVER merge 2 rows from the exact same `source_batch_id`!
            # Preserves e.g. 4 identical `-230` bus rides on `10/29` or 2 identical coffees.
            if inc_batch_id and ex_meta.get("source_batch_id") == inc_batch_id:
                continue

            if existing.currency_original.upper() != candidate.currency_original.upper():
                continue
            if Decimal(existing.amount_original) != candidate.amount_original:
                continue
            if existing.tx_type != candidate.tx_type:
                continue

            ex_role = _classify_evidence_role(
                source_channel=existing.source_channel,
                metadata=ex_meta,
                merchant=existing.merchant_raw_sanitized,
            )

            dt_delta_sec = abs((candidate.occurred_at - existing.occurred_at).total_seconds())
            same_day_date_only = (
                _is_date_only(candidate.occurred_at, candidate.metadata_json)
                or _is_date_only(existing.occurred_at, ex_meta)
            ) and dt_delta_sec <= 86400

            # NEGATIVE NEAR-DUPLICATE GUARD:
            # Two distinct purchases on the same non-receipt channel (e.g., two coffees 20 mins
            # apart on the same card) MUST NEVER merge!
            # Cross-batch screenshot overlap (different source_batch_id with matching balance/ref)
            # or cross-channel CSV <-> Screenshot overlap IS eligible.
            if inc_role == ex_role and inc_role in (
                "bank_card",
                "manual",
                "receipt",
                "statement_history",
            ):
                is_cross_history = (
                    inc_role == "statement_history"
                    and existing.source_channel != candidate.source_channel
                )
                is_distinct_screenshot_overlap = (
                    inc_role == "statement_history"
                    and existing.source_channel == "batch_screenshot"
                    and candidate.source_channel == "batch_screenshot"
                    and inc_batch_id is not None
                    and ex_meta.get("source_batch_id") is not None
                    and inc_batch_id != ex_meta.get("source_batch_id")
                    and (
                        (
                            ex_meta.get("row_balance_after") is not None
                            and ex_meta.get("row_balance_after")
                            == candidate.metadata_json.get("row_balance_after")
                        )
                        or (
                            ex_meta.get("raw_ref_code") is not None
                            and ex_meta.get("raw_ref_code")
                            == candidate.metadata_json.get("raw_ref_code")
                        )
                    )
                )
                if not (is_cross_history or is_distinct_screenshot_overlap):
                    continue

            is_receipt_pair = (inc_role == "receipt" and ex_role != "receipt") or (
                ex_role == "receipt" and inc_role != "receipt"
            )
            is_history_vs_other = (
                inc_role == "statement_history"
                and ex_role in ("bank_card", "receipt", "manual", "statement_history")
                and (
                    existing.source_channel != candidate.source_channel
                    or (
                        inc_batch_id is not None
                        and ex_meta.get("source_batch_id") is not None
                        and inc_batch_id != ex_meta.get("source_batch_id")
                    )
                )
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

            if is_receipt_pair and int(ex_meta.get("merged_receipt_count", 0)) >= 1:
                continue

            if is_receipt_pair:
                max_window_sec = 48 * 3600
            elif is_history_vs_other:
                max_window_sec = 24 * 3600 if same_day_date_only else 12 * 3600
            else:
                max_window_sec = 4 * 3600

            if dt_delta_sec > max_window_sec:
                continue

            sim = _merchant_similarity(
                existing.merchant_normalized or existing.merchant_raw_sanitized,
                candidate.merchant_normalized or candidate.merchant_raw_sanitized,
            )

            # High-confidence deterministic merge ($0 LLM)
            exact_ref_match = bool(
                ex_meta.get("raw_ref_code")
                and ex_meta.get("raw_ref_code") == candidate.metadata_json.get("raw_ref_code")
            )
            if sim >= 0.45 or exact_ref_match:
                _merge_richer_metadata(existing, candidate)
                return ResolutionOutcome(
                    action="merged_duplicate",
                    matched_tx_id=existing.id,
                    primary_tx_id=existing.id,
                    override_status="merged_duplicate",
                    confidence=round(
                        min(0.99, 0.78 + max(sim, 0.90 if exact_ref_match else 0.0) * 0.21), 4
                    ),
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
        user_accounts: list[Account],
    ) -> ResolutionOutcome | None:
        inc_out = _is_outflow(candidate.tx_type, candidate.metadata_json)
        inc_in = _is_inflow(candidate.tx_type, candidate.metadata_json)
        if not (inc_out or inc_in):
            return None

        tolerance = Decimal(str(self._settings.fx_transfer_tolerance_pct))
        inc_rc = classify_rail_and_counterparty(
            merchant=candidate.merchant_raw_sanitized,
            merchant_normalized=candidate.merchant_normalized,
            metadata=candidate.metadata_json,
            user_accounts=user_accounts,
        )

        for existing in existing_rows:
            if existing.transfer_group_id is not None:
                continue

            ex_meta = dict(existing.metadata_json or {})
            ex_out = _is_outflow(existing.tx_type, ex_meta)
            ex_in = _is_inflow(existing.tx_type, ex_meta)

            if not ((inc_out and ex_in) or (inc_in and ex_out)):
                continue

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
                if fx_quote.fx_unverified or expected_in <= Decimal("0"):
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
                # Domestic repayment, e-wallet/transit top-up, investment, or internal transfer
                if dt_delta_sec > 72 * 3600:
                    continue
                ex_amt = Decimal(existing.amount_original)
                inc_amt = candidate.amount_original
                if ex_amt <= Decimal("0"):
                    continue
                diff_pct = abs(inc_amt - ex_amt) / ex_amt
                if diff_pct > Decimal("0.01"):
                    continue

                ex_rc = classify_rail_and_counterparty(
                    merchant=existing.merchant_raw_sanitized,
                    merchant_normalized=existing.merchant_normalized,
                    metadata=ex_meta,
                    user_accounts=user_accounts,
                )

                ex_dom = ex_meta.get("sender_domain", "")
                inc_dom = candidate.metadata_json.get("sender_domain", "")
                ex_hint = ex_meta.get("account_hint", "")
                inc_hint = candidate.metadata_json.get("account_hint", "")
                combined_text = (
                    f"{existing.merchant_raw_sanitized} {candidate.merchant_raw_sanitized} "
                    f"{ex_dom} {inc_dom} {ex_hint} {inc_hint}"
                )

                is_repayment = (
                    ex_rc.counterparty == "CARD_ISSUER" or inc_rc.counterparty == "CARD_ISSUER"
                )
                is_topup = (
                    ex_rc.counterparty == "EWALLET_OR_TRANSIT"
                    or inc_rc.counterparty == "EWALLET_OR_TRANSIT"
                    or ex_rc.rail == "wallet_charge"
                    or inc_rc.rail == "wallet_charge"
                )
                is_invest = (
                    ex_rc.counterparty == "INVESTMENT_SAVINGS"
                    or inc_rc.counterparty == "INVESTMENT_SAVINGS"
                )
                is_explicit_transfer = (
                    existing.tx_type == "transfer"
                    or candidate.tx_type == "transfer"
                    or _has_keyword(combined_text, _CROSS_CURRENCY_TRANSFER_KEYWORDS)
                )

                if is_repayment or is_topup or is_invest or is_explicit_transfer:
                    if is_repayment:
                        cat_slug = "card_repayment"
                    elif is_topup:
                        cat_slug = "ewallet_topup"
                    elif is_invest:
                        cat_slug = "investment_savings"
                    else:
                        cat_slug = "internal_transfer"
                    group_id = uuid.uuid4()
                    self._apply_transfer_link(
                        existing=existing,
                        group_id=group_id,
                        existing_role="inflow" if inc_out else "outflow",
                        cat_id=cat_by_slug.get(cat_slug) or cat_by_slug.get("internal_transfer"),
                        extra={"resolution_rule": f"domestic_{cat_slug}_link"},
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
