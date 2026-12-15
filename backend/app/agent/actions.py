"""Pillar 4 Strict Propose-then-Confirm Action Service (7 Typed HITL Write Tools).

Invariants:
- 0% LLM direct DB writes: every write intent creates a server-persisted
  `AgentActionProposal` row (RLS-enforced, 30-minute TTL, deterministic idempotency key)
  with exact Python `Decimal` previews including Safe-to-Spend before -> after.
- Ledger & memory tables (`transactions`, `accounts`, `recurring_obligations`, `users`,
  `user_rules`, `merchant_entity_memory`) are mutated ONLY when the user explicitly calls
  Confirm on a valid pending proposal.
- Confirming the same proposal twice is 100% idempotent (zero duplicate transactions).
- Cancelled or expired proposals are strictly rejected.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.agent.tools import DeterministicFinancialTools, TransactionSearchItem
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import (
    Account,
    AgentActionProposal,
    Category,
    IngestJob,
    RecurringObligation,
    Transaction,
    User,
    UserRule,
)
from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    ExtractionTelemetry,
)
from app.ingestion.zengin import normalize_zengin_descriptor
from app.intelligence.brand_lexicon import expand_brand_aliases, lookup_canonical_brand
from app.intelligence.entity_resolver import (
    MerchantEntityResolver,
    build_entity_embedding_text,
    normalize_entity_key,
)
from app.intelligence.memory import normalize_merchant_key
from app.intelligence.semantic_staging import (
    ResolvedStagedTransaction,
    SemanticResolutionPipeline,
    apply_role_and_category_overrides_to_staged,
)
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.reconciliation import GuiltFreeReconciler
from app.ledger.safe_to_spend import (
    LIQUID_ACCOUNT_TYPES,
    SafeToSpendCalculator,
    SafeToSpendResult,
    count_obligation_occurrences_in_window,
)
from app.ledger.service import LedgerService, resolve_user_tz
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.privacy.gate import PrivacyGate

ActionType = Literal[
    "log_transaction",
    "update_transaction",
    "upsert_fixed_obligation",
    "update_budget_profile",
    "import_statement",
    "teach_merchant_rule",
    "reconcile_account_balance",
]
ProposalStatus = Literal["pending", "confirmed", "cancelled", "expired"]
PROPOSAL_TTL_MINUTES = 30
CHAT_STATEMENT_STAGING_JOB_TYPE = "chat_statement_staging"
STATEMENT_STAGING_TTL_HOURS = 24

_ALLOWED_TX_TYPES: frozenset[str] = frozenset({"expense", "income", "transfer", "refund"})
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


class ProposalNotFoundError(LookupError):
    """Raised when an action proposal does not exist or belongs to another tenant."""


class ProposalStateConflictError(RuntimeError):
    """Raised when attempting an invalid state transition (e.g. confirming cancelled)."""


class ProposalExpiredError(RuntimeError):
    """Raised when attempting to confirm an expired proposal (> 30 minutes old)."""


class ActionIntentPayload(BaseModel):
    """Structured write intent emitted by the LLM Router before server-side validation."""

    action_type: ActionType
    # 1. log_transaction
    amount: Decimal | None = None
    currency: str | None = None
    merchant: str | None = None
    tx_type: Literal["expense", "income", "transfer", "refund"] | None = None
    category_slug: str | None = None
    occurred_at: str | None = None
    account_name: str | None = None
    note: str | None = None
    source_channel: Literal["quick_text", "receipt_photo", "voice"] = "quick_text"
    # 2. update_transaction
    target_transaction_id: str | None = None
    search_query: str | None = None
    search_date: str | None = None
    search_amount: Decimal | None = None
    pick_latest: bool = False
    new_category_slug: str | None = None
    new_tx_type: Literal["expense", "income", "transfer", "refund"] | None = None
    new_merchant_normalized: str | None = None
    new_amount: Decimal | None = None
    learn_merchant_memory: bool = True
    # 3. upsert_fixed_obligation
    obligation_name: str | None = None
    merchant_pattern: str | None = None
    cadence: Literal["monthly", "yearly", "weekly"] | None = None
    due_day: int | None = None
    # 4. update_budget_profile
    monthly_income_base: Decimal | None = None
    payday_day: int | None = None
    savings_goal_base: Decimal | None = None
    # 5. teach_merchant_rule (Copilot v2 personal entity knowledge & negative-alias exclusion)
    merchant_raw: str | None = None
    canonical_brand: str | None = None
    display_label: str | None = None
    aliases: list[str] = Field(default_factory=list)
    exclude_from_brand: str | None = None
    semantic_note: str | None = None
    apply_to_existing: bool = True
    # 6. reconcile_account_balance (strict HITL balance adjustment)
    account_id: str | None = None
    actual_balance: Decimal | None = None

    @field_validator(
        "amount",
        "search_amount",
        "new_amount",
        "monthly_income_base",
        "savings_goal_base",
        "actual_balance",
        mode="before",
    )
    @classmethod
    def _coerce_opt_decimal(cls, value: Any) -> Decimal | None:
        if value is None or value == "" or isinstance(value, bool):
            return None
        if isinstance(value, Decimal):
            return value if value.is_finite() else None
        if isinstance(value, (int, float)):
            d = Decimal(str(value))
            return d if d.is_finite() else None
        if isinstance(value, str):
            cleaned = value.strip().replace(",", "")
            try:
                d = Decimal(cleaned)
                return d if d.is_finite() else None
            except InvalidOperation:
                return None
        return None


class ActionProposalCard(BaseModel):
    """User-facing HITL Action Card returned in chat responses & thread hydration."""

    id: uuid.UUID
    thread_id: uuid.UUID
    action_type: ActionType
    status: ProposalStatus
    title: str
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)
    preview: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime
    created_at: datetime
    resolved_at: datetime | None = None
    executed_result: dict[str, Any] | None = None


class ActionConfirmResponse(BaseModel):
    proposal: ActionProposalCard
    already_confirmed: bool = False
    executed_result: dict[str, Any] = Field(default_factory=dict)
    safe_to_spend: SafeToSpendResult


class ActionPreparationOutcome(BaseModel):
    proposal: ActionProposalCard | None = None
    needs_clarification: bool = False
    clarifying_question: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)


def _normalize_currency_code(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback.upper()
    cleaned = raw.strip().upper()
    sym = {
        "¥": "JPY",
        "￥": "JPY",
        "円": "JPY",
        "YEN": "JPY",
        "YÊN": "JPY",
        "₫": "VND",
        "Đ": "VND",
        "VNĐ": "VND",
        "$": "USD",
        "€": "EUR",
    }
    mapped = sym.get(cleaned, cleaned)
    if len(mapped) == 3 and mapped.isalpha():
        return mapped
    return fallback.upper()


def _parse_local_datetime(
    raw: str | None,
    *,
    tz_name: str,
    as_of_date: date,
) -> datetime:
    """Parse an optional ISO/date string in the user's timezone, returning UTC datetime."""
    tz = resolve_user_tz(tz_name)
    now_local = datetime.now(tz)
    if not raw or not raw.strip():
        return datetime(
            as_of_date.year,
            as_of_date.month,
            as_of_date.day,
            now_local.hour,
            now_local.minute,
            now_local.second,
            tzinfo=tz,
        ).astimezone(UTC)

    text_val = raw.strip()
    try:
        dt = datetime.fromisoformat(text_val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(text_val, fmt)
            if fmt in ("%Y-%m-%d", "%Y/%m/%d"):
                parsed = parsed.replace(hour=12, minute=0, second=0)
            return parsed.replace(tzinfo=tz).astimezone(UTC)
        except ValueError:
            continue

    return datetime(
        as_of_date.year,
        as_of_date.month,
        as_of_date.day,
        now_local.hour,
        now_local.minute,
        tzinfo=tz,
    ).astimezone(UTC)


def _resolve_next_due_date(
    *,
    due_day: int,
    effective_date: date,
    cycle_start: date,
    cycle_end: date,
    budget_mode: str,
) -> date:
    """Place a monthly due_day (1..28) accurately in the user's current/upcoming cycle."""
    clamped = max(1, min(28, int(due_day)))
    candidates: list[date] = []
    for y, m in (
        (cycle_start.year, cycle_start.month),
        (cycle_end.year, cycle_end.month),
        (
            cycle_end.year + (1 if cycle_end.month == 12 else 0),
            1 if cycle_end.month == 12 else cycle_end.month + 1,
        ),
    ):
        last_dom = calendar.monthrange(y, m)[1]
        d = date(y, m, min(clamped, last_dom))
        if d not in candidates:
            candidates.append(d)

    if budget_mode == "paycheck_cycle":
        for d in candidates:
            if cycle_start <= d <= cycle_end:
                return d
    else:
        for d in candidates:
            if effective_date <= d <= cycle_end:
                return d
        for d in candidates:
            if d >= effective_date:
                return d
    return candidates[0]


def _guess_category_slug(merchant: str, tx_type: str, currency: str) -> str:
    if tx_type == "income":
        low = merchant.lower()
        if any(k in low for k in ("salary", "lương", "luong", "給与", "給料")):
            return "salary"
        return "other_income"
    if tx_type == "transfer":
        return "internal_transfer"
    if tx_type == "refund":
        return "refund_cashback"
    from app.intelligence.brand_lexicon import lookup_brand_lexicon

    lex = lookup_brand_lexicon(merchant, currency=currency, tx_type=tx_type)
    if lex is not None:
        return lex.category_slug
    low = merchant.lower()
    if any(
        k in low
        for k in (
            "yoshinoya",
            "matsuya",
            "sukiya",
            "ramen",
            "phở",
            "pho",
            "cơm",
            "trưa",
            "tối",
            "sáng",
            "lunch",
            "dinner",
            "coffee",
            "cafe",
            "starbucks",
            "bữa",
            "ăn",
        )
    ):
        return "food_dining"
    if any(k in low for k in ("7-eleven", "seven", "lawson", "familymart", "konbini", "コンビニ")):
        return "convenience_store"
    if any(k in low for k in ("aeon", "gyomu", "seiyu", "super", "siêu thị", "chợ", "life")):
        return "groceries"
    if any(k in low for k in ("suica", "pasmo", "jr", "metro", "train", "bus", "taxi", "tàu")):
        return "transport"
    if any(k in low for k in ("rent", "nhà", "trọ", "家賃", "suumo")):
        return "housing_rent"
    if any(k in low for k in ("mẹ", "bố", "gia đình", "family", "dcom", "wise", "仕送り")):
        return "family_support"
    if any(k in low for k in ("netflix", "spotify", "icloud", "chatgpt", "claude", "gym", "nhk")):
        return "subscriptions"
    if any(k in low for k in ("amazon", "uniqlo", "muji", "donki", "daiso", "mua")):
        return "shopping"
    return "other_expense"


def _compute_proposal_idempotency_key(
    *,
    thread_id: uuid.UUID,
    action_type: str,
    payload: dict[str, Any],
    nonce: str,
) -> str:
    canonical = json.dumps(
        {"t": str(thread_id), "a": action_type, "p": payload, "n": nonce},
        sort_keys=True,
        ensure_ascii=False,
    )
    return f"prop_{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:32]}"


def _daily_from_total(total: Decimal, days_remaining: int) -> Decimal:
    return (total / Decimal(max(1, days_remaining))).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


_GENERIC_MERCHANT_SUBSTRINGS: frozenset[str] = frozenset(
    {
        "pay",
        "gas",
        "card",
        "shop",
        "store",
        "mart",
        "bank",
        "atm",
        "cafe",
        "coffee",
        "food",
        "debit",
        "credit",
        "transfer",
        "charge",
        "online",
        "market",
        "super",
        "energy",
        "power",
        "water",
        "mobile",
        "phone",
        "net",
        "web",
        "app",
        "co",
        "inc",
        "ltd",
        "kk",
        "payment",
        "service",
        "services",
        "japan",
        "tokyo",
        "osaka",
        "vietnam",
        "money",
        "cash",
        "wallet",
        "bill",
        "fee",
        "tax",
        "rent",
        "デビット",
        "カード",
        "ペイ",
        "振込",
        "支払",
        "ガス",
        "電気",
        "水道",
        "スーパー",
        "ストア",
        "ショップ",
        "マート",
        "カフェ",
        "バンク",
    }
)


def _is_specific_substring_token(token: str) -> bool:
    """Block short/generic keywords (e.g. 'pay', 'gas', 'card') from broad substring matches."""
    cleaned = unicodedata.normalize("NFKC", token or "").strip().lower()
    if not cleaned or cleaned in _GENERIC_MERCHANT_SUBSTRINGS:
        return False
    # Non-ASCII CJK/Kana descriptors (e.g. 松屋, 一蘭, 二葉商事) are high-specificity at >= 2 chars
    has_non_ascii = any(ord(ch) > 127 for ch in cleaned)
    if has_non_ascii:
        return len(cleaned) >= 2
    # Latin/ASCII free substring matching requires >= 5 chars (short brands still match via
    # exact/canonical_brand)
    return len(cleaned) >= 5


def _tx_matches_teach_target(
    tx: Transaction,
    *,
    clean_target: str,
    clean_brand: str | None = None,
    is_exclusion: bool = False,
) -> bool:
    """4-axis normalized matcher for `teach_merchant_rule` (raw, normalized, canonical_brand,
    Zengin)."""
    target_low = clean_target.strip().lower()
    target_nfkc = unicodedata.normalize("NFKC", clean_target).strip().lower()
    target_key = normalize_entity_key(clean_target)
    target_z = normalize_zengin_descriptor(clean_target).normalized_for_matching.strip().lower()

    raw_str = tx.merchant_raw_sanitized or ""
    norm_str = tx.merchant_normalized or ""
    raw_low = raw_str.lower()
    raw_nfkc = unicodedata.normalize("NFKC", raw_str).lower()
    raw_key = normalize_entity_key(raw_str)
    raw_z = normalize_zengin_descriptor(raw_str).normalized_for_matching.lower()

    norm_nfkc = unicodedata.normalize("NFKC", norm_str).lower() if norm_str else ""
    norm_key = normalize_entity_key(norm_str) if norm_str else ""

    # Effective canonical brand(s) of the ledger row (DB column + live $0 lexicon so legacy brand
    # aliases align)
    row_brands_low: set[str] = set()
    if tx.canonical_brand and tx.canonical_brand.strip():
        row_brands_low.add(tx.canonical_brand.strip().lower())
    lex_row = lookup_canonical_brand(raw_str, currency=tx.currency_original, tx_type=tx.tx_type)
    if lex_row and lex_row.canonical_brand:
        row_brands_low.add(lex_row.canonical_brand.strip().lower())

    # Exact raw / normalized / entity-key match always wins (works for both teach & exclusion)
    if (
        raw_low == target_low
        or raw_nfkc == target_nfkc
        or (target_key and raw_key == target_key)
        or (norm_nfkc and norm_nfkc == target_nfkc)
        or (target_key and norm_key and norm_key == target_key)
    ):
        return True

    if is_exclusion:
        # Exclusions must stay laser-scoped to a specific descriptor (never widen to brand peers or
        # generic words)
        return bool(
            _is_specific_substring_token(target_nfkc)
            and (
                target_low in raw_low
                or target_nfkc in raw_nfkc
                or (target_key and target_key in raw_key)
            )
        )

    # Collect target canonical brands from clean_target, clean_brand, and $0 brand lexicon
    brand_targets_low: set[str] = set()
    if clean_brand and clean_brand.strip():
        brand_targets_low.add(clean_brand.strip().lower())
    exp_brand, _ = expand_brand_aliases(clean_target)
    if exp_brand:
        brand_targets_low.add(exp_brand.strip().lower())
    lex_t = lookup_canonical_brand(clean_target)
    if lex_t and lex_t.canonical_brand:
        brand_targets_low.add(lex_t.canonical_brand.strip().lower())

    # Axis 3: Direct canonical brand match (e.g. target="Octopus Energy" -> "デビット１６
    # ＯＣＴＯＰＵＳ")
    if row_brands_low and (
        target_nfkc in row_brands_low or bool(row_brands_low & brand_targets_low)
    ):
        return True

    # Negative-trap guard: never let loose substring match hijack a DIFFERENT known canonical brand
    # (e.g. teaching "Matsuya" must NEVER retroactively overwrite "松屋銀座" / "Matsuya Ginza")
    if row_brands_low and brand_targets_low and not (row_brands_low & brand_targets_low):
        return False

    # Axis 1, 2 & 4: Normalized substring match ONLY for sufficiently specific tokens
    return bool(
        _is_specific_substring_token(target_nfkc)
        and (
            target_low in raw_low
            or target_nfkc in raw_nfkc
            or (target_key and _is_specific_substring_token(target_key) and target_key in raw_key)
            or (target_z and _is_specific_substring_token(target_z) and target_z in raw_z)
            or (norm_nfkc and target_nfkc in norm_nfkc)
            or (
                target_key
                and norm_key
                and _is_specific_substring_token(target_key)
                and target_key in norm_key
            )
        )
    )


def proposal_row_to_card(row: AgentActionProposal) -> ActionProposalCard:
    """Convert an `AgentActionProposal` ORM row to its API/UI `ActionProposalCard`."""
    preview = dict(row.preview_json or {})
    return ActionProposalCard(
        id=row.id,
        thread_id=row.thread_id,
        action_type=row.action_type,
        status=row.status,
        title=str(preview.get("title") or row.action_type),
        summary=str(preview.get("summary") or ""),
        payload=dict(row.payload_json or {}),
        preview=preview,
        expires_at=row.expires_at,
        created_at=row.created_at,
        resolved_at=row.resolved_at,
        executed_result=dict(row.executed_result_json) if row.executed_result_json else None,
    )


class CopilotActionService:
    """Creates server-validated HITL action proposals and executes them strictly on confirm."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        gateway: LLMGateway | None = None,
        fx_service: FxService | None = None,
        privacy_gate: PrivacyGate | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._gateway = gateway or get_llm_gateway()
        self._fx = fx_service or FxService(settings=self._settings)
        self._privacy = privacy_gate or PrivacyGate()
        self._sts = SafeToSpendCalculator(fx_service=self._fx)
        self._ledger = LedgerService(fx_service=self._fx)
        self._reconciler = GuiltFreeReconciler(fx_service=self._fx)
        self._entity_resolver = MerchantEntityResolver(
            db=self._db, gateway=self._gateway, settings=self._settings
        )
        self._tools = DeterministicFinancialTools(db=self._db, fx_service=self._fx)
        self._categorizer: Any | None = None

    def _get_categorizer(self) -> Any:
        if self._categorizer is None:
            from app.intelligence.memory import ActiveLearningCategorizer

            self._categorizer = ActiveLearningCategorizer(
                gateway=self._gateway, settings=self._settings
            )
        return self._categorizer

    async def prepare_proposal(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"] = "vi",
        recent_context_tx_ids: list[str] | None = None,
    ) -> ActionPreparationOutcome:
        """Validate intent, compute exact Decimal previews, and store pending proposal."""
        if intent.action_type == "log_transaction":
            return await self._prepare_log_transaction(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
            )
        if intent.action_type == "update_transaction":
            return await self._prepare_update_transaction(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
                recent_context_tx_ids=recent_context_tx_ids or [],
            )
        if intent.action_type == "upsert_fixed_obligation":
            return await self._prepare_upsert_fixed_obligation(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
            )
        if intent.action_type == "update_budget_profile":
            return await self._prepare_update_budget_profile(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
            )
        if intent.action_type == "teach_merchant_rule":
            return await self._prepare_teach_merchant_rule(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
            )
        if intent.action_type == "reconcile_account_balance":
            return await self._prepare_reconcile_account_balance(
                user_id=user_id,
                thread_id=thread_id,
                intent=intent,
                as_of_date=as_of_date,
                locale=locale,
            )
        return ActionPreparationOutcome(
            needs_clarification=True,
            clarifying_question=(
                "Mình chưa rõ hành động bạn muốn thực hiện. Bạn nói rõ hơn giúp mình nhé."
                if locale == "vi"
                else "I wasn't sure which action to prepare. Could you clarify?"
            ),
        )

    async def _persist_pending_proposal(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        action_type: ActionType,
        payload: dict[str, Any],
        preview: dict[str, Any],
    ) -> ActionProposalCard:
        now_utc = datetime.now(UTC)
        expires_at = now_utc + timedelta(minutes=PROPOSAL_TTL_MINUTES)
        idem_key = _compute_proposal_idempotency_key(
            thread_id=thread_id,
            action_type=action_type,
            payload=payload,
            nonce=uuid.uuid4().hex[:12],
        )
        async with self._db.tenant_session(user_id) as session:
            row = AgentActionProposal(
                id=uuid.uuid4(),
                user_id=user_id,
                thread_id=thread_id,
                action_type=action_type,
                payload_json=payload,
                preview_json=preview,
                status="pending",
                idempotency_key=idem_key,
                expires_at=expires_at,
                created_at=now_utc,
            )
            session.add(row)
            await session.flush()
            return proposal_row_to_card(row)

    # -----------------------------------------------------------------------
    # Tool 1: log_transaction
    # -----------------------------------------------------------------------

    async def _prepare_log_transaction(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
    ) -> ActionPreparationOutcome:
        if intent.amount is None or intent.amount <= Decimal("0"):
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Khoản giao dịch này số tiền là bao nhiêu (Yên hay VND) để mình tạo thẻ xác "
                    "nhận nhé?"
                    if locale == "vi"
                    else "What is the exact amount (JPY or VND) for this transaction?"
                ),
            )

        raw_merchant = (intent.merchant or "").strip()
        if not raw_merchant:
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Bạn chi khoản này ở cửa hàng / nội dung gì để mình ghi chính xác nhé?"
                    if locale == "vi"
                    else "Which store or description should I log for this transaction?"
                ),
            )

        clean_merchant = self._privacy.process_text(
            raw_merchant, context_label="copilot_action_merchant"
        ).sanitized_body_text.strip()[:255]
        clean_note = (
            self._privacy.process_text(
                intent.note, context_label="copilot_action_note"
            ).sanitized_body_text.strip()[:300]
            if intent.note
            else None
        )

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            tz_name = user_row.timezone or "Asia/Tokyo"
            tz = resolve_user_tz(tz_name)

            amount_orig = quantize_money(intent.amount)
            currency = _normalize_currency_code(intent.currency, base_ccy)
            tx_type: str = intent.tx_type if intent.tx_type in _ALLOWED_TX_TYPES else "expense"
            occurred_utc = _parse_local_datetime(
                intent.occurred_at, tz_name=tz_name, as_of_date=as_of_date
            )
            tx_local_date = occurred_utc.astimezone(tz).date()

            cats = {c.slug: c for c in (await ro.execute(select(Category))).scalars().all()}
            requested_slug = (intent.category_slug or "").strip().lower()
            cat_slug = (
                requested_slug
                if requested_slug in cats
                else _guess_category_slug(clean_merchant, tx_type, currency)
            )
            if cat_slug not in cats:
                cat_slug = "other_expense" if tx_type == "expense" else "other_income"

            accounts = list(
                (await ro.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            matched_acct = self._ledger.match_account_from_accounts(
                accounts,
                account_hint=intent.account_name,
                currency=currency,
            )
            # If user didn't name an account, pick default daily liquid account in same currency
            if matched_acct is None and not intent.account_name:
                daily_liquids = [
                    a
                    for a in accounts
                    if a.account_type in LIQUID_ACCOUNT_TYPES
                    and getattr(a, "usage_mode", "daily") != "savings_investment"
                    and a.currency.upper() == currency
                ]
                if daily_liquids:
                    # Prefer e_wallet/cash for quick daily expenses, else first daily bank
                    preferred = next(
                        (a for a in daily_liquids if a.account_type in ("e_wallet", "cash")),
                        daily_liquids[0],
                    )
                    matched_acct = preferred

            amount_base, fx_quote = await self._fx.convert_amount(
                ro,
                amount=amount_orig,
                from_currency=currency,
                to_currency=base_ccy,
                as_of_date=tx_local_date,
            )
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

        # Deterministic Safe-to-Spend delta projection (0% LLM math)
        sts_delta = Decimal("0.0000")
        if before_sts.budget_mode == "paycheck_cycle":
            in_cycle = before_sts.cycle_start_date <= tx_local_date <= before_sts.as_of_date
            if in_cycle:
                if tx_type == "expense":
                    sts_delta = -amount_base
                elif tx_type == "refund":
                    sts_delta = amount_base
        else:
            acct_is_liquid = bool(
                matched_acct is not None
                and matched_acct.account_type in LIQUID_ACCOUNT_TYPES
                and getattr(matched_acct, "usage_mode", "daily") != "savings_investment"
            )
            if acct_is_liquid:
                if tx_type == "expense":
                    sts_delta = -amount_base
                elif tx_type in ("income", "refund"):
                    sts_delta = amount_base

        after_total = quantize_money(before_sts.safe_to_spend_total + sts_delta)
        after_daily = _daily_from_total(after_total, before_sts.days_remaining)

        payload: dict[str, Any] = {
            "amount_original": str(amount_orig),
            "currency_original": currency,
            "amount_base": str(amount_base),
            "fx_rate_to_base": str(fx_quote.rate),
            "tx_type": tx_type,
            "merchant": clean_merchant,
            "category_slug": cat_slug,
            "occurred_at": occurred_utc.isoformat(),
            "occurred_date_local": tx_local_date.isoformat(),
            "account_id": str(matched_acct.id) if matched_acct else None,
            "account_name": matched_acct.name if matched_acct else None,
            "note": clean_note,
            "source_channel": intent.source_channel,
            "as_of_date": as_of_date.isoformat(),
        }
        title = (
            f"Ghi giao dịch · {clean_merchant}"
            if locale == "vi"
            else (
                f"取引を記録 · {clean_merchant}"
                if locale == "ja"
                else f"Log transaction · {clean_merchant}"
            )
        )
        summary = (
            f"{clean_merchant} · {amount_orig} {currency} ({cat_slug})"
            if currency == base_ccy
            else f"{clean_merchant} · {amount_orig} {currency} (≈ {amount_base} {base_ccy})"
        )
        preview: dict[str, Any] = {
            "title": title,
            "summary": summary,
            "base_currency": base_ccy,
            "amount_original": str(amount_orig),
            "currency_original": currency,
            "amount_base": str(amount_base),
            "merchant": clean_merchant,
            "tx_type": tx_type,
            "category_slug": cat_slug,
            "occurred_date": tx_local_date.isoformat(),
            "account_name": matched_acct.name if matched_acct else None,
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(after_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(after_daily),
            "safe_to_spend_delta_total": str(quantize_money(sts_delta)),
            "days_remaining": before_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="log_transaction",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    # -----------------------------------------------------------------------
    # Tool 2: update_transaction
    # -----------------------------------------------------------------------

    async def _prepare_update_transaction(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
        recent_context_tx_ids: list[str],
    ) -> ActionPreparationOutcome:
        has_any_change = any(
            v is not None
            for v in (
                intent.new_category_slug,
                intent.new_tx_type,
                intent.new_merchant_normalized,
                intent.new_amount,
            )
        )
        if not has_any_change:
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Bạn muốn sửa thông tin nào của giao dịch (danh mục, loại giao dịch, tên cửa "
                    "hàng, hay số tiền)?"
                    if locale == "vi"
                    else (
                        "What would you like to update on this transaction (category, type, "
                        "merchant, or amount)?"
                    )
                ),
            )

        target_item: TransactionSearchItem | None = None
        candidates: list[TransactionSearchItem] = []

        if intent.target_transaction_id:
            try:
                target_uuid = uuid.UUID(intent.target_transaction_id)
                all_recent = await self._tools.search_transactions(
                    user_id=user_id, limit=50, include_trip_accounts=True
                )
                target_item = next((it for it in all_recent.items if it.id == target_uuid), None)
            except ValueError:
                target_item = None

        if target_item is None:
            search_start: date | None = None
            search_end: date | None = None
            if intent.search_date:
                try:
                    sd = date.fromisoformat(intent.search_date)
                    search_start = sd
                    search_end = sd
                except ValueError:
                    pass
            search_res = await self._tools.search_transactions(
                user_id=user_id,
                query=intent.search_query,
                start_date=search_start,
                end_date=search_end,
                min_amount=intent.search_amount,
                max_amount=intent.search_amount,
                limit=8,
                include_trip_accounts=True,
            )
            candidates = search_res.items
            if not candidates and len(recent_context_tx_ids) == 1:
                try:
                    ctx_uuid = uuid.UUID(recent_context_tx_ids[0])
                    all_recent = await self._tools.search_transactions(user_id=user_id, limit=50)
                    hit = next((it for it in all_recent.items if it.id == ctx_uuid), None)
                    if hit is not None:
                        candidates = [hit]
                except ValueError:
                    pass

            if len(candidates) == 1 or len(candidates) > 1 and intent.pick_latest:
                target_item = candidates[0]
            elif len(candidates) > 1:
                cand_dicts = [
                    {
                        "id": str(c.id),
                        "occurred_date": c.occurred_date,
                        "merchant": c.merchant,
                        "amount_original": str(c.amount_original),
                        "currency_original": c.currency_original,
                        "category_slug": c.category_slug,
                    }
                    for c in candidates[:5]
                ]
                lines = [
                    f"{i + 1}. {c['occurred_date']} · {c['merchant']} · "
                    f"{c['amount_original']} {c['currency_original']}"
                    for i, c in enumerate(cand_dicts)
                ]
                q_text = (
                    "Mình tìm thấy nhiều giao dịch khớp. Bạn muốn sửa giao dịch nào?\n"
                    + "\n".join(lines)
                    if locale == "vi"
                    else (
                        "I found multiple matching transactions. Which one would you like to "
                        "update?\n"
                    )
                    + "\n".join(lines)
                )
                return ActionPreparationOutcome(
                    needs_clarification=True,
                    clarifying_question=q_text,
                    candidates=cand_dicts,
                )
            else:
                return ActionPreparationOutcome(
                    needs_clarification=True,
                    clarifying_question=(
                        "Mình chưa tìm thấy giao dịch nào khớp với mô tả của bạn. "
                        "Bạn cho mình thêm tên cửa hàng hoặc ngày/số tiền nhé."
                        if locale == "vi"
                        else (
                            "I couldn't find a matching transaction. Could you share the merchant "
                            "name, date, or amount?"
                        )
                    ),
                )

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            cats = {c.slug: c for c in (await ro.execute(select(Category))).scalars().all()}
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

            new_cat_slug: str | None = None
            if intent.new_category_slug:
                cand_slug = intent.new_category_slug.strip().lower()
                if cand_slug in cats:
                    new_cat_slug = cand_slug

            new_tx_type = intent.new_tx_type if intent.new_tx_type in _ALLOWED_TX_TYPES else None
            new_merch = (
                self._privacy.process_text(
                    intent.new_merchant_normalized, context_label="copilot_update_merchant"
                ).sanitized_body_text.strip()[:255]
                if intent.new_merchant_normalized
                else None
            )
            new_amount_orig = (
                quantize_money(intent.new_amount)
                if intent.new_amount is not None and intent.new_amount > Decimal("0")
                else None
            )

            new_amount_base = target_item.amount_base
            if new_amount_orig is not None:
                tx_d = date.fromisoformat(target_item.occurred_date)
                new_amount_base, _ = await self._fx.convert_amount(
                    ro,
                    amount=new_amount_orig,
                    from_currency=target_item.currency_original,
                    to_currency=base_ccy,
                    as_of_date=tx_d,
                )

        # Safe-to-Spend impact if tx_type or amount changes in paycheck_cycle mode
        sts_delta = Decimal("0.0000")
        eff_old_type = target_item.tx_type
        eff_new_type = new_tx_type or eff_old_type
        tx_d = date.fromisoformat(target_item.occurred_date)
        if before_sts.budget_mode == "paycheck_cycle" and (
            before_sts.cycle_start_date <= tx_d <= before_sts.as_of_date
        ):
            old_impact = (
                -target_item.amount_base
                if eff_old_type == "expense"
                else (target_item.amount_base if eff_old_type == "refund" else Decimal("0"))
            )
            new_impact = (
                -new_amount_base
                if eff_new_type == "expense"
                else (new_amount_base if eff_new_type == "refund" else Decimal("0"))
            )
            sts_delta = quantize_money(new_impact - old_impact)

        after_total = quantize_money(before_sts.safe_to_spend_total + sts_delta)
        after_daily = _daily_from_total(after_total, before_sts.days_remaining)
        learn_mem = bool(new_cat_slug and intent.learn_merchant_memory)

        payload = {
            "transaction_id": str(target_item.id),
            "new_category_slug": new_cat_slug,
            "new_tx_type": new_tx_type,
            "new_merchant_normalized": new_merch,
            "new_amount_original": str(new_amount_orig) if new_amount_orig is not None else None,
            "learn_merchant_memory": learn_mem,
            "as_of_date": as_of_date.isoformat(),
        }
        title = (
            f"Cập nhật giao dịch · {target_item.merchant}"
            if locale == "vi"
            else f"Update transaction · {target_item.merchant}"
        )
        preview = {
            "title": title,
            "summary": (
                f"{target_item.occurred_date} · {target_item.merchant} · "
                f"{target_item.amount_original} {target_item.currency_original}"
            ),
            "base_currency": base_ccy,
            "transaction_id": str(target_item.id),
            "occurred_date": target_item.occurred_date,
            "merchant": target_item.merchant,
            "currency_original": target_item.currency_original,
            "before": {
                "category_slug": target_item.category_slug,
                "tx_type": target_item.tx_type,
                "merchant": target_item.merchant,
                "amount_original": str(target_item.amount_original),
            },
            "after": {
                "category_slug": new_cat_slug or target_item.category_slug,
                "tx_type": new_tx_type or target_item.tx_type,
                "merchant": new_merch or target_item.merchant,
                "amount_original": str(new_amount_orig or target_item.amount_original),
            },
            "learn_merchant_memory": learn_mem,
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(after_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(after_daily),
            "safe_to_spend_delta_total": str(sts_delta),
            "days_remaining": before_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="update_transaction",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    # -----------------------------------------------------------------------
    # Tool 3: upsert_fixed_obligation
    # -----------------------------------------------------------------------

    # -----------------------------------------------------------------------
    # Tool 5: teach_merchant_rule (Personal Entity Knowledge & Negative Exclusion)
    # -----------------------------------------------------------------------

    async def _prepare_teach_merchant_rule(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
    ) -> ActionPreparationOutcome:
        raw_target = (
            intent.merchant_raw or intent.merchant_pattern or intent.merchant or ""
        ).strip()
        if not raw_target:
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Bạn muốn mình ghi nhớ quy tắc cho tên sao kê / cửa hàng cụ thể nào?"
                    if locale == "vi"
                    else (
                        "Which exact merchant or statement descriptor should I remember this rule "
                        "for?"
                    )
                ),
            )

        clean_target = self._privacy.process_text(
            raw_target, context_label="copilot_teach_merchant"
        ).sanitized_body_text.strip()[:255]
        clean_brand = (
            self._privacy.process_text(
                intent.canonical_brand, context_label="copilot_teach_brand"
            ).sanitized_body_text.strip()[:120]
            if intent.canonical_brand and intent.canonical_brand.strip()
            else None
        )
        clean_label = (
            self._privacy.process_text(
                intent.display_label, context_label="copilot_teach_label"
            ).sanitized_body_text.strip()[:160]
            if intent.display_label and intent.display_label.strip()
            else None
        )
        clean_excl = (
            self._privacy.process_text(
                intent.exclude_from_brand, context_label="copilot_teach_exclude"
            ).sanitized_body_text.strip()[:120]
            if intent.exclude_from_brand and intent.exclude_from_brand.strip()
            else None
        )
        clean_note = (
            self._privacy.process_text(
                intent.semantic_note, context_label="copilot_teach_note"
            ).sanitized_body_text.strip()[:300]
            if intent.semantic_note and intent.semantic_note.strip()
            else None
        )
        if not clean_label and clean_note and len(clean_note) <= 60 and not clean_excl:
            clean_label = clean_note
        clean_aliases = [
            self._privacy.process_text(
                str(a), context_label="copilot_teach_alias"
            ).sanitized_body_text.strip()[:120]
            for a in (intent.aliases or [])
            if str(a).strip()
        ]
        if clean_label and clean_label not in clean_aliases:
            clean_aliases.append(clean_label)
        if clean_brand and clean_brand not in clean_aliases:
            clean_aliases.append(clean_brand)
        if clean_note and len(clean_note) <= 80 and clean_note not in clean_aliases:
            clean_aliases.append(clean_note)

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            cats = {c.slug: c for c in (await ro.execute(select(Category))).scalars().all()}
            cat_slug = (
                intent.category_slug.strip().lower()
                if intent.category_slug and intent.category_slug.strip().lower() in cats
                else None
            )
            tx_type = intent.tx_type if intent.tx_type in _ALLOWED_TX_TYPES else None
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

            # Count matching historical transactions across all 4 normalized axes (raw, normalized,
            # canonical_brand, Zengin)
            all_txs = list(
                (
                    await ro.execute(
                        select(Transaction).where(Transaction.status != "merged_duplicate")
                    )
                )
                .scalars()
                .all()
            )
            is_exclusion_flag = bool(clean_excl)
            matched_txs = [
                tx
                for tx in all_txs
                if _tx_matches_teach_target(
                    tx,
                    clean_target=clean_target,
                    clean_brand=clean_brand,
                    is_exclusion=is_exclusion_flag,
                )
            ]
            # Freeze exact matched raw descriptors for 0% Preview-vs-Confirm drift!
            unique_raws = list(dict.fromkeys(tx.merchant_raw_sanitized for tx in matched_txs))
            if len(unique_raws) == 1 and unique_raws[0] != clean_target:
                if clean_target not in clean_aliases:
                    clean_aliases.append(clean_target)
                if not clean_brand and not is_exclusion_flag:
                    lex_c = lookup_canonical_brand(clean_target)
                    if lex_c:
                        clean_brand = lex_c.canonical_brand
                clean_target = unique_raws[0]
            matched_count = len(matched_txs)
            matched_total_base = quantize_money(
                sum((Decimal(tx.amount_base) for tx in matched_txs), Decimal("0.0000"))
            )

        is_exclusion = bool(clean_excl)
        apply_existing = bool(intent.apply_to_existing)
        if is_exclusion:
            title = (
                f"Tách khỏi nhóm {clean_excl} · {clean_target}"
                if locale == "vi"
                else (
                    f"{clean_excl}から除外 · {clean_target}"
                    if locale == "ja"
                    else f"Exclude from {clean_excl} · {clean_target}"
                )
            )
            summary = (
                f"Lưu quy tắc loại trừ: {clean_target} không thuộc nhóm {clean_excl}"
                + (f" ({matched_count} giao dịch)" if matched_count else "")
                if locale == "vi"
                else f"Save exclusion rule: {clean_target} != {clean_excl} ({matched_count} tx)"
            )
        else:
            target_desc = clean_label or clean_brand or cat_slug or "quy tắc mới"
            title = (
                f"Ghi nhớ thực thể · {clean_target} → {target_desc}"
                if locale == "vi"
                else (
                    f"ルールを記憶 · {clean_target} → {target_desc}"
                    if locale == "ja"
                    else f"Remember rule · {clean_target} → {target_desc}"
                )
            )
            parts = [f"{clean_target} → {target_desc}"]
            if cat_slug:
                parts.append(f"danh mục {cat_slug}" if locale == "vi" else f"category {cat_slug}")
            if apply_existing and matched_count > 0:
                parts.append(
                    f"cập nhật {matched_count} giao dịch cũ"
                    if locale == "vi"
                    else f"update {matched_count} existing tx"
                )
            summary = " · ".join(parts)

        payload: dict[str, Any] = {
            "merchant_raw": clean_target,
            "matched_raw_merchants": unique_raws[:20],
            "canonical_brand": clean_brand,
            "display_label": clean_label,
            "aliases": clean_aliases,
            "exclude_from_brand": clean_excl,
            "semantic_note": clean_note,
            "category_slug": cat_slug,
            "tx_type": tx_type,
            "apply_to_existing": apply_existing,
            "as_of_date": as_of_date.isoformat(),
        }
        preview: dict[str, Any] = {
            "title": title,
            "summary": summary,
            "base_currency": base_ccy,
            "merchant_raw": clean_target,
            "matched_raw_merchants": unique_raws[:20],
            "canonical_brand": clean_brand,
            "display_label": clean_label,
            "aliases": clean_aliases,
            "exclude_from_brand": clean_excl,
            "category_slug": cat_slug,
            "tx_type": tx_type,
            "apply_to_existing": apply_existing,
            "matched_existing_count": matched_count,
            "matched_existing_total_base": str(matched_total_base),
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_delta_total": "0.0000",
            "days_remaining": before_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="teach_merchant_rule",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    # -----------------------------------------------------------------------
    # Tool 6: reconcile_account_balance (Strict HITL Balance Adjustment)
    # -----------------------------------------------------------------------

    async def _prepare_reconcile_account_balance(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
    ) -> ActionPreparationOutcome:
        if intent.actual_balance is None:
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Số dư thực tế hiện tại của tài khoản là bao nhiêu để mình tạo thẻ đối chiếu "
                    "nhé?"
                    if locale == "vi"
                    else (
                        "What is the exact current balance of that account so I can prepare the "
                        "reconciliation card?"
                    )
                ),
            )

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            accounts = list(
                (await ro.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            target_acct: Account | None = None
            if intent.account_id:
                try:
                    aid = uuid.UUID(str(intent.account_id))
                    target_acct = next((a for a in accounts if a.id == aid), None)
                except ValueError:
                    target_acct = None
            if target_acct is None and intent.account_name:
                target_acct = self._ledger.match_account_from_accounts(
                    accounts,
                    account_hint=intent.account_name,
                    currency=_normalize_currency_code(intent.currency, base_ccy),
                )
            if target_acct is None:
                names = ", ".join(a.name for a in accounts[:6])
                return ActionPreparationOutcome(
                    needs_clarification=True,
                    clarifying_question=(
                        f"Bạn muốn đối chiếu số dư cho tài khoản nào ({names})?"
                        if locale == "vi"
                        else f"Which account would you like to reconcile ({names})?"
                    ),
                )

            actual_bal = quantize_money(intent.actual_balance)
            prev_bal = quantize_money(Decimal(target_acct.current_balance))
            drift_orig = quantize_money(actual_bal - prev_bal)
            drift_base, _ = await self._fx.convert_amount(
                ro,
                amount=drift_orig,
                from_currency=target_acct.currency,
                to_currency=base_ccy,
                as_of_date=as_of_date,
            )
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

        sts_delta = (
            drift_base
            if before_sts.budget_mode != "paycheck_cycle"
            and target_acct.account_type in LIQUID_ACCOUNT_TYPES
            and getattr(target_acct, "usage_mode", "daily") != "savings_investment"
            else Decimal("0.0000")
        )
        after_total = quantize_money(before_sts.safe_to_spend_total + sts_delta)
        after_daily = _daily_from_total(after_total, before_sts.days_remaining)
        clean_note = (
            self._privacy.process_text(
                intent.note, context_label="copilot_reconcile_note"
            ).sanitized_body_text.strip()[:300]
            if intent.note
            else None
        )

        title = (
            f"Đối chiếu số dư · {target_acct.name}"
            if locale == "vi"
            else (
                f"残高照合 · {target_acct.name}"
                if locale == "ja"
                else f"Reconcile balance · {target_acct.name}"
            )
        )
        summary = (
            f"{target_acct.name}: {prev_bal} → {actual_bal} {target_acct.currency.upper()} "
            f"(chênh lệch {drift_orig:+})"
            if locale == "vi"
            else (
                f"{target_acct.name}: {prev_bal} → {actual_bal} {target_acct.currency.upper()} "
                f"(drift {drift_orig:+})"
            )
        )
        payload: dict[str, Any] = {
            "account_id": str(target_acct.id),
            "account_name": target_acct.name,
            "currency": target_acct.currency.upper(),
            "previous_balance": str(prev_bal),
            "actual_balance": str(actual_bal),
            "drift_original": str(drift_orig),
            "drift_base": str(drift_base),
            "note": clean_note,
            "as_of_date": as_of_date.isoformat(),
        }
        preview: dict[str, Any] = {
            "title": title,
            "summary": summary,
            "base_currency": base_ccy,
            "account_name": target_acct.name,
            "currency": target_acct.currency.upper(),
            "previous_balance": str(prev_bal),
            "actual_balance": str(actual_bal),
            "drift_original": str(drift_orig),
            "drift_base": str(drift_base),
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(after_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(after_daily),
            "safe_to_spend_delta_total": str(quantize_money(sts_delta)),
            "days_remaining": before_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="reconcile_account_balance",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    async def _prepare_upsert_fixed_obligation(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
    ) -> ActionPreparationOutcome:
        raw_name = (intent.obligation_name or intent.merchant or "").strip()
        if not raw_name or intent.amount is None or intent.amount <= Decimal("0"):
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Bạn cho mình biết tên khoản cố định (ví dụ Tiền nhà, Internet) và số tiền mỗi "
                    "kỳ nhé?"
                    if locale == "vi"
                    else "Please share the name and amount for the recurring fixed bill."
                ),
            )

        clean_name = self._privacy.process_text(
            raw_name, context_label="copilot_obligation_name"
        ).sanitized_body_text.strip()[:160]
        clean_pattern = (intent.merchant_pattern or clean_name).strip().upper()[:255]
        cadence: Literal["monthly", "yearly", "weekly"] = intent.cadence or "monthly"
        due_day = max(1, min(28, int(intent.due_day or 25)))
        amount_orig = quantize_money(intent.amount)

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            currency = _normalize_currency_code(intent.currency, base_ccy)
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

            existing_obs = list((await ro.execute(select(RecurringObligation))).scalars().all())
            name_low = clean_name.lower()
            matched_ob = next(
                (
                    ob
                    for ob in existing_obs
                    if ob.name.lower() == name_low
                    or name_low in ob.name.lower()
                    or ob.name.lower() in name_low
                    or clean_pattern.lower() == ob.merchant_pattern.lower()
                ),
                None,
            )

            next_due = _resolve_next_due_date(
                due_day=due_day,
                effective_date=as_of_date,
                cycle_start=before_sts.cycle_start_date,
                cycle_end=before_sts.cycle_end_date,
                budget_mode=before_sts.budget_mode,
            )
            new_single_base, _ = await self._fx.convert_amount(
                ro,
                amount=amount_orig,
                from_currency=currency,
                to_currency=base_ccy,
                as_of_date=as_of_date,
            )

            old_cycle_contrib = Decimal("0.0000")
            if matched_ob is not None:
                for item in before_sts.upcoming_obligations:
                    if item.obligation_id == matched_ob.id:
                        old_cycle_contrib = item.total_amount_base
                        break

            if before_sts.budget_mode == "paycheck_cycle":
                new_occ = (
                    1
                    if cadence == "monthly"
                    else count_obligation_occurrences_in_window(
                        next_due_date=next_due,
                        cadence=cadence,
                        window_start=before_sts.cycle_start_date,
                        window_end=before_sts.cycle_end_date,
                    )
                )
            else:
                new_occ = count_obligation_occurrences_in_window(
                    next_due_date=next_due,
                    cadence=cadence,
                    window_start=as_of_date,
                    window_end=before_sts.cycle_end_date,
                )

            new_cycle_contrib = quantize_money(new_single_base * Decimal(new_occ))
            fixed_before = before_sts.upcoming_obligations_base
            fixed_after = quantize_money(fixed_before - old_cycle_contrib + new_cycle_contrib)
            sts_delta = quantize_money(old_cycle_contrib - new_cycle_contrib)
            after_total = quantize_money(before_sts.safe_to_spend_total + sts_delta)
            after_daily = _daily_from_total(after_total, before_sts.days_remaining)

        operation = "update" if matched_ob is not None else "create"
        payload = {
            "operation": operation,
            "existing_obligation_id": str(matched_ob.id) if matched_ob else None,
            "name": clean_name,
            "merchant_pattern": clean_pattern,
            "amount": str(amount_orig),
            "currency": currency,
            "cadence": cadence,
            "due_day": due_day,
            "next_due_date": next_due.isoformat(),
            "as_of_date": as_of_date.isoformat(),
        }
        title = (
            (
                f"Cập nhật chi cố định · {clean_name}"
                if operation == "update"
                else f"Thêm chi cố định · {clean_name}"
            )
            if locale == "vi"
            else (
                f"Update fixed bill · {clean_name}"
                if operation == "update"
                else f"Add fixed bill · {clean_name}"
            )
        )
        preview = {
            "title": title,
            "summary": f"{clean_name} · {amount_orig} {currency}/{cadence} (day {due_day})",
            "base_currency": base_ccy,
            "operation": operation,
            "name": clean_name,
            "amount": str(amount_orig),
            "currency": currency,
            "amount_base": str(new_single_base),
            "cadence": cadence,
            "due_day": due_day,
            "next_due_date": next_due.isoformat(),
            "fixed_obligations_before_base": str(fixed_before),
            "fixed_obligations_after_base": str(fixed_after),
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(after_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(after_daily),
            "safe_to_spend_delta_total": str(sts_delta),
            "days_remaining": before_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="upsert_fixed_obligation",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    # -----------------------------------------------------------------------
    # Tool 4: update_budget_profile
    # -----------------------------------------------------------------------

    async def _prepare_update_budget_profile(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        intent: ActionIntentPayload,
        as_of_date: date,
        locale: Literal["vi", "en", "ja"],
    ) -> ActionPreparationOutcome:
        if (
            intent.monthly_income_base is None
            and intent.payday_day is None
            and intent.savings_goal_base is None
        ):
            return ActionPreparationOutcome(
                needs_clarification=True,
                clarifying_question=(
                    "Bạn muốn cập nhật thu nhập hàng tháng, ngày nhận lương (1–28), hay mục tiêu "
                    "tiết kiệm bao nhiêu?"
                    if locale == "vi"
                    else (
                        "Would you like to update your monthly income, payday (1–28), or monthly "
                        "savings target?"
                    )
                ),
            )

        async with self._db.readonly_tenant_session(user_id) as ro:
            user_row = (await ro.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            cur_settings = dict(user_row.settings_json or {})
            before_sts = await self._sts.calculate(ro, user_id=user_id, as_of_date=as_of_date)

            overrides: dict[str, Any] = {}
            changes: dict[str, dict[str, Any]] = {}

            if intent.monthly_income_base is not None:
                inc = quantize_money(max(Decimal("0"), intent.monthly_income_base))
                overrides["monthly_income"] = str(inc)
                if inc > Decimal("0"):
                    overrides["budget_mode"] = "paycheck_cycle"
                changes["monthly_income_base"] = {
                    "before": str(before_sts.monthly_income_base),
                    "after": str(inc),
                }
            if intent.payday_day is not None:
                pday = max(1, min(28, int(intent.payday_day)))
                overrides["cycle_start_day"] = pday
                changes["payday_day"] = {
                    "before": int(cur_settings.get("cycle_start_day", 1) or 1),
                    "after": pday,
                }
            if intent.savings_goal_base is not None:
                sav = quantize_money(max(Decimal("0"), intent.savings_goal_base))
                overrides["monthly_savings_target"] = str(sav)
                changes["savings_goal_base"] = {
                    "before": str(before_sts.monthly_savings_target_base),
                    "after": str(sav),
                }

            after_sts = await self._sts.calculate(
                ro,
                user_id=user_id,
                as_of_date=as_of_date,
                settings_override=overrides,
            )

        sts_delta = quantize_money(after_sts.safe_to_spend_total - before_sts.safe_to_spend_total)
        payload = {
            "settings_updates": overrides,
            "as_of_date": as_of_date.isoformat(),
        }
        title = (
            "Cập nhật kế hoạch ngân sách"
            if locale == "vi"
            else ("予算プロフィールの更新" if locale == "ja" else "Update budget profile")
        )
        preview = {
            "title": title,
            "summary": ", ".join(f"{k}: {v['before']} -> {v['after']}" for k, v in changes.items()),
            "base_currency": base_ccy,
            "changes": changes,
            "safe_to_spend_before_total": str(before_sts.safe_to_spend_total),
            "safe_to_spend_after_total": str(after_sts.safe_to_spend_total),
            "safe_to_spend_before_daily": str(before_sts.safe_to_spend_daily),
            "safe_to_spend_after_daily": str(after_sts.safe_to_spend_daily),
            "safe_to_spend_delta_total": str(sts_delta),
            "days_remaining": after_sts.days_remaining,
        }
        card = await self._persist_pending_proposal(
            user_id=user_id,
            thread_id=thread_id,
            action_type="update_budget_profile",
            payload=payload,
            preview=preview,
        )
        return ActionPreparationOutcome(proposal=card)

    # -----------------------------------------------------------------------
    # Tool 5: import_statement (1-3 CSV/PDF files, Propose-then-Confirm)
    # -----------------------------------------------------------------------

    async def prepare_statement_import_proposal(
        self,
        *,
        user_id: uuid.UUID,
        thread_id: uuid.UUID,
        items: list[ExtractedTransactionItem],
        filenames: list[str],
        skipped_points_count: int = 0,
        extraction_tier: Literal["template", "llm"] = "template",
        reconciliation: dict[str, Any] | None = None,
        privacy_mode: str = "local_scrubbed_only",
        page_provenance: list[dict[str, Any]] | None = None,
        extraction_cost_usd: Decimal = Decimal("0.000000"),
        extraction_latency_ms: dict[str, int] | None = None,
        as_of_date: date | None = None,
        locale: Literal["vi", "en", "ja"] = "vi",
        on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> ActionProposalCard:
        """Deterministically classify, filter, stage in RLS `ingest_jobs`, and propose import."""
        t_stage_start = time.perf_counter()
        sanitized_items: list[ExtractedTransactionItem] = []
        for raw_item in items:
            clean_merch = self._privacy.process_text(
                raw_item.merchant, context_label="chat_statement_merchant"
            ).sanitized_body_text.strip()[:255]
            clean_norm = (
                self._privacy.process_text(
                    raw_item.merchant_normalized, context_label="chat_statement_merchant"
                ).sanitized_body_text.strip()[:255]
                if raw_item.merchant_normalized
                else clean_merch
            )
            clean_note = (
                self._privacy.process_text(
                    raw_item.note, context_label="chat_statement_note"
                ).sanitized_body_text.strip()[:255]
                if raw_item.note
                else None
            )
            sanitized_items.append(
                raw_item.model_copy(
                    update={
                        "merchant": clean_merch or "Unknown Merchant",
                        "merchant_normalized": clean_norm or clean_merch or "Unknown Merchant",
                        "note": clean_note,
                    }
                )
            )

        clean_filenames = [
            self._privacy.process_text(
                fn, context_label="chat_statement_filename"
            ).sanitized_body_text.strip()[:120]
            or "statement.csv"
            for fn in filenames
        ]

        async with self._db.readonly_tenant_session(user_id) as ro:
            pipeline = SemanticResolutionPipeline(
                gateway=self._gateway,
                fx_service=self._fx,
                settings=self._settings,
            )
            stage_res = await pipeline.resolve_and_stage(
                ro,
                user_id=user_id,
                items=sanitized_items,
                filenames=clean_filenames,
                skipped_points_count=skipped_points_count,
                as_of_date=as_of_date,
                on_progress=on_progress,
            )

        if on_progress is not None:
            await on_progress(
                {
                    "event": "progress",
                    "stage": "staging",
                    "percent": 95,
                    "message": (
                        "Đang chuẩn bị thẻ xác nhận..."
                        if locale == "vi"
                        else (
                            "確認カードを作成中..."
                            if locale == "ja"
                            else "Preparing confirmation summary..."
                        )
                    ),
                    "meta": {"rows_staged": len(stage_res.staged_rows)},
                }
            )

        base_ccy = stage_res.base_currency
        today = stage_res.today
        true_expense_count = stage_res.true_expense_count
        true_expense_total_base = stage_res.true_expense_total_base
        income_count = stage_res.income_count
        income_total_base = stage_res.income_total_base
        filtered_non_expense_count = stage_res.filtered_non_expense_count
        filtered_transfers_count = stage_res.filtered_transfers_count
        filtered_micro_or_p2p_count = stage_res.filtered_micro_or_p2p_count
        already_in_ledger_count = stage_res.already_in_ledger_count
        ambiguous_role_merchants = stage_res.ambiguous_role_merchants
        ambiguous_merchants = stage_res.ambiguous_merchants
        sts_delta = stage_res.safe_to_spend_delta_total
        after_total = stage_res.safe_to_spend_after_total
        after_daily = stage_res.safe_to_spend_after_daily

        now_utc = datetime.now(UTC)
        staging_expires = now_utc + timedelta(hours=STATEMENT_STAGING_TTL_HOURS)
        proposal_expires = now_utc + timedelta(minutes=PROPOSAL_TTL_MINUTES)

        title = (
            f"Nạp sao kê · {len(clean_filenames)} tệp"
            if locale == "vi"
            else (
                f"明細インポート · {len(clean_filenames)}件"
                if locale == "ja"
                else (
                    f"Import statement · {len(clean_filenames)} "
                    f"file{'s' if len(clean_filenames) != 1 else ''}"
                )
            )
        )
        summary = (
            f"{true_expense_count} chi tiêu thật ({true_expense_total_base} {base_ccy}) · "
            f"Đã lọc {filtered_non_expense_count} dòng không phải chi tiêu"
            if locale == "vi"
            else f"{true_expense_count} real expenses ({true_expense_total_base} {base_ccy}) · "
            f"{filtered_non_expense_count} non-expense rows filtered"
        )

        staging_ms = int((time.perf_counter() - t_stage_start) * 1000)
        latency_breakdown = dict(extraction_latency_ms or {})
        latency_breakdown["staging_and_resolution_ms"] = staging_ms
        total_latency_ms = int(latency_breakdown.get("total_ms", 0)) + staging_ms
        latency_breakdown["end_to_end_ms"] = total_latency_ms
        total_cost_usd = (extraction_cost_usd + stage_res.llm_cost_usd).quantize(
            Decimal("0.000001")
        )

        async with self._db.tenant_session(user_id) as session:
            staging_job = IngestJob(
                id=uuid.uuid4(),
                user_id=user_id,
                channel="csv_pdf",
                job_type=CHAT_STATEMENT_STAGING_JOB_TYPE,
                status="queued",
                attempts=1,
                extraction_tier=extraction_tier,
                latency_ms=total_latency_ms,
                estimated_cost_usd=total_cost_usd,
                payload_json={
                    "staging_version": 2,
                    "resolved_staged_transactions": [
                        r.model_dump(mode="json") for r in stage_res.staged_rows
                    ],
                    "filenames": clean_filenames,
                    "skipped_points_count": int(skipped_points_count),
                    "resolution_mode": stage_res.resolution_mode,
                    "expires_at": staging_expires.isoformat(),
                    "purged": False,
                },
                result_json={
                    "staged_count": len(stage_res.staged_rows),
                    "true_expense_count": true_expense_count,
                    "filtered_non_expense_count": filtered_non_expense_count,
                    "already_in_ledger_count": already_in_ledger_count,
                },
                created_at=now_utc,
            )
            session.add(staging_job)
            await session.flush()

            payload: dict[str, Any] = {
                "staging_job_id": str(staging_job.id),
                "filenames": clean_filenames,
                "total_staged_count": len(stage_res.staged_rows),
                "extraction_tier": extraction_tier,
                "privacy_mode": privacy_mode,
                "resolution_mode": stage_res.resolution_mode,
                "reconciliation_gate": (reconciliation or {}).get("gate", "green"),
                "as_of_date": today.isoformat(),
            }
            preview: dict[str, Any] = {
                "title": title,
                "summary": summary,
                "base_currency": base_ccy,
                "filenames": clean_filenames,
                "files_count": len(clean_filenames),
                "total_staged_count": len(stage_res.staged_rows),
                "total_rows_parsed": len(stage_res.staged_rows) + int(skipped_points_count),
                "true_expense_count": true_expense_count,
                "true_expense_total_base": str(true_expense_total_base),
                "income_count": income_count,
                "income_total_base": str(income_total_base),
                "filtered_non_expense_count": filtered_non_expense_count,
                "filtered_transfers_count": filtered_transfers_count,
                "filtered_micro_or_p2p_count": filtered_micro_or_p2p_count,
                "skipped_points_count": int(skipped_points_count),
                "already_in_ledger_count": already_in_ledger_count,
                "ambiguous_role_merchants": ambiguous_role_merchants,
                "ambiguous_merchants": ambiguous_merchants,
                "reconciliation": reconciliation,
                "privacy_mode": privacy_mode,
                "page_provenance": page_provenance or [],
                "resolution_mode": stage_res.resolution_mode,
                "tier0_resolved_count": stage_res.tier0_resolved_count,
                "llm_resolved_count": stage_res.llm_resolved_count,
                "audit_telemetry": {
                    "extraction_tier": extraction_tier,
                    "privacy_mode": privacy_mode,
                    "resolution_mode": stage_res.resolution_mode,
                    "tier0_resolved_count": stage_res.tier0_resolved_count,
                    "llm_resolved_count": stage_res.llm_resolved_count,
                    "resolution_llm_calls": stage_res.llm_calls,
                    "extraction_cost_usd": str(extraction_cost_usd.quantize(Decimal("0.000001"))),
                    "resolution_cost_usd": str(
                        stage_res.llm_cost_usd.quantize(Decimal("0.000001"))
                    ),
                    "total_cost_usd": str(total_cost_usd),
                    "latency_breakdown_ms": latency_breakdown,
                },
                "safe_to_spend_before_total": str(stage_res.safe_to_spend_before_total),
                "safe_to_spend_after_total": str(after_total),
                "safe_to_spend_before_daily": str(stage_res.safe_to_spend_before_daily),
                "safe_to_spend_after_daily": str(after_daily),
                "safe_to_spend_delta_total": str(sts_delta),
                "days_remaining": stage_res.days_remaining,
            }
            idem_key = _compute_proposal_idempotency_key(
                thread_id=thread_id,
                action_type="import_statement",
                payload=payload,
                nonce=uuid.uuid4().hex[:12],
            )
            row = AgentActionProposal(
                id=uuid.uuid4(),
                user_id=user_id,
                thread_id=thread_id,
                action_type="import_statement",
                payload_json=payload,
                preview_json=preview,
                status="pending",
                idempotency_key=idem_key,
                expires_at=proposal_expires,
                created_at=now_utc,
            )
            session.add(row)
            await session.flush()
            return proposal_row_to_card(row)

    # -----------------------------------------------------------------------
    # Confirm & Cancel (Strict RLS + TTL + Idempotency)
    # -----------------------------------------------------------------------

    async def confirm_proposal(
        self,
        *,
        user_id: uuid.UUID,
        proposal_id: uuid.UUID,
        category_overrides: dict[str, str] | None = None,
        role_overrides: dict[str, Literal["expense", "transfer", "income", "refund"]] | None = None,
        excluded_row_refs: list[str] | None = None,
    ) -> ActionConfirmResponse:
        """Execute a pending proposal strictly inside `tenant_session(user_id)`."""
        now_utc = datetime.now(UTC)
        expired_hit = False

        async with self._db.tenant_session(user_id) as session:
            proposal = (
                await session.execute(
                    select(AgentActionProposal)
                    .where(AgentActionProposal.id == proposal_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if proposal is None:
                raise ProposalNotFoundError(f"Proposal not found: {proposal_id}")

            # 1. Idempotent repeat confirmation -> never re-execute!
            if proposal.status == "confirmed":
                as_of_s = (proposal.payload_json or {}).get("as_of_date")
                as_of_d = date.fromisoformat(str(as_of_s)) if as_of_s else None
                sts = await self._sts.calculate(session, user_id=user_id, as_of_date=as_of_d)
                return ActionConfirmResponse(
                    proposal=proposal_row_to_card(proposal),
                    already_confirmed=True,
                    executed_result=dict(proposal.executed_result_json or {}),
                    safe_to_spend=sts,
                )

            if proposal.status == "cancelled":
                raise ProposalStateConflictError("Proposal was already cancelled.")

            if proposal.status == "expired" or now_utc > proposal.expires_at:
                proposal.status = "expired"
                proposal.resolved_at = now_utc
                await session.flush()
                expired_hit = True
            else:
                result_json = await self._execute_proposal_in_session(
                    session=session,
                    user_id=user_id,
                    proposal=proposal,
                    category_overrides=category_overrides,
                    role_overrides=role_overrides,
                    excluded_row_refs=excluded_row_refs,
                )
                proposal.status = "confirmed"
                proposal.resolved_at = now_utc
                proposal.executed_result_json = result_json
                await session.flush()

                as_of_s = (proposal.payload_json or {}).get("as_of_date")
                as_of_d = date.fromisoformat(str(as_of_s)) if as_of_s else None
                sts = await self._sts.calculate(session, user_id=user_id, as_of_date=as_of_d)
                return ActionConfirmResponse(
                    proposal=proposal_row_to_card(proposal),
                    already_confirmed=False,
                    executed_result=result_json,
                    safe_to_spend=sts,
                )

        if expired_hit:
            raise ProposalExpiredError("Proposal has expired (30-minute confirmation window).")
        raise ProposalStateConflictError("Unexpected proposal state.")

    async def cancel_proposal(
        self,
        *,
        user_id: uuid.UUID,
        proposal_id: uuid.UUID,
    ) -> ActionProposalCard:
        """Cancel a pending proposal without modifying any ledger tables."""
        now_utc = datetime.now(UTC)
        async with self._db.tenant_session(user_id) as session:
            proposal = (
                await session.execute(
                    select(AgentActionProposal)
                    .where(AgentActionProposal.id == proposal_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if proposal is None:
                raise ProposalNotFoundError(f"Proposal not found: {proposal_id}")
            if proposal.status == "confirmed":
                raise ProposalStateConflictError("Cannot cancel an already confirmed proposal.")
            if proposal.status == "pending":
                proposal.status = "cancelled"
                proposal.resolved_at = now_utc
                if proposal.action_type == "import_statement":
                    staging_id_raw = (proposal.payload_json or {}).get("staging_job_id")
                    if staging_id_raw:
                        try:
                            staging_uuid = uuid.UUID(str(staging_id_raw))
                            staging_job = (
                                await session.execute(
                                    select(IngestJob).where(
                                        IngestJob.id == staging_uuid,
                                        IngestJob.job_type == CHAT_STATEMENT_STAGING_JOB_TYPE,
                                    )
                                )
                            ).scalar_one_or_none()
                            if staging_job is not None:
                                await session.delete(staging_job)
                        except ValueError:
                            pass
                await session.flush()
            return proposal_row_to_card(proposal)

    async def _execute_proposal_in_session(
        self,
        *,
        session: Any,
        user_id: uuid.UUID,
        proposal: AgentActionProposal,
        category_overrides: dict[str, str] | None = None,
        role_overrides: dict[str, Literal["expense", "transfer", "income", "refund"]] | None = None,
        excluded_row_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        payload = dict(proposal.payload_json or {})
        action_type = proposal.action_type

        if action_type == "log_transaction":
            tx_idem = f"copilot:{proposal.idempotency_key}"
            existing = (
                await session.execute(
                    select(Transaction).where(Transaction.idempotency_key == tx_idem)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return {"transaction_id": str(existing.id), "deduplicated": True}

            user_row = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
            base_ccy = user_row.base_currency.upper()
            amt_orig = quantize_money(Decimal(str(payload["amount_original"])))
            ccy = str(payload["currency_original"]).upper()
            tx_type = str(payload.get("tx_type", "expense"))
            merchant = str(payload["merchant"])
            occurred_at = datetime.fromisoformat(str(payload["occurred_at"]))
            cat_slug = str(payload.get("category_slug") or "other_expense")

            cat_row = (
                await session.execute(select(Category).where(Category.slug == cat_slug))
            ).scalar_one_or_none()
            acct_id = uuid.UUID(payload["account_id"]) if payload.get("account_id") else None
            acct_row: Account | None = None
            if acct_id is not None:
                acct_row = (
                    await session.execute(select(Account).where(Account.id == acct_id))
                ).scalar_one_or_none()

            tx_date = occurred_at.astimezone(resolve_user_tz(user_row.timezone)).date()
            amt_base, quote = await self._fx.convert_amount(
                session,
                amount=amt_orig,
                from_currency=ccy,
                to_currency=base_ccy,
                as_of_date=tx_date,
            )

            lex_canon = lookup_canonical_brand(merchant, currency=ccy, tx_type=tx_type)
            tx = Transaction(
                id=uuid.uuid4(),
                user_id=user_id,
                account_id=acct_row.id if acct_row else None,
                tx_type=tx_type,
                amount_original=amt_orig,
                currency_original=ccy,
                fx_rate_to_base=quote.rate,
                amount_base=amt_base,
                occurred_at=occurred_at,
                merchant_raw_sanitized=merchant,
                merchant_normalized=merchant,
                canonical_brand=lex_canon.canonical_brand if lex_canon else None,
                category_id=cat_row.id if cat_row else None,
                source_channel=str(payload.get("source_channel") or "quick_text"),
                confidence_score=1.0,
                status="auto_confirmed",
                idempotency_key=tx_idem,
                metadata_json={
                    "created_by_copilot": True,
                    "proposal_id": str(proposal.id),
                    "fx_source": quote.source,
                    **({"note": payload["note"]} if payload.get("note") else {}),
                },
            )
            session.add(tx)
            await session.flush()

            # Adjust matched liquid account balance deterministically
            if (
                acct_row is not None
                and acct_row.account_type in LIQUID_ACCOUNT_TYPES
                and getattr(acct_row, "usage_mode", "daily") != "savings_investment"
            ):
                if acct_row.currency.upper() == ccy:
                    acct_delta = amt_orig
                else:
                    acct_delta, _ = await self._fx.convert_amount(
                        session,
                        amount=amt_orig,
                        from_currency=ccy,
                        to_currency=acct_row.currency.upper(),
                        as_of_date=tx_date,
                    )
                if tx_type == "expense":
                    acct_row.current_balance = quantize_money(
                        Decimal(acct_row.current_balance) - acct_delta
                    )
                elif tx_type in ("income", "refund"):
                    acct_row.current_balance = quantize_money(
                        Decimal(acct_row.current_balance) + acct_delta
                    )
                await session.flush()

            return {
                "transaction_id": str(tx.id),
                "amount_original": str(amt_orig),
                "currency_original": ccy,
                "amount_base": str(amt_base),
                "category_slug": cat_slug,
                "account_name": acct_row.name if acct_row else None,
            }

        if action_type == "update_transaction":
            tx_id = uuid.UUID(str(payload["transaction_id"]))
            tx = (
                await session.execute(select(Transaction).where(Transaction.id == tx_id))
            ).scalar_one_or_none()
            if tx is None:
                raise ProposalNotFoundError(f"Transaction not found: {tx_id}")

            new_cat_slug = payload.get("new_category_slug")
            new_tx_type = payload.get("new_tx_type")
            new_merch = payload.get("new_merchant_normalized")
            new_amt_raw = payload.get("new_amount_original")
            learn_mem = bool(payload.get("learn_merchant_memory", True))

            if new_amt_raw is not None:
                user_row = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one()
                new_amt = quantize_money(Decimal(str(new_amt_raw)))
                tx_d = tx.occurred_at.astimezone(resolve_user_tz(user_row.timezone)).date()
                new_base, q = await self._fx.convert_amount(
                    session,
                    amount=new_amt,
                    from_currency=tx.currency_original,
                    to_currency=user_row.base_currency,
                    as_of_date=tx_d,
                )
                tx.amount_original = new_amt
                tx.fx_rate_to_base = q.rate
                tx.amount_base = new_base

            memory_learned = False
            if learn_mem and (new_cat_slug or new_tx_type or new_merch):
                fb = await self._get_categorizer().apply_hitl_feedback(
                    session,
                    user_id=user_id,
                    transaction_id=tx.id,
                    category_slug=new_cat_slug,
                    tx_type=new_tx_type,
                    merchant_normalized=new_merch,
                )
                memory_learned = fb.memory_id is not None
            else:
                if new_cat_slug:
                    cat = (
                        await session.execute(select(Category).where(Category.slug == new_cat_slug))
                    ).scalar_one_or_none()
                    if cat is not None:
                        tx.category_id = cat.id
                if new_tx_type:
                    tx.tx_type = str(new_tx_type)
                if new_merch:
                    tx.merchant_normalized = str(new_merch)
                tx.status = "auto_confirmed"

            meta = dict(tx.metadata_json or {})
            meta["user_edited"] = True
            meta["updated_by_copilot_proposal_id"] = str(proposal.id)
            tx.metadata_json = meta
            await session.flush()

            return {
                "transaction_id": str(tx.id),
                "category_slug": new_cat_slug,
                "tx_type": tx.tx_type,
                "merchant": tx.merchant_normalized or tx.merchant_raw_sanitized,
                "amount_original": str(tx.amount_original),
                "amount_base": str(tx.amount_base),
                "memory_learned": memory_learned,
            }

        if action_type == "upsert_fixed_obligation":
            existing_id = payload.get("existing_obligation_id")
            amt = quantize_money(Decimal(str(payload["amount"])))
            ccy = str(payload["currency"]).upper()
            cadence = str(payload["cadence"])
            due_d = date.fromisoformat(str(payload["next_due_date"]))
            ob: RecurringObligation | None = None
            if existing_id:
                ob = (
                    await session.execute(
                        select(RecurringObligation).where(
                            RecurringObligation.id == uuid.UUID(str(existing_id))
                        )
                    )
                ).scalar_one_or_none()

            if ob is not None:
                ob.name = str(payload["name"])
                ob.merchant_pattern = str(payload["merchant_pattern"])
                ob.amount = amt
                ob.currency = ccy
                ob.cadence = cadence
                ob.next_due_date = due_d
                ob.is_confirmed = True
            else:
                ob = RecurringObligation(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    name=str(payload["name"]),
                    merchant_pattern=str(payload["merchant_pattern"]),
                    amount=amt,
                    currency=ccy,
                    cadence=cadence,
                    next_due_date=due_d,
                    is_confirmed=True,
                    detected_by="user",
                )
                session.add(ob)
            await session.flush()
            return {
                "obligation_id": str(ob.id),
                "operation": payload.get("operation", "create"),
                "name": ob.name,
                "amount": str(ob.amount),
                "currency": ob.currency,
                "cadence": ob.cadence,
                "next_due_date": ob.next_due_date.isoformat(),
            }

        if action_type == "update_budget_profile":
            user_row = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
            s_json = dict(user_row.settings_json or {})
            updates = dict(payload.get("settings_updates") or {})
            s_json.update(updates)
            user_row.settings_json = s_json
            await session.flush()
            return {
                "updated_settings": updates,
                "base_currency": user_row.base_currency.upper(),
            }

        if action_type == "import_statement":
            staging_id_raw = payload.get("staging_job_id")
            if not staging_id_raw:
                raise ProposalStateConflictError("Missing staging job reference.")
            try:
                staging_uuid = uuid.UUID(str(staging_id_raw))
            except ValueError as exc:
                raise ProposalStateConflictError("Invalid staging job reference.") from exc

            staging_job = (
                await session.execute(
                    select(IngestJob)
                    .where(
                        IngestJob.id == staging_uuid,
                        IngestJob.job_type == CHAT_STATEMENT_STAGING_JOB_TYPE,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if staging_job is None:
                raise ProposalStateConflictError("Staged statement job not found or cancelled.")

            job_payload = dict(staging_job.payload_json or {})
            if job_payload.get("purged"):
                raise ProposalStateConflictError("Staged statement data was already purged.")
            if datetime.now(UTC) - staging_job.created_at > timedelta(
                hours=STATEMENT_STAGING_TTL_HOURS
            ):
                staging_job.payload_json = {"purged": True, "reason": "expired"}
                staging_job.status = "failed"
                staging_job.error_code = "expired"
                await session.flush()
                raise ProposalExpiredError("Staged statement data has expired (24h limit).")

            cats = {c.slug: c for c in (await session.execute(select(Category))).scalars().all()}

            # Phase 2 Zero-Drift Deterministic Commit from frozen `resolved_staged_transactions`
            if "resolved_staged_transactions" in job_payload:
                frozen_rows = [
                    ResolvedStagedTransaction.model_validate(r)
                    for r in (job_payload.get("resolved_staged_transactions") or [])
                ]
                final_rows, overrides_applied_count, excluded_count, rules_to_learn = (
                    apply_role_and_category_overrides_to_staged(
                        staged_rows=frozen_rows,
                        category_overrides=category_overrides,
                        role_overrides=role_overrides,
                        excluded_row_refs=excluded_row_refs,
                        cat_by_slug=cats,
                    )
                )

                # Promote both role_overrides AND category_overrides into `user_rules` +
                # `category_memory`
                rules_learned_count = 0
                memory_entries: list[tuple[str, uuid.UUID]] = []
                if rules_to_learn:
                    existing_rules = list(
                        (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
                        .scalars()
                        .all()
                    )
                    for disp, cat_row, target_tt in rules_to_learn:
                        m_key = normalize_merchant_key(disp).lower()
                        existing_rule = next(
                            (
                                r
                                for r in existing_rules
                                if normalize_merchant_key(
                                    str(
                                        (r.match_condition_json or {}).get("merchant_contains")
                                        or ""
                                    )
                                ).lower()
                                == m_key
                            ),
                            None,
                        )
                        if existing_rule is not None:
                            existing_rule.target_category_id = cat_row.id
                            if target_tt:
                                existing_rule.target_tx_type = target_tt
                        else:
                            session.add(
                                UserRule(
                                    id=uuid.uuid4(),
                                    user_id=user_id,
                                    match_condition_json={"merchant_contains": disp[:255]},
                                    target_category_id=cat_row.id,
                                    target_tx_type=target_tt,
                                    priority=50,
                                )
                            )
                        rules_learned_count += 1
                        memory_entries.append((disp[:255], cat_row.id))

                    if memory_entries:
                        await self._get_categorizer().seed_category_memory_batch(
                            session,
                            user_id=user_id,
                            entries=memory_entries,
                        )
                    await session.flush()

                # Pure Deterministic Ledger Write (0 LLM calls, 0% Preview-vs-Confirm drift!)
                existing_idems: set[str] = set()
                all_idem_keys = [r.idempotency_key for r in final_rows]
                for k_start in range(0, len(all_idem_keys), 500):
                    chunk_keys = all_idem_keys[k_start : k_start + 500]
                    existing_idems.update(
                        (
                            await session.execute(
                                select(Transaction.idempotency_key).where(
                                    Transaction.user_id == user_id,
                                    Transaction.idempotency_key.in_(chunk_keys),
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                created_count = 0
                skipped_dup_count = 0
                committed_true_expense_total = Decimal("0.0000")
                seen_batch_idems: set[str] = set()

                for r in final_rows:
                    if (
                        r.duplicate_of_tx_id is not None
                        or r.idempotency_key in existing_idems
                        or r.idempotency_key in seen_batch_idems
                    ):
                        skipped_dup_count += 1
                        continue
                    seen_batch_idems.add(r.idempotency_key)
                    cat_obj = cats.get(r.category_slug) or cats.get("other_expense")
                    acct_uuid = uuid.UUID(r.account_id) if r.account_id else None
                    tx_status = (
                        "needs_review"
                        if (r.needs_role_review or r.needs_category_review)
                        and r.confidence < self._settings.hitl_confidence_threshold
                        else "auto_confirmed"
                    )
                    tx_meta = dict(r.metadata)
                    tx_meta["imported_via_chat_proposal"] = str(proposal.id)
                    tx_meta["fx_source"] = r.fx_source
                    if r.note:
                        tx_meta["note"] = r.note

                    session.add(
                        Transaction(
                            id=uuid.uuid4(),
                            user_id=user_id,
                            account_id=acct_uuid,
                            tx_type=r.tx_type,
                            amount_original=r.amount_original,
                            currency_original=r.currency_original,
                            fx_rate_to_base=r.fx_rate_to_base,
                            amount_base=r.amount_base,
                            occurred_at=r.occurred_at,
                            merchant_raw_sanitized=r.merchant_raw_sanitized,
                            merchant_normalized=r.merchant_normalized,
                            canonical_brand=r.canonical_brand,
                            category_id=cat_obj.id if cat_obj else None,
                            source_channel="csv_pdf",
                            confidence_score=r.confidence,
                            status=tx_status,
                            idempotency_key=r.idempotency_key,
                            metadata_json=tx_meta,
                        )
                    )
                    created_count += 1
                    if r.tx_type == "expense":
                        committed_true_expense_total += r.amount_base

                # Best-effort batch upsert of unique merchants into `merchant_entity_memory` (0 LLM
                # calls)
                unique_entity_rows: dict[str, ResolvedStagedTransaction] = {}
                for r in final_rows:
                    if r.duplicate_of_tx_id is not None:
                        continue
                    ek = normalize_entity_key(r.merchant_raw_sanitized)
                    if ek and ek not in unique_entity_rows:
                        unique_entity_rows[ek] = r
                if unique_entity_rows:
                    try:
                        ent_list = list(unique_entity_rows.values())
                        for b_start in range(0, len(ent_list), 64):
                            batch = ent_list[b_start : b_start + 64]
                            texts = [
                                build_entity_embedding_text(
                                    merchant_raw=er.merchant_raw_sanitized,
                                    canonical_brand=er.canonical_brand,
                                    aliases=er.multilingual_aliases,
                                    category_slug=er.category_slug,
                                )
                                for er in batch
                            ]
                            emb_res = await self._gateway.embed(texts, dimensions=768)
                            for er, vec in zip(batch, emb_res.embeddings, strict=True):
                                cat_obj = cats.get(er.category_slug)
                                await self._entity_resolver.upsert_entity_memory(
                                    session,
                                    user_id=user_id,
                                    merchant_raw=er.merchant_raw_sanitized,
                                    canonical_brand=er.canonical_brand,
                                    aliases=er.multilingual_aliases,
                                    category_id=cat_obj.id if cat_obj else None,
                                    category_slug=er.category_slug,
                                    tx_type_hint=er.tx_type,
                                    source=(
                                        "brand_lexicon"
                                        if er.resolution_tier == "tier0_brand_lexicon"
                                        else "llm_ingestion"
                                    ),
                                    confidence=er.confidence,
                                    embedding=vec,
                                )
                    except Exception as exc:
                        import logging

                        logging.getLogger(__name__).debug(
                            "Best-effort entity memory upsert skipped: %s", exc
                        )

                staging_job.payload_json = {
                    "purged": True,
                    "imported_count": created_count,
                    "proposal_id": str(proposal.id),
                }
                staging_job.status = "done"
                staging_job.completed_at = datetime.now(UTC)
                await session.flush()

                return {
                    "staging_job_id": str(staging_job.id),
                    "imported_transactions_count": created_count,
                    "skipped_duplicates_count": skipped_dup_count,
                    "excluded_rows_count": excluded_count,
                    "category_overrides_applied": overrides_applied_count,
                    "role_overrides_applied": len(role_overrides or {}),
                    "rules_learned_count": rules_learned_count,
                    "memories_learned_count": len(memory_entries),
                    "committed_true_expense_total_base": str(
                        quantize_money(committed_true_expense_total)
                    ),
                }

            # Legacy fallback for pre-Phase-2 staged jobs without `resolved_staged_transactions`
            raw_rows = list(job_payload.get("staged_transactions") or [])
            staged_items = [ExtractedTransactionItem.model_validate(r) for r in raw_rows]
            # Build normalized override map: merchant_key_lower -> Category
            valid_overrides: dict[str, Category] = {}
            display_by_key: dict[str, str] = {}
            for raw_k, raw_slug in (category_overrides or {}).items():
                k_norm = normalize_merchant_key(str(raw_k)).lower()
                s_norm = str(raw_slug or "").strip().lower()
                if k_norm and s_norm in cats:
                    valid_overrides[k_norm] = cats[s_norm]
                    display_by_key[k_norm] = normalize_merchant_key(str(raw_k))

            # Prefer original display names from preview.ambiguous_merchants when available
            for amb in (proposal.preview_json or {}).get("ambiguous_merchants") or []:
                if isinstance(amb, dict):
                    ak = normalize_merchant_key(str(amb.get("merchant_key") or "")).lower()
                    ad = str(amb.get("merchant_display") or "").strip()
                    if ak in display_by_key and ad:
                        display_by_key[ak] = ad

            overrides_applied_count = 0
            for item in staged_items:
                item_key = normalize_merchant_key(item.merchant_normalized or item.merchant).lower()
                matched_cat = valid_overrides.get(item_key)
                if matched_cat is None:
                    # Also check raw merchant key
                    matched_cat = valid_overrides.get(normalize_merchant_key(item.merchant).lower())
                if matched_cat is not None:
                    item.category_hint = matched_cat.slug
                    item.category_hint_source = "user_override"
                    meta = dict(item.metadata or {})
                    meta["clarification_locked"] = True
                    item.metadata = meta
                    if matched_cat.slug in (
                        "internal_transfer",
                        "card_repayment",
                        "ewallet_topup",
                        "investment_savings",
                    ):
                        item.tx_type = "transfer"
                    overrides_applied_count += 1
                    if item_key in display_by_key and item.merchant_normalized:
                        display_by_key[item_key] = item.merchant_normalized

            # Learn overrides into both `user_rules` and `category_memory` inside the same session
            rules_learned_count = 0
            legacy_memory_entries: list[tuple[str, uuid.UUID]] = []
            if valid_overrides:
                existing_rules = list(
                    (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
                    .scalars()
                    .all()
                )
                for m_key, cat_row in valid_overrides.items():
                    disp = display_by_key.get(m_key, m_key)[:255]
                    existing_rule = next(
                        (
                            r
                            for r in existing_rules
                            if str((r.match_condition_json or {}).get("merchant_contains") or "")
                            .strip()
                            .lower()
                            == m_key
                        ),
                        None,
                    )
                    target_tt = "transfer" if cat_row.kind == "transfer" else None
                    if existing_rule is not None:
                        existing_rule.target_category_id = cat_row.id
                        if target_tt:
                            existing_rule.target_tx_type = target_tt
                    else:
                        session.add(
                            UserRule(
                                id=uuid.uuid4(),
                                user_id=user_id,
                                match_condition_json={"merchant_contains": disp},
                                target_category_id=cat_row.id,
                                target_tx_type=target_tt,
                                priority=50,
                            )
                        )
                    rules_learned_count += 1
                    legacy_memory_entries.append((disp, cat_row.id))

                if legacy_memory_entries:
                    await self._get_categorizer().seed_category_memory_batch(
                        session,
                        user_id=user_id,
                        entries=legacy_memory_entries,
                    )
                await session.flush()

            from app.ingestion.service import IngestionService

            ingest_svc = IngestionService(
                db=self._db,
                gateway=self._gateway,
                fx_service=self._fx,
                settings=self._settings,
            )
            t0 = time.perf_counter()
            tier = "llm" if payload.get("extraction_tier") == "llm" else "template"
            legacy_batch = ExtractedTransactionBatch(
                items=staged_items,
                source_channel="csv_pdf",
                extraction_notes="chat_statement_confirmed_import",
                is_financial_document=bool(staged_items),
            )
            ingest_res = await ingest_svc._persist_batch(
                user_id=user_id,
                channel="csv_pdf",
                batch=legacy_batch,
                telemetry=ExtractionTelemetry(
                    extraction_tier=tier,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    estimated_cost_usd=Decimal("0.000000"),
                ),
                extra_metadata={
                    "imported_via_chat_proposal": str(proposal.id),
                },
                existing_session=session,
            )

            staging_job.payload_json = {
                "purged": True,
                "imported_count": ingest_res.transactions_created,
                "proposal_id": str(proposal.id),
            }
            staging_job.status = "done"
            staging_job.completed_at = datetime.now(UTC)
            await session.flush()

            return {
                "staging_job_id": str(staging_job.id),
                "imported_transactions_count": ingest_res.transactions_created,
                "skipped_duplicates_count": ingest_res.transactions_skipped_duplicate,
                "category_overrides_applied": overrides_applied_count,
                "rules_learned_count": rules_learned_count,
                "memories_learned_count": len(legacy_memory_entries),
            }

        if action_type == "teach_merchant_rule":
            merchant_raw = str(payload["merchant_raw"]).strip()
            frozen_raws = [
                str(m).strip()
                for m in (payload.get("matched_raw_merchants") or [])
                if str(m).strip()
            ]
            canonical_brand = payload.get("canonical_brand")
            display_label = payload.get("display_label")
            aliases = list(payload.get("aliases") or [])
            exclude_from_brand = payload.get("exclude_from_brand")
            semantic_note = payload.get("semantic_note")
            teach_cat_slug = payload.get("category_slug")
            teach_tx_type = payload.get("tx_type")
            apply_to_existing = bool(payload.get("apply_to_existing", True))

            teach_cat_row: Category | None = None
            if teach_cat_slug:
                teach_cat_row = (
                    await session.execute(
                        select(Category).where(Category.slug == str(teach_cat_slug))
                    )
                ).scalar_one_or_none()

            # Build deduplicated descriptor list (`merchant_raw` + all frozen
            # `matched_raw_merchants`)
            descriptors_to_persist: list[str] = []
            seen_desc_keys: set[str] = set()
            for cand in [merchant_raw, *frozen_raws]:
                dk = normalize_entity_key(cand)
                if dk and dk not in seen_desc_keys:
                    seen_desc_keys.add(dk)
                    descriptors_to_persist.append(cand)
            descriptors_to_persist = descriptors_to_persist[:20]

            # 1. Upsert unified `merchant_entity_memory` (`user_taught`) for every matched
            # descriptor
            mem_row = None
            for desc in descriptors_to_persist:
                desc_aliases = list(dict.fromkeys([*aliases, merchant_raw, desc]))
                upserted = await self._entity_resolver.upsert_entity_memory(
                    session,
                    user_id=user_id,
                    merchant_raw=desc,
                    canonical_brand=canonical_brand,
                    display_label=display_label,
                    aliases=desc_aliases,
                    add_excluded_brands=[exclude_from_brand] if exclude_from_brand else None,
                    semantic_note=semantic_note,
                    category_id=teach_cat_row.id if teach_cat_row else None,
                    category_slug=teach_cat_row.slug if teach_cat_row else None,
                    tx_type_hint=teach_tx_type,
                    source="user_taught",
                    confidence=1.0,
                )
                if mem_row is None:
                    mem_row = upserted
            assert mem_row is not None

            # 2. Promote into deterministic `user_rules` + `category_memory` for every matched
            # descriptor
            rule_id_str: str | None = None
            if teach_cat_row is not None or teach_tx_type is not None:
                existing_rules = list(
                    (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
                    .scalars()
                    .all()
                )
                cat_mem_entries: list[tuple[str, uuid.UUID]] = []
                for desc in descriptors_to_persist:
                    m_key_low = normalize_merchant_key(desc).lower()
                    existing_rule = next(
                        (
                            r
                            for r in existing_rules
                            if normalize_merchant_key(
                                str((r.match_condition_json or {}).get("merchant_contains") or "")
                            ).lower()
                            == m_key_low
                        ),
                        None,
                    )
                    if existing_rule is not None:
                        if teach_cat_row is not None:
                            existing_rule.target_category_id = teach_cat_row.id
                        if teach_tx_type is not None:
                            existing_rule.target_tx_type = str(teach_tx_type)
                        if rule_id_str is None:
                            rule_id_str = str(existing_rule.id)
                    else:
                        new_rule = UserRule(
                            id=uuid.uuid4(),
                            user_id=user_id,
                            match_condition_json={"merchant_contains": desc[:255]},
                            target_category_id=teach_cat_row.id if teach_cat_row else None,
                            target_tx_type=str(teach_tx_type) if teach_tx_type else None,
                            priority=40,
                        )
                        session.add(new_rule)
                        existing_rules.append(new_rule)
                        await session.flush()
                        if rule_id_str is None:
                            rule_id_str = str(new_rule.id)
                    if teach_cat_row is not None:
                        cat_mem_entries.append((desc[:255], teach_cat_row.id))

                if cat_mem_entries:
                    await self._get_categorizer().seed_category_memory_batch(
                        session,
                        user_id=user_id,
                        entries=cat_mem_entries,
                    )

            # 3. Bulk-update historical transactions matching frozen descriptors OR 4-axis matcher
            # (0% drift)
            updated_count = 0
            if apply_to_existing:
                all_txs = list(
                    (
                        await session.execute(
                            select(Transaction).where(Transaction.status != "merged_duplicate")
                        )
                    )
                    .scalars()
                    .all()
                )
                frozen_raw_set = set(frozen_raws)
                excl_low = exclude_from_brand.strip().lower() if exclude_from_brand else None
                is_excl = bool(excl_low)
                for tx in all_txs:
                    if not (
                        (frozen_raw_set and tx.merchant_raw_sanitized in frozen_raw_set)
                        or _tx_matches_teach_target(
                            tx,
                            clean_target=merchant_raw,
                            clean_brand=str(canonical_brand) if canonical_brand else None,
                            is_exclusion=is_excl,
                        )
                    ):
                        continue
                    changed = False
                    if teach_cat_row is not None and tx.category_id != teach_cat_row.id:
                        tx.category_id = teach_cat_row.id
                        changed = True
                    if teach_tx_type is not None and tx.tx_type != teach_tx_type:
                        tx.tx_type = str(teach_tx_type)
                        changed = True
                    if canonical_brand is not None and tx.canonical_brand != canonical_brand:
                        tx.canonical_brand = str(canonical_brand)
                        changed = True
                    if excl_low and tx.canonical_brand and tx.canonical_brand.lower() == excl_low:
                        tx.canonical_brand = None
                        changed = True
                    if tx.status in ("pending_review", "needs_review"):
                        changed = True
                    if changed:
                        tx.status = "auto_confirmed"
                        meta = dict(tx.metadata_json or {})
                        meta["updated_by_teach_proposal_id"] = str(proposal.id)
                        tx.metadata_json = meta
                        updated_count += 1

            await session.flush()
            return {
                "entity_memory_id": str(mem_row.id),
                "merchant_raw": merchant_raw,
                "matched_raw_merchants": descriptors_to_persist,
                "canonical_brand": mem_row.canonical_brand,
                "display_label": mem_row.display_label,
                "excluded_brands": list(mem_row.excluded_brands_json or []),
                "category_slug": teach_cat_row.slug if teach_cat_row else None,
                "tx_type": teach_tx_type,
                "rule_id": rule_id_str,
                "updated_transactions_count": updated_count,
            }

        if action_type == "reconcile_account_balance":
            acct_uuid = uuid.UUID(str(payload["account_id"]))
            actual_bal = quantize_money(Decimal(str(payload["actual_balance"])))
            rec_res = await self._reconciler.reconcile(
                session,
                user_id=user_id,
                account_id=acct_uuid,
                actual_balance=actual_bal,
                note=payload.get("note"),
            )
            return {
                "account_id": str(rec_res.account_id),
                "account_name": rec_res.account_name,
                "currency": rec_res.currency,
                "previous_balance": str(rec_res.previous_balance),
                "actual_balance": str(rec_res.actual_balance),
                "drift_original": str(rec_res.drift_original),
                "drift_base": str(rec_res.drift_base),
                "adjustment_transaction_id": (
                    str(rec_res.adjustment_tx_id) if rec_res.adjustment_tx_id else None
                ),
            }

        raise ProposalStateConflictError(f"Unsupported action_type: {action_type}")
