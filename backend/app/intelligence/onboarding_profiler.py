"""Pure-Python Deterministic Statement Analyzer & Financial Math Helpers for Onboarding.

Core Guarantees:
- 0% LLM Arithmetic: median income, payday mode, recurring fixed obligations,
  observed monthly investment savings, and calibrated savings presets
  (`relaxed` / `balanced` / `ambitious`) are computed deterministically using `Decimal`.
- Tier 0 Privacy & Zero Raw-File Retention: CSV/PDF bytes live only in RAM during
  extraction; every merchant & note is scrubbed via `PrivacyGate`; raw bytes are
  discarded immediately.
- Short-Window Bias Gate: if `observed_span_days < 21`, NEVER fabricate monthly income
  or extrapolate spending averages from partial statements.
- Newest-First Staging Cap: staged transactions are sorted `occurred_at DESC` before
  applying `MAX_STAGED_TRANSACTIONS = 1000`.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import ExtractedTransactionItem
from app.ingestion.tabular import (
    has_corrupted_binary_payload,
    is_excel_filename_or_mime,
    is_tabular_filename_or_mime,
    parse_tabular_statement,
)
from app.intelligence.brand_lexicon import lookup_brand_lexicon
from app.intelligence.resolution import (
    _INVESTMENT_SAVINGS_RE,
    _REMITTANCE_PROVIDER_RE,
    classify_rail_and_counterparty,
    resolve_single_leg_semantics,
)
from app.ledger.fx_service import fallback_cross_rate, quantize_money
from app.llm.gateway import LLMGateway
from app.privacy.gate import PrivacyGate

logger = logging.getLogger(__name__)

OnboardingLang = Literal["vi", "en"]
PresetKey = Literal["relaxed", "balanced", "ambitious", "custom"]
AccountTypeLiteral = Literal["bank", "credit_card", "e_wallet", "cash"]
AccountUsageMode = Literal["daily", "occasional_trip", "savings_investment"]
ConfidenceStatus = Literal["detected", "estimated", "needs_input"]
AmbiguousClusterKind = Literal["remittance_purpose", "investment_recurring", "vn_account_usage"]

MAX_STAGED_TRANSACTIONS = 1000
STAGED_TTL_HOURS = 24
SHORT_WINDOW_THRESHOLD_DAYS = 21

EMAIL_AUTOFORWARD_CAPABLE_BANKS: frozenset[str] = frozenset(
    {"MUFG", "PayPay Card", "Rakuten Card", "SMBC", "Amazon JP", "Wise"}
)

_SALARY_KEYWORDS: tuple[str, ...] = (
    "salary",
    "payroll",
    "lương",
    "luong",
    "給与",
    "給料",
    "キユウヨ",
    "キュウヨ",
    "月給",
)
_BONUS_KEYWORDS: tuple[str, ...] = ("bonus", "thưởng", "賞与", "ボーナス")
_NON_SALARY_INFLOW_KEYWORDS: tuple[str, ...] = (
    "mbvcb",
    "chuyen tien",
    "chuyển tiền",
    "napas",
    "ibft",
    "refund",
    "cashback",
    "hoàn tiền",
    "ポイント",
    "利息",
)
_RENT_KEYWORDS: tuple[str, ...] = (
    "rent",
    "suumo",
    "apartment",
    "家賃",
    "賃料",
    "ヤチン",
    "tiền nhà",
    "tien nha",
    "thuê nhà",
    "thue nha",
    "管理費",
)
_UTILITY_KEYWORDS: tuple[str, ...] = (
    "iijmio",
    "docomo",
    "softbank",
    "rakuten mobile",
    "ahamo",
    "povo",
    "linemo",
    "tepco",
    "tokyo gas",
    "東京電力",
    "東京ガス",
    "水道",
    "電気",
    "ガス",
    "携帯",
    "通信",
    "internet",
    "wifi",
    "mobile",
    "điện nước",
    "điện thoại",
)
_SUBSCRIPTION_KEYWORDS: tuple[str, ...] = (
    "netflix",
    "spotify",
    "icloud",
    "apple.com/bill",
    "chatgpt",
    "openai",
    "claude",
    "anthropic",
    "github",
    "youtube",
    "amazon prime",
    "anytime fitness",
    "gym",
    "nhk",
    "adobe",
    "notion",
    "insurance",
    "bảo hiểm",
)
_FAMILY_KEYWORDS: tuple[str, ...] = (
    "gửi mẹ",
    "gửi gia đình",
    "gửi về nhà",
    "biếu mẹ",
    "ba mẹ",
    "family support",
    "remittance",
    "仕送り",
)

_FIXED_CATEGORIES: frozenset[str] = frozenset(
    {"housing_rent", "utilities", "subscriptions", "family_support"}
)
_TRANSFER_CATEGORY_SLUGS: frozenset[str] = frozenset(
    {"internal_transfer", "card_repayment", "ewallet_topup", "investment_savings"}
)
_VARIABLE_EVERYDAY_CATS: frozenset[str] = frozenset(
    {
        "food_dining",
        "convenience_store",
        "groceries",
        "transport",
        "shopping",
        "entertainment",
        "p2p_settlement",
    }
)
_MATCH_TOKEN_RE = re.compile(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+")


# ---------------------------------------------------------------------------
# Public Models & Dataclasses
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class UploadedInput:
    """In-RAM uploaded file or audio buffer (never written to disk)."""

    filename: str
    content_type: str
    data: bytes


class BioObligationHint(BaseModel):
    name: str
    amount: Decimal
    currency: str = "JPY"
    due_day: int = 25
    category_slug: str = "housing_rent"
    merchant_pattern: str | None = None


class BioAccountHint(BaseModel):
    name: str
    institution: str
    currency: str = "JPY"
    account_type: AccountTypeLiteral = "bank"


class ParsedBioHints(BaseModel):
    """Lightweight container for deterministic bio/eval hints."""

    primary_currency: Literal["JPY", "VND"] | None = None
    timezone: str | None = None
    payday_day: int | None = None
    monthly_income: Decimal | None = None
    accounts: list[BioAccountHint] = Field(default_factory=list)
    obligations: list[BioObligationHint] = Field(default_factory=list)


class DetectedAccountProfile(BaseModel):
    name: str
    institution: str
    currency: str = "JPY"
    account_type: AccountTypeLiteral = "bank"
    usage_mode: AccountUsageMode = "daily"
    balance: Decimal | None = None
    supports_email_autoforward: bool = False


class DetectedObligationProfile(BaseModel):
    name: str
    merchant_pattern: str
    amount: Decimal
    currency: str = "JPY"
    due_day: int = 25
    category_slug: str = "housing_rent"
    enabled: bool = True
    source: Literal["statement", "user"] = "statement"


class SavingsPresetOption(BaseModel):
    key: PresetKey
    label_vi: str
    label_en: str
    label: str
    savings_pct: int
    recommended: bool = False
    monthly_savings_target: Decimal
    monthly_safe_to_spend: Decimal
    daily_safe_to_spend: Decimal
    currency: str = "JPY"


class AmbiguousCluster(BaseModel):
    """At most 2 statement clusters requiring quick user clarification (e.g. DCOM, Rakuten NISA)."""

    cluster_id: str
    kind: AmbiguousClusterKind
    label: str
    merchant_pattern: str
    amount: Decimal
    currency: str = "JPY"
    tx_count: int = 1
    account_institution: str | None = None
    resolved_choice: str | None = None


class StatementAnalysisBundle(BaseModel):
    """Deterministic `$0` output of parsing 1-3 uploaded CSV/PDF statements."""

    files_count: int = 0
    files_succeeded: int = 0
    files_failed: int = 0
    warnings: list[str] = Field(default_factory=list)
    staged_transactions: list[ExtractedTransactionItem] = Field(default_factory=list)
    observed_span_days: int = 0
    median_income_jpy: Decimal | None = None
    payday_day: int | None = None
    observed_monthly_savings_jpy: Decimal = Decimal("0.0000")
    detected_accounts: list[DetectedAccountProfile] = Field(default_factory=list)
    detected_obligations: list[DetectedObligationProfile] = Field(default_factory=list)
    ambiguous_clusters: list[AmbiguousCluster] = Field(default_factory=list)
    email_autoforward_banks: list[str] = Field(default_factory=list)
    pii_redactions: int = 0


# ---------------------------------------------------------------------------
# Pure-Python Deterministic Helpers (0% LLM Arithmetic)
# ---------------------------------------------------------------------------


def _format_money_clean(amount: Decimal, currency: str = "JPY") -> str:
    ccy = currency.upper()
    abs_val = abs(amount)
    if ccy in ("JPY", "VND", "KRW"):
        rounded = abs_val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.0f}"
    else:
        rounded = abs_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        num_str = f"{rounded:,.2f}"
    sym = {"JPY": "¥", "VND": "₫", "USD": "$", "EUR": "€"}.get(ccy)
    prefix = "-" if amount < 0 else ""
    return f"{prefix}{sym}{num_str}" if sym else f"{prefix}{num_str} {ccy}"


def _median_decimal(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return Decimal("0.0000")
    mid = n // 2
    if n % 2 == 1:
        return quantize_money(ordered[mid])
    return quantize_money((ordered[mid - 1] + ordered[mid]) / Decimal("2"))


def _round_nice_money(amount: Decimal, currency: str = "JPY") -> Decimal:
    """Round savings targets to clean human increments (1,000 JPY or 100,000 VND)."""
    if amount <= Decimal("0"):
        return Decimal("0.0000")
    ccy = currency.upper()
    if ccy == "VND":
        step = Decimal("100000") if amount >= Decimal("500000") else Decimal("50000")
    elif ccy == "JPY":
        step = Decimal("1000") if amount >= Decimal("5000") else Decimal("500")
    else:
        step = Decimal("10") if amount >= Decimal("50") else Decimal("1")
    units = (amount / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return quantize_money(units * step)


def _clamp_day(day: int) -> int:
    return max(1, min(28, int(day)))


def _infer_category_from_merchant(
    merchant: str, tx_type: str = "expense", currency: str = "JPY"
) -> str:
    if tx_type == "income":
        low = merchant.lower()
        return "salary" if any(k in low for k in _SALARY_KEYWORDS) else "other_income"
    if tx_type == "transfer":
        return "internal_transfer"
    lex_hit = lookup_brand_lexicon(merchant, currency=currency, tx_type=tx_type)
    if lex_hit is not None:
        return lex_hit.category_slug
    low = merchant.lower()
    if any(k in low for k in _RENT_KEYWORDS):
        return "housing_rent"
    if any(k in low for k in _FAMILY_KEYWORDS):
        return "family_support"
    if any(k in low for k in _UTILITY_KEYWORDS):
        return "utilities"
    if any(k in low for k in _SUBSCRIPTION_KEYWORDS):
        return "subscriptions"
    return "other_expense"


def _detect_institution_from_text(
    text: str,
) -> tuple[str, str, str, AccountTypeLiteral] | None:
    """Detect `(display_name, institution, currency, account_type)` from filename or header."""
    low = unicodedata.normalize("NFKC", text or "").lower()
    if any(tok in low for tok in ("paypay card", "paypay-card", "paypay_card", "ペイペイカード")):
        return ("PayPay Card", "PayPay Card", "JPY", "credit_card")
    if "paypay" in low or "ペイペイ" in low:
        return ("PayPay", "PayPay", "JPY", "e_wallet")
    if any(
        tok in low
        for tok in ("rakuten sec", "rakuten_sec", "rakuten-sec", "楽天証券", "ラクテンシヨウケン")
    ):
        return ("Rakuten Securities (NISA)", "Rakuten Securities", "JPY", "bank")
    if any(tok in low for tok in ("sbi sec", "sbi_sec", "sbi証券", "エスビーアイシヨウケン")):
        return ("SBI Securities (NISA)", "SBI Securities", "JPY", "bank")
    if "mufg" in low or "三菱ufj" in low or "bk.mufg" in low:
        return ("MUFG", "MUFG", "JPY", "bank")
    if "pasmo" in low or "パスモ" in low:
        return ("PASMO", "PASMO", "JPY", "e_wallet")
    if "suica" in low or "スイカ" in low:
        return ("Suica", "Suica", "JPY", "e_wallet")
    if "rakuten bank" in low or "楽天銀行" in low:
        return ("Rakuten Bank", "Rakuten Bank", "JPY", "bank")
    if "rakuten" in low or "楽天" in low:
        return ("Rakuten Card", "Rakuten Card", "JPY", "credit_card")
    if "smbc card" in low or "三井住友カード" in low:
        return ("SMBC Card", "SMBC Card", "JPY", "credit_card")
    if "smbc" in low or "三井住友" in low:
        return ("SMBC", "SMBC", "JPY", "bank")
    if "yucho" in low or "ゆうちょ" in low:
        return ("Yucho Bank", "Yucho", "JPY", "bank")
    if "sony bank" in low or "ソニー銀行" in low:
        return ("Sony Bank", "Sony Bank", "JPY", "bank")
    if "wise" in low:
        return ("Wise", "Wise", "JPY", "e_wallet")
    if "vietcombank" in low or re.search(r"(?:^|[^a-z])vcb(?:$|[^a-z])", low):
        return ("VCB", "VCB", "VND", "bank")
    if "tpbank" in low or "tp bank" in low:
        return ("TPBank", "TPBank", "VND", "bank")
    if "techcombank" in low or re.search(r"(?:^|[^a-z])tcb(?:$|[^a-z])", low):
        return ("Techcombank", "Techcombank", "VND", "bank")
    if "mbbank" in low or "mb bank" in low or re.search(r"(?:^|[^a-z])mb(?:$|[^a-z])", low):
        return ("MB Bank", "MB Bank", "VND", "bank")
    if "momo" in low:
        return ("MoMo", "MoMo", "VND", "e_wallet")
    return None


def _is_wallet_topup_item(item: ExtractedTransactionItem) -> bool:
    meta = item.metadata or {}
    if str(meta.get("funding_rail") or "").lower() == "wallet_charge":
        return True
    blob = f"{item.merchant_normalized or item.merchant} {meta.get('record_type') or ''}".lower()
    return any(tok in blob for tok in ("top-up", "top up", "topup", "チャージ", "カード モバイル"))


def _merchant_match_score(a: str, b: str) -> float:
    na = re.sub(r"\s+", " ", (a or "").lower()).strip()
    nb = re.sub(r"\s+", " ", (b or "").lower()).strip()
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.90
    ca = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]", "", na)
    cb = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]", "", nb)
    if ca and cb and len(ca) >= 3 and len(cb) >= 3:
        if ca == cb:
            return 0.96
        if ca in cb or cb in ca:
            return 0.88
    ta = {t for t in _MATCH_TOKEN_RE.split(na) if len(t) >= 2}
    tb = {t for t in _MATCH_TOKEN_RE.split(nb) if len(t) >= 2}
    tok_score = 0.0
    if ta and tb:
        inter = len(ta & tb)
        if inter > 0:
            tok_score = (2.0 * inter) / (len(ta) + len(tb))
    gram_score = 0.0
    seq_score = 0.0
    if len(ca) >= 3 and len(cb) >= 3:
        ga = {ca[i : i + 3] for i in range(len(ca) - 2)}
        gb = {cb[i : i + 3] for i in range(len(cb) - 2)}
        gram_score = len(ga & gb) / max(1, len(ga | gb))
    if len(ca) >= 4 and len(cb) >= 4:
        seq_score = difflib.SequenceMatcher(None, ca, cb).ratio()
    return round(max(tok_score, gram_score, seq_score), 4)


def _matches_existing_tabular_item(
    cand: ExtractedTransactionItem,
    tabular_items: list[ExtractedTransactionItem],
) -> bool:
    """Return True if a candidate item duplicates an already-parsed CSV row."""
    if not tabular_items:
        return False
    cand_m = (cand.merchant_normalized or cand.merchant).lower()
    cand_topup = _is_wallet_topup_item(cand)
    for tab in tabular_items:
        if tab.currency.upper() != cand.currency.upper() or tab.amount != cand.amount:
            continue
        if (tab.tx_type == "expense") != (cand.tx_type == "expense"):
            continue
        dt_sec = abs((tab.occurred_at - cand.occurred_at).total_seconds())
        time_est = bool(tab.metadata.get("time_estimated") or cand.metadata.get("time_estimated"))
        if dt_sec > (86400 if time_est else 180):
            continue
        tab_m = (tab.merchant_normalized or tab.merchant).lower()
        if _merchant_match_score(tab_m, cand_m) >= 0.45:
            return True
        if cand_topup and _is_wallet_topup_item(tab) and dt_sec <= 180:
            return True
    return False


def _compute_observed_span_days(items: list[ExtractedTransactionItem]) -> int:
    if not items:
        return 0
    dates = [t.occurred_at.date() for t in items]
    return (max(dates) - min(dates)).days + 1


def _is_salary_transaction(tx: ExtractedTransactionItem) -> bool:
    if tx.tx_type != "income" or tx.amount <= Decimal("0"):
        return False
    blob = f"{tx.merchant_normalized or tx.merchant} {tx.note or ''}".lower()
    if any(k in blob for k in _BONUS_KEYWORDS):
        return False
    return tx.category_hint == "salary" or any(k in blob for k in _SALARY_KEYWORDS)


def _is_investment_savings_tx(tx: ExtractedTransactionItem) -> bool:
    if tx.amount <= Decimal("0") or tx.metadata.get("transfer_role") == "inflow":
        return False
    if tx.tx_type not in ("transfer", "expense"):
        return False
    if tx.category_hint == "investment_savings":
        return True
    blob = unicodedata.normalize("NFKC", f"{tx.merchant_normalized or tx.merchant} {tx.note or ''}")
    return bool(_INVESTMENT_SAVINGS_RE.search(blob))


def _canonical_investment_label(tx: ExtractedTransactionItem) -> tuple[str, str]:
    blob = unicodedata.normalize("NFKC", f"{tx.merchant_normalized or tx.merchant} {tx.note or ''}")
    low = blob.lower()
    if any(tok in low for tok in ("楽天証券", "ラクテンシヨウケン", "rakuten sec", "rakuten_sec")):
        return ("楽天証券 (NISA)", "楽天証券")
    if any(tok in low for tok in ("sbi証券", "エスビーアイシヨウケン", "sbi sec", "sbi_sec")):
        return ("SBI証券 (NISA)", "SBI証券")
    disp = (tx.merchant_normalized or tx.merchant).strip()[:60]
    return (disp, disp.upper()[:100])


def _infer_currency_and_timezone(
    *,
    items: list[ExtractedTransactionItem],
    bio: ParsedBioHints | None = None,
    detected_accounts: list[DetectedAccountProfile] | None = None,
) -> tuple[Literal["JPY", "VND"], str]:
    """Salary-weighted + active-week currency inference (JPY / Asia/Tokyo default for JP)."""
    if bio and bio.primary_currency in ("JPY", "VND"):
        ccy: Literal["JPY", "VND"] = bio.primary_currency
        tz = bio.timezone or ("Asia/Tokyo" if ccy == "JPY" else "Asia/Ho_Chi_Minh")
        return ccy, tz

    votes: Counter[str] = Counter()
    active_weeks: dict[str, set[tuple[int, int]]] = defaultdict(set)
    max_dt = max((tx.occurred_at for tx in items), default=None)

    for tx in items:
        c = tx.currency.upper()
        if c not in ("JPY", "VND"):
            continue
        if _is_salary_transaction(tx):
            votes[c] += 100
        elif max_dt is not None and (max_dt - tx.occurred_at).days <= 30:
            votes[c] += 3
        else:
            votes[c] += 1
        iso = tx.occurred_at.isocalendar()
        active_weeks[c].add((iso.year, iso.week))

    for c, weeks in active_weeks.items():
        votes[c] += len(weeks) * 10
    for acct in detected_accounts or []:
        if acct.currency.upper() in ("JPY", "VND"):
            votes[acct.currency.upper()] += 8

    if votes["VND"] > votes["JPY"]:
        return "VND", "Asia/Ho_Chi_Minh"
    return "JPY", "Asia/Tokyo"


def _infer_income_from_history(
    *,
    items: list[ExtractedTransactionItem],
    primary_currency: Literal["JPY", "VND"] = "JPY",
) -> tuple[int, ConfidenceStatus, Decimal | None, ConfidenceStatus]:
    """Compute mode payday & median monthly income (immune to bonuses, P2P & IBFT)."""
    income_txs = [
        tx
        for tx in items
        if tx.tx_type == "income"
        and tx.amount > Decimal("0")
        and tx.category_hint not in _TRANSFER_CATEGORY_SLUGS
        and tx.category_hint != "p2p_settlement"
        and tx.metadata.get("income_subtype") not in ("bank_interest", "card_cashback")
        and tx.metadata.get("funding_rail") != "wallet_charge"
    ]
    if not income_txs:
        return 25, "needs_input", None, "needs_input"

    salary_labeled = [tx for tx in income_txs if _is_salary_transaction(tx)]
    min_floor = Decimal("80000") if primary_currency == "JPY" else Decimal("5000000")
    candidates = salary_labeled
    if not candidates:
        candidates = []
        for tx in income_txs:
            blob = f"{tx.merchant_normalized or tx.merchant} {tx.note or ''}".lower()
            if any(k in blob for k in _BONUS_KEYWORDS) or any(
                k in blob for k in _NON_SALARY_INFLOW_KEYWORDS
            ):
                continue
            rate = fallback_cross_rate(tx.currency, primary_currency)
            if rate is not None and quantize_money(tx.amount * rate) >= min_floor:
                candidates.append(tx)

    if not candidates:
        return 25, "needs_input", None, "needs_input"

    days: list[int] = []
    by_month: dict[tuple[int, int], Decimal] = defaultdict(lambda: Decimal("0.0000"))
    for tx in sorted(candidates, key=lambda t: t.occurred_at):
        rate = fallback_cross_rate(tx.currency, primary_currency)
        if rate is None:
            continue
        by_month[(tx.occurred_at.year, tx.occurred_at.month)] += quantize_money(tx.amount * rate)
        days.append(_clamp_day(tx.occurred_at.day))

    median_income = _median_decimal(list(by_month.values()))
    day_counts = Counter(days)
    max_freq = max(day_counts.values())
    mode_day = next(d for d in reversed(days) if day_counts[d] == max_freq)
    status: ConfidenceStatus = "detected" if len(candidates) >= 2 else "estimated"
    return mode_day, status, median_income, status


def _infer_obligations(
    *,
    items: list[ExtractedTransactionItem],
    bio: ParsedBioHints | None = None,
    observed_span_days: int = 0,
) -> list[DetectedObligationProfile]:
    """Detect recurring monthly fixed obligations strictly excluding transfers & investments."""
    obligations: list[DetectedObligationProfile] = []
    seen_keys: set[tuple[str, str]] = set()

    if bio is not None:
        for ob in bio.obligations:
            pat = (ob.merchant_pattern or ob.name).strip().upper()[:120]
            key = (ob.category_slug, f"{ob.currency.upper()}:{int(ob.amount)}")
            if key in seen_keys:
                continue
            seen_keys.add(key)
            obligations.append(
                DetectedObligationProfile(
                    name=ob.name,
                    merchant_pattern=pat,
                    amount=quantize_money(ob.amount),
                    currency=ob.currency.upper(),
                    due_day=_clamp_day(ob.due_day),
                    category_slug=ob.category_slug,
                    enabled=True,
                    source="user",
                )
            )

    expenses = [
        tx
        for tx in items
        if tx.tx_type == "expense"
        and tx.amount > Decimal("0")
        and tx.category_hint not in _TRANSFER_CATEGORY_SLUGS
        and not _is_investment_savings_tx(tx)
    ]
    grouped: dict[tuple[str, str], list[ExtractedTransactionItem]] = defaultdict(list)
    for tx in expenses:
        m_key = re.sub(r"\s+", " ", (tx.merchant_normalized or tx.merchant).strip().lower())
        grouped[(m_key, tx.currency.upper())].append(tx)

    for (m_key, ccy), txs in grouped.items():
        txs.sort(key=lambda t: t.occurred_at)
        cat_slug = txs[-1].category_hint or _infer_category_from_merchant(
            m_key, "expense", currency=ccy
        )
        is_fixed_cat = cat_slug in _FIXED_CATEGORIES
        distinct_months = {(t.occurred_at.year, t.occurred_at.month) for t in txs}

        is_recurring = False
        if len(distinct_months) >= 2:
            is_low_freq = len(txs) <= len(distinct_months) + 1
            if is_fixed_cat or (cat_slug not in _VARIABLE_EVERYDAY_CATS and is_low_freq):
                amounts = [t.amount for t in txs]
                med = _median_decimal(amounts)
                if med > Decimal("0") and (max(amounts) - min(amounts)) / med <= Decimal("0.15"):
                    is_recurring = True
        elif observed_span_days >= SHORT_WINDOW_THRESHOLD_DAYS and is_fixed_cat:
            is_recurring = True

        if not is_recurring:
            continue

        med_amt = _median_decimal([t.amount for t in txs])
        already_covered = any(
            existing.category_slug == cat_slug
            and existing.currency == ccy
            and existing.amount > 0
            and abs(existing.amount - med_amt) / existing.amount <= Decimal("0.15")
            for existing in obligations
        )
        if already_covered:
            continue

        display_name = (txs[-1].merchant_normalized or txs[-1].merchant).strip()[:120]
        obligations.append(
            DetectedObligationProfile(
                name=display_name,
                merchant_pattern=display_name.upper()[:120],
                amount=med_amt,
                currency=ccy,
                due_day=_clamp_day(txs[-1].occurred_at.day),
                category_slug=cat_slug,
                enabled=True,
                source="statement",
            )
        )

    obligations.sort(key=lambda o: o.amount, reverse=True)
    return obligations[:12]


def _infer_observed_monthly_savings(
    *,
    items: list[ExtractedTransactionItem],
    primary_currency: Literal["JPY", "VND"] = "JPY",
) -> Decimal:
    inv_txs = [tx for tx in items if _is_investment_savings_tx(tx)]
    if not inv_txs:
        return Decimal("0.0000")
    streams: dict[tuple[str, str], dict[tuple[int, int], Decimal]] = defaultdict(
        lambda: defaultdict(lambda: Decimal("0.0000"))
    )
    for tx in inv_txs:
        _disp, pat = _canonical_investment_label(tx)
        streams[(pat.lower(), tx.currency.upper())][
            (tx.occurred_at.year, tx.occurred_at.month)
        ] += tx.amount
    total_base = Decimal("0.0000")
    for (_pat, ccy), by_month in streams.items():
        monthly_med = _median_decimal(list(by_month.values()))
        rate = fallback_cross_rate(ccy, primary_currency)
        if rate is not None and monthly_med > Decimal("0"):
            total_base += quantize_money(monthly_med * rate)
    return quantize_money(total_base)


def _assign_account_usage_modes(
    *,
    detected_accounts: list[DetectedAccountProfile],
    items: list[ExtractedTransactionItem],
    observed_span_days: int,
) -> None:
    """Tag `savings_investment` for NISA/securities and `occasional_trip` for sparse VND banks."""
    for acct in detected_accounts:
        if acct.usage_mode == "savings_investment" or _INVESTMENT_SAVINGS_RE.search(
            f"{acct.name} {acct.institution}"
        ):
            acct.usage_mode = "savings_investment"
            continue
        if acct.currency.upper() == "JPY":
            acct.usage_mode = "daily"
            continue
        # Non-JPY (VND) account for Vietnam residents living in Japan -> occasional_trip if sparse
        inst_l = acct.institution.lower()
        acct_txs = [
            tx
            for tx in items
            if (tx.account_hint and inst_l in tx.account_hint.lower())
            or (not tx.account_hint and tx.currency.upper() == acct.currency.upper())
        ]
        if not acct_txs:
            acct.usage_mode = "occasional_trip"
            continue
        distinct_days = {tx.occurred_at.date() for tx in acct_txs}
        acct_span = (max(distinct_days) - min(distinct_days)).days + 1
        if (
            acct_span <= 14
            or len(distinct_days) <= 10
            or (
                observed_span_days >= SHORT_WINDOW_THRESHOLD_DAYS
                and len(distinct_days) / max(1, observed_span_days) <= 0.25
            )
        ):
            acct.usage_mode = "occasional_trip"
        else:
            acct.usage_mode = "daily"


def _detect_ambiguous_clusters(
    *,
    items: list[ExtractedTransactionItem],
    detected_accounts: list[DetectedAccountProfile],
) -> list[AmbiguousCluster]:
    """Identify at most 2 highest-impact ambiguous clusters (remittance / NISA / VN account)."""
    clusters: list[tuple[Decimal, AmbiguousCluster]] = []

    # 1. Remittance transfers (DCOM / Wise / Smiles / SBI Remit)
    remit_groups: dict[tuple[str, str], list[ExtractedTransactionItem]] = defaultdict(list)
    for tx in items:
        if tx.amount <= Decimal("0") or tx.tx_type not in ("expense", "transfer"):
            continue
        if tx.category_hint in (
            "card_repayment",
            "investment_savings",
            "ewallet_topup",
            "housing_rent",
        ):
            continue
        blob = unicodedata.normalize(
            "NFKC", f"{tx.merchant_normalized or tx.merchant} {tx.note or ''}"
        )
        analysis = classify_rail_and_counterparty(
            merchant=tx.merchant,
            merchant_normalized=tx.merchant_normalized,
            metadata=tx.metadata,
        )
        is_remit = (
            tx.metadata.get("counterparty_class") == "REMITTANCE_PROVIDER"
            or analysis.counterparty == "REMITTANCE_PROVIDER"
            or bool(_REMITTANCE_PROVIDER_RE.search(blob))
        )
        if not is_remit:
            continue
        prov = (
            str(tx.metadata.get("remittance_provider") or "")
            or analysis.remittance_provider
            or (tx.merchant_normalized or tx.merchant).strip()[:40]
        )
        remit_groups[(prov, tx.currency.upper())].append(tx)

    if remit_groups:
        (prov_name, ccy), remit_txs = max(
            remit_groups.items(), key=lambda kv: sum(t.amount for t in kv[1])
        )
        med_amt = _median_decimal([t.amount for t in remit_txs])
        slug = re.sub(r"[^a-z0-9]+", "_", prov_name.lower()).strip("_") or "remit"
        rate = fallback_cross_rate(ccy, "JPY") or Decimal("1")
        clusters.append(
            (
                quantize_money(med_amt * rate),
                AmbiguousCluster(
                    cluster_id=f"remit:{slug}",
                    kind="remittance_purpose",
                    label=prov_name,
                    merchant_pattern=prov_name.upper(),
                    amount=med_amt,
                    currency=ccy,
                    tx_count=len(remit_txs),
                ),
            )
        )

    # 2. Recurring Investment / NISA (Rakuten Securities, SBI Securities)
    inv_groups: dict[tuple[str, str, str], list[ExtractedTransactionItem]] = defaultdict(list)
    for tx in items:
        if not _is_investment_savings_tx(tx):
            continue
        disp, pat = _canonical_investment_label(tx)
        inv_groups[(disp, pat, tx.currency.upper())].append(tx)

    if inv_groups:
        (inv_disp, inv_pat, inv_ccy), inv_txs = max(
            inv_groups.items(), key=lambda kv: sum(t.amount for t in kv[1])
        )
        by_m: dict[tuple[int, int], Decimal] = defaultdict(lambda: Decimal("0.0000"))
        for t in inv_txs:
            by_m[(t.occurred_at.year, t.occurred_at.month)] += t.amount
        med_inv = _median_decimal(list(by_m.values()))
        slug = re.sub(r"[^a-z0-9]+", "_", inv_pat.lower()).strip("_") or "invest"
        rate = fallback_cross_rate(inv_ccy, "JPY") or Decimal("1")
        clusters.append(
            (
                quantize_money(med_inv * rate),
                AmbiguousCluster(
                    cluster_id=f"invest:{slug}",
                    kind="investment_recurring",
                    label=inv_disp,
                    merchant_pattern=inv_pat,
                    amount=med_inv,
                    currency=inv_ccy,
                    tx_count=len(inv_txs),
                ),
            )
        )

    # 3. Secondary VND account usage (only if fewer than 2 clusters so far)
    if len(clusters) < 2:
        vn_accts = [a for a in detected_accounts if a.currency.upper() == "VND"]
        if vn_accts:
            vn_a = vn_accts[0]
            slug = re.sub(r"[^a-z0-9]+", "_", vn_a.institution.lower()).strip("_") or "vn_acct"
            clusters.append(
                (
                    Decimal("10000"),
                    AmbiguousCluster(
                        cluster_id=f"vn_acct:{slug}",
                        kind="vn_account_usage",
                        label=vn_a.name,
                        merchant_pattern=vn_a.institution.upper(),
                        amount=vn_a.balance or Decimal("0"),
                        currency="VND",
                        tx_count=sum(1 for t in items if t.currency.upper() == "VND"),
                        account_institution=vn_a.institution,
                    ),
                )
            )

    clusters.sort(key=lambda pair: pair[0], reverse=True)
    return [c for _, c in clusters[:2]]


def build_savings_presets(
    *,
    monthly_income_base: Decimal | None,
    fixed_bills_total_base: Decimal,
    primary_currency: Literal["JPY", "VND"] = "JPY",
    lang: OnboardingLang = "vi",
) -> tuple[list[SavingsPresetOption], PresetKey]:
    """Compute exact Decimal `relaxed` (10%), `balanced` (20%), `ambitious` (30%) presets."""
    disposable = (
        max(Decimal("0.0000"), monthly_income_base - fixed_bills_total_base)
        if monthly_income_base is not None and monthly_income_base > Decimal("0")
        else Decimal("0.0000")
    )
    specs: tuple[tuple[PresetKey, str, str, int, bool], ...] = (
        ("relaxed", "Thoải mái", "Relaxed", 10, False),
        ("balanced", "Cân bằng", "Balanced", 20, True),
        ("ambitious", "Tiết kiệm mạnh", "Ambitious", 30, False),
    )
    presets: list[SavingsPresetOption] = []
    for key, label_vi, label_en, pct, recommended in specs:
        raw_target = disposable * Decimal(pct) / Decimal("100")
        target = _round_nice_money(raw_target, primary_currency)
        if target > disposable:
            target = quantize_money(disposable)
        monthly_sts = quantize_money(max(Decimal("0.0000"), disposable - target))
        daily_sts = (monthly_sts / Decimal("30")).quantize(
            Decimal("1") if primary_currency in ("JPY", "VND") else Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        presets.append(
            SavingsPresetOption(
                key=key,
                label_vi=label_vi,
                label_en=label_en,
                label=label_vi if lang == "vi" else label_en,
                savings_pct=pct,
                recommended=recommended,
                monthly_savings_target=target,
                monthly_safe_to_spend=monthly_sts,
                daily_safe_to_spend=quantize_money(daily_sts),
                currency=primary_currency,
            )
        )
    return presets, "balanced"


def _apply_semantic_resolution(
    items: list[ExtractedTransactionItem],
    session_institutions: set[str],
) -> None:
    """Apply deterministic 2-axis `PaymentRail x CounterpartyClass` and cross-leg pairing."""
    for item in items:
        meta = dict(item.metadata or {})
        if item.account_hint and "account_hint" not in meta:
            meta["account_hint"] = item.account_hint
        if item.note and "note" not in meta:
            meta["note"] = item.note
        outcome = resolve_single_leg_semantics(
            tx_type=item.tx_type,
            amount=item.amount,
            currency=item.currency,
            merchant=item.merchant,
            merchant_normalized=item.merchant_normalized,
            metadata=meta,
            session_institutions=session_institutions,
        )
        if outcome is None:
            continue
        if outcome.override_tx_type is not None:
            item.tx_type = outcome.override_tx_type
        if outcome.override_category_slug is not None:
            item.category_hint = outcome.override_category_slug
            item.category_hint_source = "deterministic_rule"
        if outcome.extra_metadata:
            item.metadata.update(outcome.extra_metadata)


async def analyze_uploaded_statements(
    *,
    files: list[UploadedInput],
    gateway: LLMGateway,
    privacy_gate: PrivacyGate | None = None,
    lang: OnboardingLang = "vi",
) -> StatementAnalysisBundle:
    """Parse 1-3 CSV/PDF files purely in RAM, scrub PII, and return deterministic summary."""
    gate = privacy_gate or PrivacyGate()
    extractor = MultimodalExtractor(gateway=gateway, privacy_gate=gate)
    sem = asyncio.Semaphore(2)
    warnings: list[str] = []
    raw_items: list[ExtractedTransactionItem] = []
    accounts_map: dict[tuple[str, str], DetectedAccountProfile] = {}
    pii_redactions = 0
    files_succeeded = 0
    files_failed = 0

    def _upsert_account(
        name: str,
        inst: str,
        ccy: str,
        atype: AccountTypeLiteral,
        bal: Decimal | None = None,
        usage_mode: AccountUsageMode = "daily",
    ) -> None:
        key = (inst.strip().lower(), ccy.upper())
        existing = accounts_map.get(key)
        if existing is not None:
            if bal is not None and existing.balance is None:
                existing.balance = quantize_money(bal)
            return
        accounts_map[key] = DetectedAccountProfile(
            name=name,
            institution=inst,
            currency=ccy.upper(),
            account_type=atype,
            usage_mode=usage_mode,
            balance=quantize_money(bal) if bal is not None else None,
            supports_email_autoforward=inst in EMAIL_AUTOFORWARD_CAPABLE_BANKS,
        )

    async def _parse_one(
        up: UploadedInput,
    ) -> tuple[list[ExtractedTransactionItem], DetectedAccountProfile | None, int, str | None]:
        async with sem:
            fname = up.filename or "statement"
            mime = (up.content_type or "").lower()
            raw = up.data
            if not raw:
                return [], None, 0, f"{fname}: empty file"
            is_pdf = (
                fname.lower().endswith(".pdf")
                or mime == "application/pdf"
                or raw.lstrip().startswith(b"%PDF")
            )
            is_excel = is_excel_filename_or_mime(fname, mime, raw)
            is_csv = is_tabular_filename_or_mime(fname, mime) or is_excel
            if not is_pdf and not is_csv:
                msg = (
                    f"{fname}: Chỉ hỗ trợ file sao kê .csv, .xlsx/.xls hoặc .pdf."
                    if lang == "vi"
                    else f"{fname}: Only .csv, .xlsx/.xls, or .pdf statements are supported."
                )
                return [], None, 0, msg

            if is_csv and has_corrupted_binary_payload(raw, fname, mime):
                msg = (
                    f"{fname}: Tệp Excel/CSV bị lỗi hoặc không đọc được — vui lòng xuất lại sang "
                    ".xlsx chuẩn hoặc .csv."
                    if is_excel and lang == "vi"
                    else (
                        f"{fname}: Unreadable or corrupted Excel file — please re-export as "
                        "standard .xlsx or .csv."
                        if is_excel
                        else f"{fname}: corrupted or unreadable CSV"
                    )
                )
                return [], None, 0, msg

            acct_hint = _detect_institution_from_text(fname)
            detected_acct: DetectedAccountProfile | None = None
            local_redactions = 0

            try:
                if is_csv:
                    tab_res = await parse_tabular_statement(
                        file_bytes=raw,
                        filename=fname,
                        mime_type=mime,
                        gateway=gateway,
                        privacy_gate=gate,
                    )
                    items = list(tab_res.batch.items)
                    local_redactions += tab_res.pii_redactions
                    if tab_res.hints.institution:
                        d_name = tab_res.hints.display_name or tab_res.hints.institution
                        d_inst = tab_res.hints.institution
                        d_ccy = (tab_res.hints.currency or "JPY").upper()
                        d_type: AccountTypeLiteral = tab_res.hints.account_type or "bank"
                        detected_acct = DetectedAccountProfile(
                            name=d_name,
                            institution=d_inst,
                            currency=d_ccy,
                            account_type=d_type,
                            balance=tab_res.ending_balance,
                            supports_email_autoforward=d_inst in EMAIL_AUTOFORWARD_CAPABLE_BANKS,
                        )
                    elif acct_hint is not None:
                        d_name, d_inst, d_ccy, d_type = acct_hint
                        detected_acct = DetectedAccountProfile(
                            name=d_name,
                            institution=d_inst,
                            currency=d_ccy,
                            account_type=d_type,
                            balance=tab_res.ending_balance,
                            supports_email_autoforward=d_inst in EMAIL_AUTOFORWARD_CAPABLE_BANKS,
                        )
                else:
                    batch, _cost, _tier = await extractor.extract_from_statement(
                        file_bytes=raw,
                        filename=fname,
                        mime_type=mime,
                    )
                    items = list(batch.items)
                    if acct_hint is not None:
                        d_name, d_inst, d_ccy, d_type = acct_hint
                        detected_acct = DetectedAccountProfile(
                            name=d_name,
                            institution=d_inst,
                            currency=d_ccy,
                            account_type=d_type,
                            supports_email_autoforward=d_inst in EMAIL_AUTOFORWARD_CAPABLE_BANKS,
                        )
            except Exception as exc:
                logger.warning("Statement parse failed for %s: %s", fname, type(exc).__name__)
                return [], None, local_redactions, f"{fname}: parse failed ({type(exc).__name__})"

            # Scrub merchant & note fields locally via Tier 0 PrivacyGate
            clean_items: list[ExtractedTransactionItem] = []
            for it in items:
                m_res = gate.process_text(it.merchant, context_label="onboarding_stmt_merchant")
                local_redactions += m_res.pii_redactions
                it.merchant = m_res.sanitized_body_text.strip() or "UNKNOWN"
                if it.merchant_normalized:
                    mn_res = gate.process_text(
                        it.merchant_normalized, context_label="onboarding_stmt_merchant_norm"
                    )
                    local_redactions += mn_res.pii_redactions
                    it.merchant_normalized = mn_res.sanitized_body_text.strip() or it.merchant
                if it.note:
                    n_res = gate.process_text(it.note, context_label="onboarding_stmt_note")
                    local_redactions += n_res.pii_redactions
                    it.note = n_res.sanitized_body_text.strip()
                if not it.account_hint and detected_acct is not None:
                    it.account_hint = detected_acct.institution
                clean_items.append(it)

            return clean_items, detected_acct, local_redactions, None

    results = await asyncio.gather(*(_parse_one(up) for up in files))
    for items, acct, redactions, warn in results:
        pii_redactions += redactions
        if warn:
            warnings.append(warn)
            files_failed += 1
            continue
        files_succeeded += 1
        if acct is not None:
            _upsert_account(
                acct.name,
                acct.institution,
                acct.currency,
                acct.account_type,
                acct.balance,
                acct.usage_mode,
            )
        for it in items:
            if it.account_hint:
                hit = _detect_institution_from_text(it.account_hint)
                if hit is not None:
                    _upsert_account(hit[0], hit[1], hit[2], hit[3])
            if not _matches_existing_tabular_item(it, raw_items):
                raw_items.append(it)

    # Apply semantic resolution & sort newest-first BEFORE MAX_STAGED_TRANSACTIONS cap
    session_insts = {a.institution.lower() for a in accounts_map.values()}
    _apply_semantic_resolution(raw_items, session_insts)
    raw_items.sort(key=lambda t: t.occurred_at, reverse=True)
    staged_items = raw_items[:MAX_STAGED_TRANSACTIONS]

    observed_span_days = _compute_observed_span_days(staged_items)
    detected_accounts = list(accounts_map.values())
    _assign_account_usage_modes(
        detected_accounts=detected_accounts,
        items=staged_items,
        observed_span_days=observed_span_days,
    )

    median_income_jpy: Decimal | None = None
    payday_day: int | None = None
    if observed_span_days >= SHORT_WINDOW_THRESHOLD_DAYS:
        p_day, _p_st, inc_val, _i_st = _infer_income_from_history(
            items=staged_items, primary_currency="JPY"
        )
        if inc_val is not None and inc_val > Decimal("0"):
            median_income_jpy = inc_val
            payday_day = p_day

    detected_obligations = _infer_obligations(
        items=staged_items, observed_span_days=observed_span_days
    )
    observed_savings = _infer_observed_monthly_savings(items=staged_items, primary_currency="JPY")
    ambiguous_clusters = _detect_ambiguous_clusters(
        items=staged_items, detected_accounts=detected_accounts
    )
    autoforward_banks = sorted(
        {a.institution for a in detected_accounts if a.supports_email_autoforward}
    )

    return StatementAnalysisBundle(
        files_count=len(files),
        files_succeeded=files_succeeded,
        files_failed=files_failed,
        warnings=warnings,
        staged_transactions=staged_items,
        observed_span_days=observed_span_days,
        median_income_jpy=median_income_jpy,
        payday_day=payday_day,
        observed_monthly_savings_jpy=observed_savings,
        detected_accounts=detected_accounts,
        detected_obligations=detected_obligations,
        ambiguous_clusters=ambiguous_clusters,
        email_autoforward_banks=autoforward_banks,
        pii_redactions=pii_redactions,
    )
