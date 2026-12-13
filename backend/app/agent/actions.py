"""Pillar 4 Strict Propose-then-Confirm Action Service (4 Typed HITL Write Tools).

Invariants:
- 0% LLM direct DB writes: every write intent creates a server-persisted
  `AgentActionProposal` row (RLS-enforced, 30-minute TTL, deterministic idempotency key)
  with exact Python `Decimal` previews including Safe-to-Spend before -> after.
- Ledger tables (`transactions`, `accounts`, `recurring_obligations`, `users`) are
  mutated ONLY when the user explicitly calls Confirm on a valid pending proposal.
- Confirming the same proposal twice is 100% idempotent (zero duplicate transactions).
- Cancelled or expired proposals are strictly rejected.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import uuid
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
    RecurringObligation,
    Transaction,
    User,
)
from app.ledger.fx_service import FxService, quantize_money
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
]
ProposalStatus = Literal["pending", "confirmed", "cancelled", "expired"]
PROPOSAL_TTL_MINUTES = 30

_ALLOWED_TX_TYPES: frozenset[str] = frozenset({"expense", "income", "transfer", "refund"})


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

    @field_validator(
        "amount",
        "search_amount",
        "new_amount",
        "monthly_income_base",
        "savings_goal_base",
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


def proposal_row_to_card(row: AgentActionProposal) -> ActionProposalCard:
    """Convert an `AgentActionProposal` ORM row to its API/UI `ActionProposalCard`."""
    preview = dict(row.preview_json or {})
    return ActionProposalCard(
        id=row.id,
        thread_id=row.thread_id,
        action_type=row.action_type,  # type: ignore[arg-type]
        status=row.status,  # type: ignore[arg-type]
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
                    "Khoản giao dịch này số tiền là bao nhiêu (Yên hay VND) để mình tạo thẻ xác nhận nhé?"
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

            accounts = list((await ro.execute(select(Account).order_by(Account.created_at.asc()))).scalars().all())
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
            "as_of_date": as_of_date.isoformat(),
        }
        title = (
            f"Ghi giao dịch · {clean_merchant}"
            if locale == "vi"
            else (f"取引を記録 · {clean_merchant}" if locale == "ja" else f"Log transaction · {clean_merchant}")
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
                    "Bạn muốn sửa thông tin nào của giao dịch (danh mục, loại giao dịch, tên cửa hàng, hay số tiền)?"
                    if locale == "vi"
                    else "What would you like to update on this transaction (category, type, merchant, or amount)?"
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
                    else "I found multiple matching transactions. Which one would you like to update?\n"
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
                        else "I couldn't find a matching transaction. Could you share the merchant name, date, or amount?"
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

            new_tx_type = (
                intent.new_tx_type if intent.new_tx_type in _ALLOWED_TX_TYPES else None
            )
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
                    "Bạn cho mình biết tên khoản cố định (ví dụ Tiền nhà, Internet) và số tiền mỗi kỳ nhé?"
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
            (f"Cập nhật chi cố định · {clean_name}" if operation == "update" else f"Thêm chi cố định · {clean_name}")
            if locale == "vi"
            else (f"Update fixed bill · {clean_name}" if operation == "update" else f"Add fixed bill · {clean_name}")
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
                    "Bạn muốn cập nhật thu nhập hàng tháng, ngày nhận lương (1–28), hay mục tiêu tiết kiệm bao nhiêu?"
                    if locale == "vi"
                    else "Would you like to update your monthly income, payday (1–28), or monthly savings target?"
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
    # Confirm & Cancel (Strict RLS + TTL + Idempotency)
    # -----------------------------------------------------------------------

    async def confirm_proposal(
        self,
        *,
        user_id: uuid.UUID,
        proposal_id: uuid.UUID,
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
                await session.flush()
            return proposal_row_to_card(proposal)

    async def _execute_proposal_in_session(
        self,
        *,
        session: Any,
        user_id: uuid.UUID,
        proposal: AgentActionProposal,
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
                category_id=cat_row.id if cat_row else None,
                source_channel="quick_text",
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

        raise ProposalStateConflictError(f"Unsupported action_type: {action_type}")
