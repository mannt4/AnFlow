"""Shared Pydantic schemas & deterministic slot/math helpers for Onboarding Brain.

Separates pure data contracts and 0%-LLM-arithmetic Decimal helpers from:
- `onboarding_graph.py` (LangGraph 6-node conversational state machine)
- `onboarding_agent.py` (RLS session persistence & atomic ledger commit service)
"""

from __future__ import annotations

import calendar
import re
import unicodedata
import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.ingestion.schemas import ExtractedTransactionItem, TxType
from app.intelligence.memory import _rule_matches
from app.intelligence.onboarding_profiler import (
    EMAIL_AUTOFORWARD_CAPABLE_BANKS,
    AccountTypeLiteral,
    AccountUsageMode,
    AmbiguousCluster,
    OnboardingLang,
    PresetKey,
    SavingsPresetOption,
    _clamp_day,
    _format_money_clean,
    build_savings_presets,
)
from app.ledger.fx_service import fallback_cross_rate, quantize_money

ONBOARDING_SESSION_JOB_TYPE = "onboarding_agent_session"
MAX_ONBOARDING_TURNS = 6
MAX_CLARIFICATION_TURNS = 2
MAX_FOLLOWUP_TURNS = 1
MAX_DIALOGUE_TURNS_STORED = 20

OnboardingTurnIntent = Literal[
    "provide_info",
    "correct_previous",
    "ask_question",
    "decline_slot",
    "ready_now",
    "offtopic_or_injection",
]


# ---------------------------------------------------------------------------
# Slot & Session State Schemas
# ---------------------------------------------------------------------------


class LifeSituationSlot(BaseModel):
    work_mode: Literal["fulltime_jp", "student_parttime", "freelance_other"] | None = None
    sends_remittance_vn: bool | None = None
    has_vn_trip_account: bool | None = None
    household_mode: Literal["solo", "couple_shared", "family"] | None = None
    housing_type: Literal["apartment", "sharehouse_dorm", "company_housing", "other"] | None = None
    notes: str | None = None


class IncomeSlot(BaseModel):
    monthly_income_jpy: Decimal | None = None
    payday_day: int | None = Field(default=None, ge=1, le=31)
    source: Literal["user", "statement"] | None = None
    income_stability: Literal["fixed", "variable"] = "fixed"
    income_min_jpy: Decimal | None = None
    income_max_jpy: Decimal | None = None
    income_declined: bool = False
    has_semiannual_bonus: bool | None = None


class FixedObligationSlot(BaseModel):
    id: str
    name: str
    amount: Decimal
    currency: Literal["JPY", "VND"] = "JPY"
    due_day: int = Field(default=25, ge=1, le=28)
    category_slug: str = "housing_rent"
    source: Literal["user", "statement"] = "user"


class PaymentRailSlot(BaseModel):
    institution: str
    name: str | None = None
    account_type: AccountTypeLiteral = "bank"
    currency: Literal["JPY", "VND"] = "JPY"
    usage_mode: AccountUsageMode = "daily"
    opening_balance: Decimal = Decimal("0")


class SavingsGoalSlot(BaseModel):
    preset_key: PresetKey | None = None
    monthly_savings_jpy: Decimal | None = None


class StatementSummarySlot(BaseModel):
    files_count: int = 0
    staged_tx_count: int = 0
    observed_span_days: int = 0
    detected_institutions: list[str] = Field(default_factory=list)
    ambiguous_clusters: list[AmbiguousCluster] = Field(default_factory=list)
    email_autoforward_banks: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class OnboardingSlots(BaseModel):
    life_situation: LifeSituationSlot = Field(default_factory=LifeSituationSlot)
    income: IncomeSlot = Field(default_factory=IncomeSlot)
    fixed_obligations: list[FixedObligationSlot] = Field(default_factory=list)
    fixed_obligations_confirmed: bool = False
    payment_rails: list[PaymentRailSlot] = Field(default_factory=list)
    payment_rails_confirmed: bool = False
    savings_goal: SavingsGoalSlot = Field(default_factory=SavingsGoalSlot)
    statement_summary: StatementSummarySlot = Field(default_factory=StatementSummarySlot)


class QuestionOption(BaseModel):
    id: str
    label: str
    sublabel: str | None = None
    value_hint: str | None = None


class OnboardingQuestionCard(BaseModel):
    question_id: str
    target_slot: str
    eyebrow: str
    assistant_ack: str
    question_text: str
    selection_mode: Literal["single", "multi"] = "single"
    options: list[QuestionOption] = Field(default_factory=list)
    input_placeholder: str = ""
    allow_statement_upload: bool = False
    allow_skip: bool = True


class UnderstoodPill(BaseModel):
    slot: str
    label: str
    value: str


class DialogueTurn(BaseModel):
    """PII-scrubbed conversational turn stored in rolling dialogue memory."""

    turn_index: int
    role: Literal["user", "assistant"]
    intent: str | None = None
    content: str
    target_slot: str | None = None


# ---------------------------------------------------------------------------
# Split Flat LLM Structured Output Contracts & Server-Side Chip Effects
# ---------------------------------------------------------------------------


class FixedObligationPatch(BaseModel):
    name: str
    amount: Decimal
    currency: Literal["JPY", "VND"] = "JPY"
    due_day: int = Field(default=25, ge=1, le=28)
    category_slug: str = "housing_rent"


class PaymentRailPatch(BaseModel):
    institution: str
    name: str | None = None
    account_type: AccountTypeLiteral = "bank"
    currency: Literal["JPY", "VND"] = "JPY"
    usage_mode: AccountUsageMode | None = None


class ClusterResolutionPatch(BaseModel):
    cluster_id: str
    choice: Literal[
        "family_fixed",
        "self_transfer",
        "one_off_expense",
        "recurring_savings",
        "one_off_transfer",
        "occasional_trip",
        "daily",
    ]


class SlotPatch(BaseModel):
    """Flat extraction/correction patch emitted by Extractor LLM or Structured Chip Effect."""

    work_mode: Literal["fulltime_jp", "student_parttime", "freelance_other"] | None = None
    sends_remittance_vn: bool | None = None
    has_vn_trip_account: bool | None = None
    household_mode: Literal["solo", "couple_shared", "family"] | None = None
    housing_type: Literal["apartment", "sharehouse_dorm", "company_housing", "other"] | None = None
    notes: str | None = None
    monthly_income_jpy: Decimal | None = None
    income_stability: Literal["fixed", "variable"] | None = None
    income_min_jpy: Decimal | None = None
    income_max_jpy: Decimal | None = None
    hourly_rate_jpy: Decimal | None = None
    weekly_hours: Decimal | None = None
    income_declined: bool | None = None
    has_semiannual_bonus: bool | None = None
    payday_day: int | None = Field(default=None, ge=1, le=31)
    fixed_obligations_to_add: list[FixedObligationPatch] = Field(default_factory=list)
    fixed_obligations_to_remove: list[str] = Field(default_factory=list)
    fixed_obligations_confirmed: bool | None = None
    payment_rails_to_add: list[PaymentRailPatch] = Field(default_factory=list)
    payment_rails_to_remove: list[str] = Field(default_factory=list)
    payment_rails_confirmed: bool | None = None
    savings_preset_key: PresetKey | None = None
    monthly_savings_jpy: Decimal | None = None
    resolved_clusters: list[ClusterResolutionPatch] = Field(default_factory=list)


class ChipEffect(BaseModel):
    """Server-side structured payload attached to AI-generated adaptive chips."""

    kind: Literal[
        "patch_slots",
        "context_signal",
        "decline_slot",
        "confirm_slot",
        "ready_now",
    ] = "patch_slots"
    target_slot: str | None = None
    slot_patch: SlotPatch | None = None
    context_note: str | None = None


class PlannedChipSpec(BaseModel):
    """Adaptive chip proposed by Question Planner LLM (validated before display)."""

    id: str
    label: str
    sublabel: str | None = None
    value_hint: str | None = None
    effect: ChipEffect | None = None


class OnboardingExtractRouteOutput(BaseModel):
    """Node 2 (Extractor) flat structured output: intent routing + slot patch."""

    turn_intent: OnboardingTurnIntent = "provide_info"
    target_slot_hint: str | None = None
    user_question_topic: str | None = None
    slot_patch: SlotPatch = Field(default_factory=SlotPatch)


class OnboardingQuestionPlanOutput(BaseModel):
    """Node 4a (Question Planner) structured output: grounded ack + adaptive question/chips."""

    chosen_target_slot: str
    is_followup: bool = False
    eyebrow: str = ""
    assistant_ack: str = ""
    question_text: str = ""
    selection_mode: Literal["single", "multi"] = "single"
    input_placeholder: str = ""
    adaptive_options: list[PlannedChipSpec] = Field(default_factory=list)


class OnboardingSummaryBriefOutput(BaseModel):
    """Node 4b (Summary Brief) structured output: 2-3 grounded personalized sentences."""

    coach_summary_brief: str = ""


class LLMTurnControllerOutput(BaseModel):
    """Legacy schema kept for backward import compatibility."""

    assistant_ack: str = ""
    slot_patch: SlotPatch = Field(default_factory=SlotPatch)
    next_question: OnboardingQuestionCard | None = None


# ---------------------------------------------------------------------------
# History, Rules, Plan & Response Models
# ---------------------------------------------------------------------------


class TurnHistoryEntry(BaseModel):
    turn_number: int
    question_id: str
    target_slot: str
    user_summary: str
    slots_before: dict[str, Any]
    question_before: dict[str, Any] | None = None
    staged_tx_count_before: int = 0
    day1_rules_count_before: int = 0
    turn_count_before: int = 0
    clarification_turns_before: int = 0
    followup_used_before: int = 0
    dialogue_len_before: int = 0
    option_effects_before: dict[str, Any] = Field(default_factory=dict)
    last_user_summary_before: str | None = None
    last_turn_intent_before: str | None = None
    coach_summary_brief_before: str | None = None


class Day1RuleSpec(BaseModel):
    cluster_id: str
    label: str
    merchant_pattern: str
    target_category_slug: str
    target_tx_type: TxType


class DeterministicPlanSummary(BaseModel):
    """Exact Python Decimal financial plan (0% LLM arithmetic)."""

    base_currency: Literal["JPY"] = "JPY"
    timezone: str = "Asia/Tokyo"
    payday_day: int = 25
    monthly_income_base: Decimal
    monthly_fixed_total_base: Decimal
    disposable_income_base: Decimal
    presets: list[SavingsPresetOption]
    selected_preset_key: PresetKey
    monthly_savings_goal_base: Decimal
    safe_variable_budget_base: Decimal
    daily_safe_to_spend_base: Decimal
    weekly_safe_to_spend_base: Decimal
    accounts: list[PaymentRailSlot] = Field(default_factory=list)
    fixed_obligations: list[FixedObligationSlot] = Field(default_factory=list)
    staged_tx_count: int = 0
    observed_span_days: int = 0
    day1_rules_preview: list[str] = Field(default_factory=list)


class OnboardingSessionState(BaseModel):
    """Server-side RLS state stored in `ingest_jobs.payload_json` (TTL 24h)."""

    session_id: uuid.UUID
    lang: OnboardingLang = "vi"
    turn_count: int = 0
    max_turns: int = MAX_ONBOARDING_TURNS
    phase: Literal["interviewing", "ready_to_confirm", "committed"] = "interviewing"
    slots: OnboardingSlots = Field(default_factory=OnboardingSlots)
    current_question: OnboardingQuestionCard | None = None
    current_option_effects: dict[str, ChipEffect] = Field(default_factory=dict)
    dialogue_turns: list[DialogueTurn] = Field(default_factory=list)
    clarification_turns: int = 0
    max_clarification_turns: int = MAX_CLARIFICATION_TURNS
    followup_used: int = 0
    coach_summary_brief: str | None = None
    last_user_summary: str | None = None
    last_turn_intent: str | None = None
    history: list[TurnHistoryEntry] = Field(default_factory=list)
    staged_transactions: list[dict[str, Any]] = Field(default_factory=list)
    day1_rules: list[Day1RuleSpec] = Field(default_factory=list)
    pii_redactions_total: int = 0


class OnboardingAgentTurnResponse(BaseModel):
    """Payload returned by `/agent/start`, `/agent/turn`, and `/agent/back`."""

    session_id: uuid.UUID
    lang: OnboardingLang
    turn_count: int
    max_turns: int
    estimated_total_turns: int
    can_go_back: bool
    phase: Literal["interviewing", "ready_to_confirm", "committed"]
    question: OnboardingQuestionCard | None = None
    understood_pills: list[UnderstoodPill] = Field(default_factory=list)
    slots: OnboardingSlots
    plan: DeterministicPlanSummary | None = None
    voice_transcript: str | None = None
    warnings: list[str] = Field(default_factory=list)
    pii_redactions: int = 0
    clarification_turns: int = 0
    last_user_summary: str | None = None
    last_turn_intent: str | None = None
    coach_summary_brief: str | None = None
    execution_path: list[str] = Field(default_factory=list)


class CommitOverrides(BaseModel):
    """Optional inline edits submitted from `OnboardingSummaryView`."""

    monthly_income_jpy: Decimal | None = Field(default=None, ge=Decimal("0"))
    payday_day: int | None = Field(default=None, ge=1, le=28)
    monthly_savings_jpy: Decimal | None = Field(default=None, ge=Decimal("0"))
    savings_preset_key: PresetKey | None = None
    fixed_obligations: list[FixedObligationSlot] | None = None
    accounts: list[PaymentRailSlot] | None = None
    import_transactions: bool = True
    claim_email: str | None = Field(default=None, max_length=320)


# ---------------------------------------------------------------------------
# Pure-Python Deterministic Financial Math & Slot Helpers (0% LLM Arithmetic)
# ---------------------------------------------------------------------------


def _fold_ascii_lower(text: str) -> str:
    """Accent-insensitive lowercase folding for Vietnamese/Japanese fuzzy matching."""
    norm = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return stripped.replace("đ", "d").replace("Đ", "d").lower().strip()


def _normalize_usage_mode_for_rail(
    institution: str,
    currency: str,
    requested: AccountUsageMode | None,
    has_vn_trip_account: bool | None,
) -> AccountUsageMode:
    low = unicodedata.normalize("NFKC", institution).lower()
    if requested == "savings_investment" or any(
        tok in low
        for tok in ("nisa", "securities", "証券", "sbi sec", "rakuten sec", "chứng khoán")
    ):
        return "savings_investment"
    if requested == "occasional_trip":
        return "occasional_trip"
    if currency.upper() == "VND" and has_vn_trip_account is not False:
        return "occasional_trip"
    return requested or "daily"


def _compute_fixed_total_jpy(obligations: list[FixedObligationSlot]) -> Decimal:
    total = Decimal("0.0000")
    for ob in obligations:
        if ob.amount <= Decimal("0"):
            continue
        if ob.currency.upper() == "JPY":
            total += quantize_money(ob.amount)
        else:
            rate = fallback_cross_rate(ob.currency.upper(), "JPY") or Decimal("0.00595238")
            total += quantize_money(ob.amount * rate)
    return quantize_money(total)


def compute_deterministic_plan(
    slots: OnboardingSlots,
    *,
    lang: OnboardingLang = "vi",
    day1_rules: list[Day1RuleSpec] | None = None,
) -> DeterministicPlanSummary:
    """Compute exact Decimal Safe-to-Spend & savings presets (0% LLM arithmetic)."""
    income = quantize_money(
        slots.income.monthly_income_jpy
        if slots.income.monthly_income_jpy is not None and slots.income.monthly_income_jpy > 0
        else Decimal("0")
    )
    payday = _clamp_day(slots.income.payday_day or 25)
    fixed_total = _compute_fixed_total_jpy(slots.fixed_obligations)
    disposable = quantize_money(max(Decimal("0.0000"), income - fixed_total))

    presets, default_preset_key = build_savings_presets(
        monthly_income_base=income if income > 0 else None,
        fixed_bills_total_base=fixed_total,
        primary_currency="JPY",
        lang=lang,
    )
    preset_by_key = {p.key: p for p in presets}

    sel_key: PresetKey = slots.savings_goal.preset_key or default_preset_key
    if slots.income.income_declined and income == Decimal("0"):
        sel_key = "custom"
        savings_target = Decimal("0.0000")
    elif slots.savings_goal.monthly_savings_jpy is not None:
        savings_target = quantize_money(max(Decimal("0"), slots.savings_goal.monthly_savings_jpy))
        if (
            sel_key != "custom"
            and sel_key in preset_by_key
            and preset_by_key[sel_key].monthly_savings_target != savings_target
        ):
            sel_key = "custom"
    elif sel_key in preset_by_key:
        savings_target = preset_by_key[sel_key].monthly_savings_target
    else:
        sel_key = "balanced"
        savings_target = preset_by_key["balanced"].monthly_savings_target

    safe_variable = quantize_money(max(Decimal("0.0000"), disposable - savings_target))
    daily_safe = quantize_money(
        (safe_variable / Decimal("30")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    weekly_safe = quantize_money(
        (safe_variable * Decimal("7") / Decimal("30")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )

    normalized_accounts = [
        PaymentRailSlot(
            institution=r.institution,
            name=r.name or r.institution,
            account_type=r.account_type,
            currency=r.currency,
            usage_mode=_normalize_usage_mode_for_rail(
                r.institution, r.currency, r.usage_mode, slots.life_situation.has_vn_trip_account
            ),
            opening_balance=quantize_money(r.opening_balance),
        )
        for r in slots.payment_rails
    ]

    rules_preview = [
        (
            f"{r.label} → {r.target_category_slug}"
            if lang == "en"
            else f"Tự nhớ {r.label} → {r.target_category_slug}"
        )
        for r in (day1_rules or [])
    ]

    return DeterministicPlanSummary(
        base_currency="JPY",
        timezone="Asia/Tokyo",
        payday_day=payday,
        monthly_income_base=income,
        monthly_fixed_total_base=fixed_total,
        disposable_income_base=disposable,
        presets=presets,
        selected_preset_key=sel_key,
        monthly_savings_goal_base=savings_target,
        safe_variable_budget_base=safe_variable,
        daily_safe_to_spend_base=daily_safe,
        weekly_safe_to_spend_base=weekly_safe,
        accounts=normalized_accounts,
        fixed_obligations=list(slots.fixed_obligations),
        staged_tx_count=slots.statement_summary.staged_tx_count,
        observed_span_days=slots.statement_summary.observed_span_days,
        day1_rules_preview=rules_preview,
    )


def get_missing_slots(slots: OnboardingSlots) -> list[str]:
    """Deterministic ordered list of remaining core slots to fill."""
    missing: list[str] = []
    if any(c.resolved_choice is None for c in slots.statement_summary.ambiguous_clusters):
        missing.append("ambiguous_cluster")
    has_income_resolved = slots.income.income_declined or (
        slots.income.monthly_income_jpy is not None
        and slots.income.monthly_income_jpy > Decimal("0")
    )
    if slots.life_situation.work_mode is None and not has_income_resolved:
        missing.append("life_situation")
    if not has_income_resolved:
        missing.append("income")
    if not slots.fixed_obligations_confirmed:
        missing.append("fixed_obligations")
    if not slots.payment_rails_confirmed:
        missing.append("payment_rails")
    if (
        not slots.income.income_declined
        and slots.savings_goal.preset_key is None
        and slots.savings_goal.monthly_savings_jpy is None
    ):
        missing.append("savings_goal")
    return missing


def compute_eligible_next_slots(
    slots: OnboardingSlots,
    *,
    remaining_turns: int,
    just_uploaded_statement: bool = False,
) -> list[str]:
    """Constrained Dynamic Ordering: compute slots the Planner is allowed to choose next."""
    missing = get_missing_slots(slots)
    if not missing:
        return []
    # Right after uploading a statement with ambiguous clusters, resolve top cluster immediately
    if just_uploaded_statement and "ambiguous_cluster" in missing:
        return ["ambiguous_cluster"]

    has_income = slots.income.monthly_income_jpy is not None and (
        slots.income.monthly_income_jpy > Decimal("0")
    )
    eligible: list[str] = []
    for slot_name in missing:
        # Gate `savings_goal` behind having income (or final remaining turn)
        if slot_name == "savings_goal" and not has_income and remaining_turns > 1:
            continue
        eligible.append(slot_name)

    return eligible or [missing[0]]


def build_understood_pills(
    slots: OnboardingSlots, *, lang: OnboardingLang = "vi"
) -> list[UnderstoodPill]:
    """Build compact live confirmation chips of everything AnFlow has understood so far."""
    pills: list[UnderstoodPill] = []

    if slots.life_situation.work_mode:
        wm_labels = {
            "fulltime_jp": ("Đi làm tại Nhật", "Full-time in JP"),
            "student_parttime": ("Du học / Baito", "Student / Part-time"),
            "freelance_other": ("Freelance / Tự do", "Freelance / Other"),
        }
        lbl_vi, lbl_en = wm_labels[slots.life_situation.work_mode]
        pills.append(
            UnderstoodPill(
                slot="life_situation",
                label="Nhóm" if lang == "vi" else "Profile",
                value=lbl_vi if lang == "vi" else lbl_en,
            )
        )

    if slots.income.income_declined:
        pills.append(
            UnderstoodPill(
                slot="income",
                label="Chế độ" if lang == "vi" else "Mode",
                value="Theo dõi số dư" if lang == "vi" else "Balance tracking",
            )
        )
    elif slots.income.monthly_income_jpy is not None and slots.income.monthly_income_jpy > 0:
        inc_str = _format_money_clean(slots.income.monthly_income_jpy, "JPY")
        if (
            slots.income.income_stability == "variable"
            and slots.income.income_min_jpy
            and slots.income.income_max_jpy
            and slots.income.income_max_jpy > slots.income.income_min_jpy
        ):
            max_str = _format_money_clean(slots.income.income_max_jpy, "JPY")
            val_core = (
                f"{inc_str} (nền từ {inc_str}–{max_str})"
                if lang == "vi"
                else f"{inc_str} floor ({inc_str}–{max_str})"
            )
        else:
            day_part = (
                f" · Ngày {slots.income.payday_day}"
                if lang == "vi" and slots.income.payday_day
                else f" · Day {slots.income.payday_day}"
                if slots.income.payday_day
                else ""
            )
            val_core = f"{inc_str}{day_part}"
        pills.append(
            UnderstoodPill(
                slot="income",
                label="Thu nhập" if lang == "vi" else "Income",
                value=val_core,
            )
        )

    if slots.fixed_obligations:
        fixed_total = _compute_fixed_total_jpy(slots.fixed_obligations)
        if len(slots.fixed_obligations) == 1:
            ob = slots.fixed_obligations[0]
            val = f"{ob.name} {_format_money_clean(ob.amount, ob.currency)}"
        else:
            fixed_fmt = _format_money_clean(fixed_total, "JPY")
            val = (
                f"{len(slots.fixed_obligations)} khoản · {fixed_fmt}"
                if lang == "vi"
                else f"{len(slots.fixed_obligations)} bills · {fixed_fmt}"
            )
        pills.append(
            UnderstoodPill(
                slot="fixed_obligations",
                label="Cố định" if lang == "vi" else "Fixed",
                value=val,
            )
        )
    elif slots.fixed_obligations_confirmed:
        pills.append(
            UnderstoodPill(
                slot="fixed_obligations",
                label="Cố định" if lang == "vi" else "Fixed",
                value="Chưa có" if lang == "vi" else "None yet",
            )
        )

    if slots.payment_rails:
        names = [r.institution for r in slots.payment_rails[:3]]
        suffix = f" +{len(slots.payment_rails) - 3}" if len(slots.payment_rails) > 3 else ""
        pills.append(
            UnderstoodPill(
                slot="payment_rails",
                label="Kênh chi" if lang == "vi" else "Accounts",
                value=" · ".join(names) + suffix,
            )
        )

    if not slots.income.income_declined:
        if slots.savings_goal.monthly_savings_jpy is not None:
            pills.append(
                UnderstoodPill(
                    slot="savings_goal",
                    label="Tiết kiệm" if lang == "vi" else "Savings",
                    value=f"{_format_money_clean(slots.savings_goal.monthly_savings_jpy, 'JPY')}/th"
                    if lang == "vi"
                    else f"{_format_money_clean(slots.savings_goal.monthly_savings_jpy, 'JPY')}/mo",
                )
            )
        elif slots.savings_goal.preset_key:
            p_map = {
                "relaxed": ("Thoải mái 10%", "Relaxed 10%"),
                "balanced": ("Cân bằng 20%", "Balanced 20%"),
                "ambitious": ("Mạnh 30%", "Ambitious 30%"),
                "custom": ("Tuỳ chỉnh", "Custom"),
            }
            lv, le = p_map[slots.savings_goal.preset_key]
            pills.append(
                UnderstoodPill(
                    slot="savings_goal",
                    label="Tiết kiệm" if lang == "vi" else "Savings",
                    value=lv if lang == "vi" else le,
                )
            )

    if slots.statement_summary.staged_tx_count > 0:
        pills.append(
            UnderstoodPill(
                slot="statement",
                label="Sao kê" if lang == "vi" else "Statement",
                value=f"{slots.statement_summary.staged_tx_count} GD"
                if lang == "vi"
                else f"{slots.statement_summary.staged_tx_count} txns",
            )
        )

    return pills


def build_question_for_slot(
    target_slot: str,
    slots: OnboardingSlots,
    *,
    lang: OnboardingLang = "vi",
    assistant_ack: str = "",
) -> OnboardingQuestionCard:
    """Deterministic bilingual question generator for any slot (also enforces 0% LLM math)."""
    can_upload = slots.statement_summary.files_count < 3

    if target_slot == "ambiguous_cluster":
        cluster = next(
            (c for c in slots.statement_summary.ambiguous_clusters if c.resolved_choice is None),
            None,
        )
        if cluster is not None:
            amt_fmt = _format_money_clean(cluster.amount, cluster.currency)
            if cluster.kind == "remittance_purpose":
                return OnboardingQuestionCard(
                    question_id=f"cluster:{cluster.cluster_id}",
                    target_slot="ambiguous_cluster",
                    eyebrow="LÀM RÕ SAO KÊ" if lang == "vi" else "CLARIFY STATEMENT",
                    assistant_ack=assistant_ack
                    or (
                        f"AnFlow thấy {cluster.tx_count} giao dịch qua {cluster.label} ({amt_fmt})."
                        if lang == "vi"
                        else f"Spotted {cluster.tx_count} transfer(s) via {cluster.label} "
                        f"({amt_fmt})."
                    ),
                    question_text=(
                        f"Khoản chuyển {cluster.label} ({amt_fmt}) này thường là gì?"
                        if lang == "vi"
                        else f"What is this {cluster.label} transfer ({amt_fmt}) usually for?"
                    ),
                    selection_mode="single",
                    options=[
                        QuestionOption(
                            id=f"cluster:{cluster.cluster_id}:family_fixed",
                            label="Gửi gia đình hàng tháng"
                            if lang == "vi"
                            else "Monthly family support",
                            sublabel=(
                                "Thêm vào khoản cố định & tự nhớ lần sau"
                                if lang == "vi"
                                else "Add to fixed bills & auto-remember"
                            ),
                            value_hint="family_fixed",
                        ),
                        QuestionOption(
                            id=f"cluster:{cluster.cluster_id}:self_transfer",
                            label="Chuyển sang tài khoản của mình"
                            if lang == "vi"
                            else "Transfer to my own account",
                            sublabel=(
                                "Tính là chuyển khoản nội bộ (không tính chi tiêu)"
                                if lang == "vi"
                                else "Count as internal transfer (not spending)"
                            ),
                            value_hint="self_transfer",
                        ),
                        QuestionOption(
                            id=f"cluster:{cluster.cluster_id}:one_off_expense",
                            label="Khoản chi lẻ 1 lần" if lang == "vi" else "One-off expense",
                            sublabel=(
                                "Không đưa vào khoản cố định hàng tháng"
                                if lang == "vi"
                                else "Do not add to monthly fixed bills"
                            ),
                            value_hint="one_off_expense",
                        ),
                    ],
                    input_placeholder=(
                        "Hoặc gõ ngắn gọn mục đích khoản này..."
                        if lang == "vi"
                        else "Or briefly describe this transfer..."
                    ),
                    allow_statement_upload=False,
                    allow_skip=True,
                )

            if cluster.kind == "investment_recurring":
                return OnboardingQuestionCard(
                    question_id=f"cluster:{cluster.cluster_id}",
                    target_slot="ambiguous_cluster",
                    eyebrow="LÀM RÕ TÍCH LŨY" if lang == "vi" else "CLARIFY SAVINGS",
                    assistant_ack=assistant_ack
                    or (
                        f"Phát hiện khoản {cluster.label} khoảng {amt_fmt}."
                        if lang == "vi"
                        else f"Spotted {cluster.label} around {amt_fmt}."
                    ),
                    question_text=(
                        f"Khoản {cluster.label} ({amt_fmt}) là tích lũy định kỳ hàng tháng?"
                        if lang == "vi"
                        else f"Is {cluster.label} ({amt_fmt}) your monthly investment/savings?"
                    ),
                    selection_mode="single",
                    options=[
                        QuestionOption(
                            id=f"cluster:{cluster.cluster_id}:recurring_savings",
                            label="Đúng, tích lũy định kỳ (NISA / tiết kiệm)"
                            if lang == "vi"
                            else "Yes, recurring savings / NISA",
                            sublabel=(
                                "Tự gắn nhãn Đầu tư & Tiết kiệm, không tính chi tiêu"
                                if lang == "vi"
                                else "Tag as Investment/Savings (excluded from spending)"
                            ),
                            value_hint="recurring_savings",
                        ),
                        QuestionOption(
                            id=f"cluster:{cluster.cluster_id}:one_off_transfer",
                            label="Chỉ chuyển lẻ 1 lần"
                            if lang == "vi"
                            else "Just a one-off transfer",
                            sublabel=(
                                "Tính chuyển khoản nội bộ, không tính vào mục tiêu hàng tháng"
                                if lang == "vi"
                                else "Keep as internal transfer (excluded from monthly goal)"
                            ),
                            value_hint="one_off_transfer",
                        ),
                    ],
                    input_placeholder=(
                        "Hoặc nhập ghi chú ngắn..." if lang == "vi" else "Or type a short note..."
                    ),
                    allow_statement_upload=False,
                    allow_skip=True,
                )

            return OnboardingQuestionCard(
                question_id=f"cluster:{cluster.cluster_id}",
                target_slot="ambiguous_cluster",
                eyebrow="TÀI KHOẢN VIỆT NAM" if lang == "vi" else "VIETNAM ACCOUNT",
                assistant_ack=assistant_ack
                or (
                    f"Thấy tài khoản VND {cluster.label} trong sao kê."
                    if lang == "vi"
                    else f"Found VND account {cluster.label} in your statement."
                ),
                question_text=(
                    f"Tài khoản {cluster.label} (VND) bạn dùng hàng ngày hay khi về VN?"
                    if lang == "vi"
                    else f"Do you use {cluster.label} (VND) daily or mainly when visiting Vietnam?"
                ),
                selection_mode="single",
                options=[
                    QuestionOption(
                        id=f"cluster:{cluster.cluster_id}:occasional_trip",
                        label="Chỉ dùng khi về Việt Nam chơi"
                        if lang == "vi"
                        else "Only when visiting Vietnam",
                        sublabel=(
                            "Tách gọn khỏi danh sách ví chính hằng ngày tại Nhật"
                            if lang == "vi"
                            else "Keep collapsed out of daily Tokyo wallets"
                        ),
                        value_hint="occasional_trip",
                    ),
                    QuestionOption(
                        id=f"cluster:{cluster.cluster_id}:daily",
                        label="Dùng thường xuyên hàng tháng"
                        if lang == "vi"
                        else "Used regularly every month",
                        sublabel=(
                            "Hiển thị cùng các ví hàng ngày"
                            if lang == "vi"
                            else "Show alongside daily accounts"
                        ),
                        value_hint="daily",
                    ),
                ],
                input_placeholder=(
                    "Hoặc mô tả cách bạn dùng tài khoản này..."
                    if lang == "vi"
                    else "Or describe how you use this account..."
                ),
                allow_statement_upload=False,
                allow_skip=True,
            )

    if target_slot == "life_situation":
        return OnboardingQuestionCard(
            question_id="q_life_situation",
            target_slot="life_situation",
            eyebrow="BẮT ĐẦU NHANH" if lang == "vi" else "QUICK START",
            assistant_ack=assistant_ack
            or (
                "Chào bạn! Trả lời vài câu ngắn — hoặc kể luôn 1 câu đầy đủ / thả sao kê CSV — "
                "để AnFlow tính hạn mức mỗi ngày."
                if lang == "vi"
                else "Hi! Tap a few quick chips — or tell me everything in one message / "
                "drop a CSV — to set up your daily Safe-to-Spend."
            ),
            question_text=(
                "Hiện tại cuộc sống của bạn ở Nhật thuộc nhóm nào?"
                if lang == "vi"
                else "Which best describes your current setup in Japan?"
            ),
            selection_mode="single",
            options=[
                QuestionOption(
                    id="work:fulltime_jp",
                    label="Đi làm nhân viên tại Nhật"
                    if lang == "vi"
                    else "Full-time employee in Japan",
                    sublabel="Seishain / IT / Kỹ sư · Lương cố định JPY"
                    if lang == "vi"
                    else "Salaried in JPY (Tokyo / Osaka / etc.)",
                    value_hint="fulltime_jp",
                ),
                QuestionOption(
                    id="work:fulltime_remit",
                    label="Đi làm ở Nhật & hay gửi tiền về VN"
                    if lang == "vi"
                    else "Working in Japan & sending money to VN",
                    sublabel="Chi JPY hàng ngày + gửi gia đình VND"
                    if lang == "vi"
                    else "Daily JPY + recurring VND family support",
                    value_hint="fulltime_jp_remit",
                ),
                QuestionOption(
                    id="work:student_parttime",
                    label="Du học sinh / Làm thêm (Baito)"
                    if lang == "vi"
                    else "Student / Part-time (Baito)",
                    sublabel="Thu nhập theo giờ, cần giữ nhịp chi tiêu đều"
                    if lang == "vi"
                    else "Flexible hourly income, steady daily cap",
                    value_hint="student_parttime",
                ),
                QuestionOption(
                    id="work:freelance_other",
                    label="Freelance / Kinh doanh / Khác"
                    if lang == "vi"
                    else "Freelance / Business / Other",
                    sublabel="Thu nhập linh hoạt theo dự án"
                    if lang == "vi"
                    else "Variable project income",
                    value_hint="freelance_other",
                ),
            ],
            input_placeholder=(
                "VD: Làm IT ở Tokyo, lương 26 man ngày 20, nhà 7.5 man, dùng MUFG + PayPay"
                if lang == "vi"
                else "e.g. IT engineer in Tokyo, 26 man on day 20, 7.5 man rent, MUFG + PayPay"
            ),
            allow_statement_upload=can_upload,
            allow_skip=True,
        )

    if target_slot == "income":
        is_student = slots.life_situation.work_mode == "student_parttime"
        opts = (
            [
                QuestionOption(
                    id="inc:100000:15",
                    label="Khoảng 10 man · Ngày 15"
                    if lang == "vi"
                    else "~10 man (¥100,000) · Day 15",
                    sublabel="¥100,000/tháng" if lang == "vi" else "¥100,000/mo",
                    value_hint="100000:15",
                ),
                QuestionOption(
                    id="inc:150000:25",
                    label="Khoảng 15 man · Ngày 25"
                    if lang == "vi"
                    else "~15 man (¥150,000) · Day 25",
                    sublabel="¥150,000/tháng" if lang == "vi" else "¥150,000/mo",
                    value_hint="150000:25",
                ),
                QuestionOption(
                    id="inc:200000:25",
                    label="Khoảng 20 man · Ngày 25"
                    if lang == "vi"
                    else "~20 man (¥200,000) · Day 25",
                    sublabel="¥200,000/tháng" if lang == "vi" else "¥200,000/mo",
                    value_hint="200000:25",
                ),
                QuestionOption(
                    id="inc:260000:25",
                    label="Khoảng 26 man · Ngày 25"
                    if lang == "vi"
                    else "~26 man (¥260,000) · Day 25",
                    sublabel="¥260,000/tháng" if lang == "vi" else "¥260,000/mo",
                    value_hint="260000:25",
                ),
            ]
            if is_student
            else [
                QuestionOption(
                    id="inc:200000:25",
                    label="Khoảng 20 man · Lương ngày 25"
                    if lang == "vi"
                    else "~20 man (¥200,000) · Day 25",
                    sublabel="¥200,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥200,000 take-home/mo",
                    value_hint="200000:25",
                ),
                QuestionOption(
                    id="inc:260000:25",
                    label="Khoảng 26 man · Lương ngày 25"
                    if lang == "vi"
                    else "~26 man (¥260,000) · Day 25",
                    sublabel="¥260,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥260,000 take-home/mo",
                    value_hint="260000:25",
                ),
                QuestionOption(
                    id="inc:320000:25",
                    label="Khoảng 32 man · Lương ngày 25"
                    if lang == "vi"
                    else "~32 man (¥320,000) · Day 25",
                    sublabel="¥320,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥320,000 take-home/mo",
                    value_hint="320000:25",
                ),
                QuestionOption(
                    id="inc:450000:25",
                    label="Trên 40 man · Lương ngày 25"
                    if lang == "vi"
                    else "40+ man (¥450,000) · Day 25",
                    sublabel="¥450,000 thực nhận/tháng"
                    if lang == "vi"
                    else "¥450,000 take-home/mo",
                    value_hint="450000:25",
                ),
            ]
        )
        return OnboardingQuestionCard(
            question_id="q_income",
            target_slot="income",
            eyebrow="THU NHẬP & CHU KỲ" if lang == "vi" else "INCOME & PAYDAY",
            assistant_ack=assistant_ack
            or (
                "Rất rõ ràng! Giờ mình xác định mức thu nhập nền để tính chu kỳ chi tiêu chuẩn."
                if lang == "vi"
                else "Got it! Let's set your monthly take-home baseline and payday cycle."
            ),
            question_text=(
                "Thu nhập thực nhận (tedori) mỗi tháng & ngày nhận lương của bạn khoảng bao nhiêu?"
                if lang == "vi"
                else "Roughly what is your monthly take-home income (JPY) and payday?"
            ),
            selection_mode="single",
            options=opts,
            input_placeholder=(
                "Ví dụ: Lương 28 man nhận ngày 20, hoặc đính kèm sao kê ngân hàng CSV/PDF"
                if lang == "vi"
                else "e.g. 28 man on the 20th, or attach a bank CSV/PDF statement"
            ),
            allow_statement_upload=can_upload,
            allow_skip=True,
        )

    if target_slot == "fixed_obligations":
        already_has_rent = any(ob.category_slug == "housing_rent" for ob in slots.fixed_obligations)
        if already_has_rent:
            rent_names = ", ".join(
                f"{ob.name} {_format_money_clean(ob.amount, ob.currency)}"
                for ob in slots.fixed_obligations[:2]
            )
            q_text = (
                f"Ngoài {rent_names}, bạn có thêm khoản cố định nào khác mỗi tháng không?"
                if lang == "vi"
                else f"Besides {rent_names}, do you have any other monthly fixed bills?"
            )
            opts = [
                QuestionOption(
                    id="fix:confirm_only",
                    label="Chỉ vậy thôi, đủ rồi" if lang == "vi" else "That's all for fixed bills",
                    sublabel="Chuyển sang bước tiếp theo ngay"
                    if lang == "vi"
                    else "Continue to next step",
                    value_hint="confirm_only",
                ),
                QuestionOption(
                    id="fix:utilities_15k",
                    label="+ Điện nước & Internet (~1.5 man)"
                    if lang == "vi"
                    else "+ Utilities & Wi-Fi (~¥15,000)",
                    sublabel="¥15,000/tháng" if lang == "vi" else "¥15,000/mo",
                    value_hint="utilities:15000",
                ),
                QuestionOption(
                    id="fix:phone_3k",
                    label="+ Điện thoại / SIM (~3,000¥)"
                    if lang == "vi"
                    else "+ Mobile SIM (~¥3,000)",
                    sublabel="¥3,000/tháng" if lang == "vi" else "¥3,000/mo",
                    value_hint="phone:3000",
                ),
                QuestionOption(
                    id="fix:remit_3man",
                    label="+ Gửi gia đình VN (~3 man)"
                    if lang == "vi"
                    else "+ Family support VN (~¥30,000)",
                    sublabel="¥30,000/tháng" if lang == "vi" else "¥30,000/mo",
                    value_hint="remit:30000",
                ),
            ]
        else:
            q_text = (
                "Hàng tháng bạn có những khoản cố định nào (tiền nhà, điện nước, SIM, gửi về VN)?"
                if lang == "vi"
                else "Which monthly fixed bills do you pay (rent, utilities, SIM, family support)?"
            )
            opts = [
                QuestionOption(
                    id="fix:rent_7man",
                    label="Tiền nhà (~7 man)" if lang == "vi" else "Apartment Rent (~¥70,000)",
                    sublabel="¥70,000/tháng" if lang == "vi" else "¥70,000/mo",
                    value_hint="rent:70000",
                ),
                QuestionOption(
                    id="fix:utilities_15k",
                    label="Điện nước & mạng (~1.5 man)"
                    if lang == "vi"
                    else "Utilities & Wi-Fi (~¥15,000)",
                    sublabel="¥15,000/tháng" if lang == "vi" else "¥15,000/mo",
                    value_hint="utilities:15000",
                ),
                QuestionOption(
                    id="fix:phone_3k",
                    label="Điện thoại / SIM (~3,000¥)" if lang == "vi" else "Mobile SIM (~¥3,000)",
                    sublabel="¥3,000/tháng" if lang == "vi" else "¥3,000/mo",
                    value_hint="phone:3000",
                ),
                QuestionOption(
                    id="fix:remit_3man",
                    label="Gửi gia đình VN (~3 man)"
                    if lang == "vi"
                    else "Family support VN (~¥30,000)",
                    sublabel="¥30,000/tháng" if lang == "vi" else "¥30,000/mo",
                    value_hint="remit:30000",
                ),
                QuestionOption(
                    id="fix:none",
                    label="Không có / Thêm sau" if lang == "vi" else "None / Add later",
                    sublabel="Tiếp tục luôn" if lang == "vi" else "Skip for now",
                    value_hint="none",
                ),
            ]
        return OnboardingQuestionCard(
            question_id="q_fixed_obligations",
            target_slot="fixed_obligations",
            eyebrow="KHOẢN CỐ ĐỊNH" if lang == "vi" else "FIXED BILLS",
            assistant_ack=assistant_ack
            or ("AnFlow đã ghi nhận thu nhập của bạn." if lang == "vi" else "Income noted!"),
            question_text=q_text,
            selection_mode="multi",
            options=opts,
            input_placeholder=(
                "Ví dụ: Tiền nhà 7.5 man, điện nước 1.2 man, gửi mẹ 3 man"
                if lang == "vi"
                else "e.g. Rent 7.5 man, utilities 1.2 man, sending 3 man home"
            ),
            allow_statement_upload=can_upload,
            allow_skip=True,
        )

    if target_slot == "payment_rails":
        existing_insts = {r.institution.lower() for r in slots.payment_rails}
        inst_preview = ", ".join(r.institution for r in slots.payment_rails[:3])
        if existing_insts:
            ack_default = (
                f"Đã thấy {inst_preview} từ sao kê — chọn thêm kênh bạn hay dùng nhé."
                if lang == "vi"
                else f"Detected {inst_preview} — add any other accounts you use."
            )
        else:
            ack_default = (
                "Tuyệt! Chọn nhanh ngân hàng/ví bạn thường dùng để AnFlow gom giao dịch gọn gàng."
                if lang == "vi"
                else "Great! Pick the banks or wallets you typically use in Japan (or Vietnam)."
            )
        return OnboardingQuestionCard(
            question_id="q_payment_rails",
            target_slot="payment_rails",
            eyebrow="KÊNH THANH TOÁN" if lang == "vi" else "PAYMENT ACCOUNTS",
            assistant_ack=assistant_ack or ack_default,
            question_text=(
                "Bạn thường dùng ngân hàng, ví hoặc thẻ nào?"
                if lang == "vi"
                else "Which banks, wallets, or cards do you use?"
            ),
            selection_mode="multi",
            options=[
                QuestionOption(
                    id="rail:mufg",
                    label="MUFG / SMBC / Yucho" if lang == "vi" else "MUFG / SMBC / Yucho Bank",
                    sublabel="Ngân hàng nhận lương tại Nhật (JPY)"
                    if lang == "vi"
                    else "Main Japanese salary bank (JPY)",
                    value_hint="MUFG",
                ),
                QuestionOption(
                    id="rail:paypay",
                    label="PayPay",
                    sublabel="Ví chi tiêu hàng ngày tại Nhật"
                    if lang == "vi"
                    else "Daily e-wallet in Japan",
                    value_hint="PayPay",
                ),
                QuestionOption(
                    id="rail:rakuten_card",
                    label="Rakuten / PayPay Card",
                    sublabel="Thẻ tín dụng tại Nhật" if lang == "vi" else "Japanese credit card",
                    value_hint="Rakuten Card",
                ),
                QuestionOption(
                    id="rail:vn_trip",
                    label="Ngân hàng VN (VCB / TPBank)"
                    if lang == "vi"
                    else "Vietnam Bank (VCB / TPBank)",
                    sublabel="Chế độ khi về VN chơi (không làm rối ví Nhật)"
                    if lang == "vi"
                    else "Trip mode (kept quiet outside VN visits)",
                    value_hint="VCB:occasional_trip",
                ),
                QuestionOption(
                    id="rail:nisa",
                    label="Rakuten / SBI Securities (NISA)",
                    sublabel="Tích lũy & đầu tư dài hạn"
                    if lang == "vi"
                    else "Long-term savings & NISA",
                    value_hint="Rakuten Securities:savings_investment",
                ),
            ],
            input_placeholder=(
                "Ví dụ: SMBC, PayPay, thẻ Amazon, thêm VCB chỉ dùng khi về VN"
                if lang == "vi"
                else "e.g. SMBC, PayPay, Rakuten Card, plus VCB for Vietnam trips"
            ),
            allow_statement_upload=can_upload,
            allow_skip=True,
        )

    # Default / savings_goal — strictly Python Decimal presets (0% LLM Arithmetic!)
    income = slots.income.monthly_income_jpy
    fixed_total = _compute_fixed_total_jpy(slots.fixed_obligations)
    presets, _ = build_savings_presets(
        monthly_income_base=income,
        fixed_bills_total_base=fixed_total,
        primary_currency="JPY",
        lang=lang,
    )
    disposable = max(Decimal("0"), (income or Decimal("0")) - fixed_total)
    disp_str = _format_money_clean(disposable, "JPY")

    savings_options: list[QuestionOption] = []
    for p in presets:
        t_fmt = _format_money_clean(p.monthly_savings_target, "JPY")
        d_fmt = _format_money_clean(p.daily_safe_to_spend, "JPY")
        rec_tag = (" (Khuyên dùng)" if lang == "vi" else " (Recommended)") if p.recommended else ""
        savings_options.append(
            QuestionOption(
                id=f"save:{p.key}",
                label=f"{p.label}{rec_tag} · {t_fmt}/{'tháng' if lang == 'vi' else 'mo'}",
                sublabel=(
                    f"Tiêu an toàn ~{d_fmt}/ngày ({p.savings_pct}%)"
                    if lang == "vi"
                    else f"Safe to spend ~{d_fmt}/day ({p.savings_pct}%)"
                ),
                value_hint=str(p.monthly_savings_target),
            )
        )
    savings_options.append(
        QuestionOption(
            id="save:zero",
            label="Chưa đặt mục tiêu (¥0)" if lang == "vi" else "No target yet (¥0)",
            sublabel="Tập trung theo dõi chi tiêu trước"
            if lang == "vi"
            else "Focus on tracking spending first",
            value_hint="0",
        )
    )

    return OnboardingQuestionCard(
        question_id="q_savings_goal",
        target_slot="savings_goal",
        eyebrow="MỤC TIÊU TIẾT KIỆM" if lang == "vi" else "SAVINGS GOAL",
        assistant_ack=assistant_ack
        or (
            f"Sau các khoản cố định, bạn còn khoảng {disp_str}/tháng cho sinh hoạt & tiết kiệm."
            if lang == "vi" and disposable > 0
            else f"After fixed bills, you have ~{disp_str}/mo for daily life & savings."
            if disposable > 0
            else "Bước cuối cùng để hoàn tất hạn mức mỗi ngày của bạn."
            if lang == "vi"
            else "One last step to finalize your daily Safe-to-Spend."
        ),
        question_text=(
            "Mỗi tháng bạn muốn giữ lại bao nhiêu để tiết kiệm?"
            if lang == "vi"
            else "How much would you like to set aside for savings each month?"
        ),
        selection_mode="single",
        options=savings_options,
        input_placeholder=(
            "Hoặc nhập số cụ thể (ví dụ: tiết kiệm 5 man/tháng)"
            if lang == "vi"
            else "Or type an exact amount (e.g. save 5 man/month)"
        ),
        allow_statement_upload=False,
        allow_skip=True,
    )


def _build_rule_condition(merchant_pattern: str) -> dict[str, Any]:
    norm = unicodedata.normalize("NFKC", (merchant_pattern or "").strip())
    low = norm.lower()
    if any(tok in low for tok in ("dcom", "ディコミュニケーションズ", "デイコミユニケーシヨンス")):
        return {"merchant_regex": "dcom|ディコミュニケーションズ|デイコミユニケーシヨンス"}
    if "wise" in low or "transferwise" in low:
        return {"merchant_regex": r"\bwise\b|transferwise"}
    if "smiles" in low or "デジタルワレット" in norm:
        return {"merchant_regex": r"\bsmiles\b|デジタルワレット"}
    if "sbi remit" in low or "sbiレミット" in low:
        return {"merchant_regex": r"sbi\s*remit|sbiレミット"}
    if any(tok in low for tok in ("楽天証券", "ラクテンシヨウケン", "rakuten sec", "rakuten_sec")):
        return {"merchant_regex": r"楽天証券|ラクテンシヨウケン|rakuten\s*sec"}
    if any(tok in low for tok in ("sbi証券", "エスビーアイシヨウケン", "sbi sec", "sbi_sec")):
        return {"merchant_regex": r"sbi証券|エスビーアイシヨウケン|sbi\s*sec"}
    return {"merchant_contains": norm[:120]}


def _resolve_due_date_in_cycle(cycle_start: date, cycle_end: date, due_day: int) -> date:
    clamped = _clamp_day(due_day)
    for year, month in ((cycle_start.year, cycle_start.month), (cycle_end.year, cycle_end.month)):
        last_dom = calendar.monthrange(year, month)[1]
        candidate = date(year, month, min(clamped, last_dom))
        if cycle_start <= candidate <= cycle_end:
            return candidate
    return cycle_end


def _apply_chip_selections_deterministic(
    selected_options: list[str],
    slots: OnboardingSlots,
    *,
    lang: OnboardingLang,
) -> tuple[list[ClusterResolutionPatch], bool]:
    """Deterministically apply legacy structured option IDs (fast, exact, 0% LLM arithmetic)."""
    resolved_clusters: list[ClusterResolutionPatch] = []
    handled_any = False

    def _add_ob(
        ob_id: str, name_vi: str, name_en: str, amount: Decimal, cat: str, due_day: int = 25
    ) -> None:
        if any(
            o.id == ob_id or (o.category_slug == cat and o.amount == amount)
            for o in slots.fixed_obligations
        ):
            return
        slots.fixed_obligations.append(
            FixedObligationSlot(
                id=ob_id,
                name=name_vi if lang == "vi" else name_en,
                amount=quantize_money(amount),
                currency="JPY",
                due_day=due_day,
                category_slug=cat,
                source="user",
            )
        )

    def _add_rail(
        institution: str,
        name: str,
        atype: AccountTypeLiteral,
        ccy: Literal["JPY", "VND"] = "JPY",
        usage: AccountUsageMode = "daily",
    ) -> None:
        if any(r.institution.lower() == institution.lower() for r in slots.payment_rails):
            return
        slots.payment_rails.append(
            PaymentRailSlot(
                institution=institution,
                name=name,
                account_type=atype,
                currency=ccy,
                usage_mode=usage,
            )
        )

    for opt in selected_options:
        tok = (opt or "").strip()
        if not tok:
            continue

        if tok.startswith("work:"):
            handled_any = True
            val = tok.split(":", 1)[1]
            if val == "fulltime_jp":
                slots.life_situation.work_mode = "fulltime_jp"
            elif val == "fulltime_remit":
                slots.life_situation.work_mode = "fulltime_jp"
                slots.life_situation.sends_remittance_vn = True
            elif val == "student_parttime":
                slots.life_situation.work_mode = "student_parttime"
            elif val == "freelance_other":
                slots.life_situation.work_mode = "freelance_other"

        elif tok.startswith("inc:"):
            handled_any = True
            parts = tok.split(":")
            if len(parts) >= 3:
                try:
                    slots.income.monthly_income_jpy = quantize_money(Decimal(parts[1]))
                    slots.income.payday_day = _clamp_day(int(parts[2]))
                    slots.income.source = "user"
                    slots.income.income_declined = False
                    slots.income.income_stability = "fixed"
                    slots.income.income_min_jpy = None
                    slots.income.income_max_jpy = None
                except (InvalidOperation, ValueError):
                    pass

        elif tok.startswith("fix:"):
            handled_any = True
            val = tok.split(":", 1)[1]
            if val == "rent_7man":
                _add_ob("rent", "Tiền nhà", "Apartment Rent", Decimal("70000"), "housing_rent", 27)
            elif val == "utilities_15k":
                _add_ob(
                    "utilities",
                    "Điện nước & Internet",
                    "Utilities & Wi-Fi",
                    Decimal("15000"),
                    "utilities",
                    25,
                )
            elif val == "phone_3k":
                _add_ob("phone", "Điện thoại / SIM", "Mobile SIM", Decimal("3000"), "utilities", 25)
            elif val == "remit_3man":
                _add_ob(
                    "remit_vn",
                    "Gửi gia đình VN",
                    "Family Support VN",
                    Decimal("30000"),
                    "family_support",
                    26,
                )
                slots.life_situation.sends_remittance_vn = True
            slots.fixed_obligations_confirmed = True

        elif tok.startswith("rail:"):
            handled_any = True
            val = tok.split(":", 1)[1]
            if val == "mufg":
                _add_rail("MUFG", "MUFG Bank", "bank", "JPY", "daily")
            elif val == "paypay":
                _add_rail("PayPay", "PayPay", "e_wallet", "JPY", "daily")
            elif val == "rakuten_card":
                _add_rail("Rakuten Card", "Rakuten Card", "credit_card", "JPY", "daily")
            elif val == "vn_trip":
                slots.life_situation.has_vn_trip_account = True
                _add_rail(
                    "VCB",
                    "VCB (Khi về VN)" if lang == "vi" else "VCB (VN Trips)",
                    "bank",
                    "VND",
                    "occasional_trip",
                )
            elif val == "nisa":
                _add_rail(
                    "Rakuten Securities",
                    "NISA · Rakuten Securities",
                    "bank",
                    "JPY",
                    "savings_investment",
                )
            slots.payment_rails_confirmed = True

        elif tok.startswith("save:"):
            handled_any = True
            val = tok.split(":", 1)[1]
            if val == "zero":
                slots.savings_goal.preset_key = "custom"
                slots.savings_goal.monthly_savings_jpy = Decimal("0.0000")
            elif val in ("relaxed", "balanced", "ambitious"):
                preset_key: PresetKey = val  # type: ignore[assignment]
                presets, _ = build_savings_presets(
                    monthly_income_base=slots.income.monthly_income_jpy,
                    fixed_bills_total_base=_compute_fixed_total_jpy(slots.fixed_obligations),
                    primary_currency="JPY",
                    lang=lang,
                )
                matched = next((p for p in presets if p.key == preset_key), None)
                slots.savings_goal.preset_key = preset_key
                if matched is not None:
                    slots.savings_goal.monthly_savings_jpy = matched.monthly_savings_target

        elif tok.startswith("cluster:"):
            handled_any = True
            body = tok[len("cluster:") :]
            if ":" in body:
                cid, choice = body.rsplit(":", 1)
                if choice in (
                    "family_fixed",
                    "self_transfer",
                    "one_off_expense",
                    "recurring_savings",
                    "one_off_transfer",
                    "occasional_trip",
                    "daily",
                ):
                    resolved_clusters.append(
                        ClusterResolutionPatch(
                            cluster_id=cid,
                            choice=choice,
                        )
                    )

    return resolved_clusters, handled_any


def _apply_cluster_resolution(
    *,
    resolution: ClusterResolutionPatch,
    slots: OnboardingSlots,
    staged_rows: list[dict[str, Any]],
    day1_rules: list[Day1RuleSpec],
    lang: OnboardingLang,
) -> None:
    cluster = next(
        (
            c
            for c in slots.statement_summary.ambiguous_clusters
            if c.cluster_id == resolution.cluster_id
        ),
        None,
    )
    if cluster is None:
        return
    cluster.resolved_choice = resolution.choice
    cond = _build_rule_condition(cluster.merchant_pattern)

    def _add_rule(slug: str, tx_type: TxType) -> None:
        if any(r.cluster_id == cluster.cluster_id for r in day1_rules):
            return
        day1_rules.append(
            Day1RuleSpec(
                cluster_id=cluster.cluster_id,
                label=cluster.label,
                merchant_pattern=cluster.merchant_pattern,
                target_category_slug=slug,
                target_tx_type=tx_type,
            )
        )

    def _mutate_staged(tx_type: TxType, slug: str, tag: str) -> None:
        for row in staged_rows:
            item = ExtractedTransactionItem.model_validate(row)
            if _rule_matches(
                cond,
                merchant_raw=item.merchant,
                merchant_normalized=item.merchant_normalized,
                amount=item.amount,
                currency=item.currency,
                tx_type=item.tx_type,
                source_channel="csv_pdf",
            ):
                row["tx_type"] = tx_type
                row["category_hint"] = slug
                row["category_hint_source"] = "deterministic_rule"
                meta = dict(row.get("metadata") or {})
                meta["clarification_override"] = tag
                meta["clarification_locked"] = True
                row["metadata"] = meta

    if cluster.kind == "remittance_purpose":
        if resolution.choice == "family_fixed":
            slots.life_situation.sends_remittance_vn = True
            _add_rule("family_support", "expense")
            _mutate_staged("expense", "family_support", "family_fixed")
            ob_id = f"cluster_{cluster.cluster_id}"
            if not any(o.id == ob_id for o in slots.fixed_obligations):
                slots.fixed_obligations.append(
                    FixedObligationSlot(
                        id=ob_id,
                        name=f"{cluster.label} ({'Gửi gia đình' if lang == 'vi' else 'Family'})",
                        amount=quantize_money(cluster.amount),
                        currency="JPY" if cluster.currency.upper() == "JPY" else "VND",
                        due_day=26,
                        category_slug="family_support",
                        source="statement",
                    )
                )
        elif resolution.choice == "self_transfer":
            _add_rule("internal_transfer", "transfer")
            _mutate_staged("transfer", "internal_transfer", "self_transfer")
        elif resolution.choice == "one_off_expense":
            _mutate_staged("expense", "other_expense", "one_off_expense")

    elif cluster.kind == "investment_recurring":
        if resolution.choice == "recurring_savings":
            _add_rule("investment_savings", "transfer")
            _mutate_staged("transfer", "investment_savings", "recurring_savings")
            if not any(
                "securities" in r.institution.lower() or "証券" in r.institution.lower()
                for r in slots.payment_rails
            ):
                slots.payment_rails.append(
                    PaymentRailSlot(
                        institution=cluster.label,
                        name=cluster.label,
                        account_type="bank",
                        currency="JPY",
                        usage_mode="savings_investment",
                    )
                )
        elif resolution.choice == "one_off_transfer":
            _mutate_staged("transfer", "internal_transfer", "one_off_transfer")

    elif cluster.kind == "vn_account_usage":
        chosen_mode: AccountUsageMode = (
            "occasional_trip" if resolution.choice == "occasional_trip" else "daily"
        )
        if chosen_mode == "occasional_trip":
            slots.life_situation.has_vn_trip_account = True
        inst_l = (cluster.account_institution or cluster.label).strip().lower()
        for rail in slots.payment_rails:
            if rail.institution.lower() == inst_l or (rail.name or "").lower() == inst_l:
                rail.usage_mode = chosen_mode


def apply_slot_patch_deterministic(
    *,
    state: OnboardingSessionState,
    patch: SlotPatch,
    active_target_slot: str,
    lang: OnboardingLang,
    is_correction: bool = False,
) -> bool:
    """Apply a flat `SlotPatch` deterministically using Python `Decimal` (0% LLM arithmetic).

    Returns True if any slot field was mutated.
    """
    slots = state.slots
    mutated = False

    if patch.work_mode is not None:
        slots.life_situation.work_mode = patch.work_mode
        mutated = True
    if patch.sends_remittance_vn is not None:
        slots.life_situation.sends_remittance_vn = patch.sends_remittance_vn
        mutated = True
    if patch.has_vn_trip_account is not None:
        slots.life_situation.has_vn_trip_account = patch.has_vn_trip_account
        mutated = True
    if patch.household_mode is not None:
        slots.life_situation.household_mode = patch.household_mode
        mutated = True
    if patch.housing_type is not None:
        slots.life_situation.housing_type = patch.housing_type
        mutated = True
    if patch.notes:
        existing_notes = (slots.life_situation.notes or "").strip()
        new_note = patch.notes.strip()[:160]
        if new_note and new_note not in existing_notes:
            slots.life_situation.notes = (
                f"{existing_notes}; {new_note}"[:240] if existing_notes else new_note
            )
            mutated = True

    if patch.has_semiannual_bonus is not None:
        slots.income.has_semiannual_bonus = patch.has_semiannual_bonus
        mutated = True

    # Income handling — 100% Python Decimal Conservative Floor for variable/hourly income
    if patch.income_declined is True:
        slots.income.income_declined = True
        slots.income.monthly_income_jpy = Decimal("0.0000")
        slots.income.income_min_jpy = None
        slots.income.income_max_jpy = None
        slots.income.source = "user"
        mutated = True
    elif (
        patch.income_min_jpy is not None
        and patch.income_max_jpy is not None
        and patch.income_min_jpy > Decimal("0")
        and patch.income_max_jpy > Decimal("0")
    ):
        lo = quantize_money(min(patch.income_min_jpy, patch.income_max_jpy))
        hi = quantize_money(max(patch.income_min_jpy, patch.income_max_jpy))
        slots.income.income_min_jpy = lo
        slots.income.income_max_jpy = hi
        slots.income.income_stability = "variable"
        # Conservative Floor: anchor Safe-to-Spend at minimum observed/expected monthly income
        slots.income.monthly_income_jpy = lo
        slots.income.income_declined = False
        slots.income.source = "user"
        if slots.life_situation.work_mode is None:
            slots.life_situation.work_mode = "student_parttime"
        mutated = True
    elif (
        patch.hourly_rate_jpy is not None
        and patch.weekly_hours is not None
        and patch.hourly_rate_jpy > Decimal("0")
        and patch.weekly_hours > Decimal("0")
    ):
        # Conservative 4-week month in Python Decimal (0% LLM arithmetic!)
        monthly_floor = quantize_money(patch.hourly_rate_jpy * patch.weekly_hours * Decimal("4"))
        slots.income.monthly_income_jpy = monthly_floor
        slots.income.income_min_jpy = monthly_floor
        slots.income.income_max_jpy = None
        slots.income.income_stability = "variable"
        slots.income.income_declined = False
        slots.income.source = "user"
        if slots.life_situation.work_mode is None:
            slots.life_situation.work_mode = "student_parttime"
        mutated = True
    elif patch.monthly_income_jpy is not None and patch.monthly_income_jpy > Decimal("0"):
        slots.income.monthly_income_jpy = quantize_money(patch.monthly_income_jpy)
        slots.income.source = "user"
        slots.income.income_declined = False
        slots.income.income_stability = patch.income_stability or "fixed"
        if slots.income.income_stability == "fixed":
            slots.income.income_min_jpy = None
            slots.income.income_max_jpy = None
        if slots.life_situation.work_mode is None:
            slots.life_situation.work_mode = "fulltime_jp"
        mutated = True

    if patch.payday_day is not None:
        slots.income.payday_day = max(1, min(31, int(patch.payday_day)))
        mutated = True

    # Remove fixed obligations requested during natural-language corrections
    if patch.fixed_obligations_to_remove:
        rem_folded = [_fold_ascii_lower(tok) for tok in patch.fixed_obligations_to_remove if tok]
        kept_obs: list[FixedObligationSlot] = []
        removed_any_family = False
        for ob in slots.fixed_obligations:
            ob_haystack = " ".join(
                [
                    _fold_ascii_lower(ob.name),
                    _fold_ascii_lower(ob.category_slug),
                    _fold_ascii_lower(ob.id),
                ]
            )
            matched_remove = any(
                (
                    tok in ob_haystack
                    or (
                        ob.category_slug == "family_support"
                        and any(k in tok for k in ("me", "gia dinh", "remit", "family", "gui"))
                    )
                    or (
                        ob.category_slug == "housing_rent"
                        and any(k in tok for k in ("nha", "rent", "sharehouse", "ktx"))
                    )
                    or (
                        ob.category_slug == "utilities"
                        and any(k in tok for k in ("dien", "nuoc", "mang", "wifi", "sim", "phone"))
                    )
                )
                for tok in rem_folded
            )
            if matched_remove:
                mutated = True
                if ob.category_slug == "family_support":
                    removed_any_family = True
            else:
                kept_obs.append(ob)
        slots.fixed_obligations = kept_obs
        if (
            removed_any_family
            and patch.sends_remittance_vn is None
            and not any(o.category_slug == "family_support" for o in slots.fixed_obligations)
        ):
            slots.life_situation.sends_remittance_vn = False

    for ob_p in patch.fixed_obligations_to_add:
        if ob_p.amount <= Decimal("0"):
            continue
        slug_key = (
            re.sub(r"[^a-z0-9]+", "_", _fold_ascii_lower(ob_p.name)).strip("_")[:28]
            or ob_p.category_slug
        )
        ob_id = f"user_{slug_key}"
        existing = next(
            (
                o
                for o in slots.fixed_obligations
                if o.id == ob_id
                or (
                    o.category_slug == ob_p.category_slug
                    and (
                        _fold_ascii_lower(o.name) == _fold_ascii_lower(ob_p.name)
                        or (
                            is_correction
                            and ob_p.category_slug in ("housing_rent", "family_support")
                        )
                    )
                )
            ),
            None,
        )
        if existing is not None:
            existing.name = ob_p.name[:100]
            existing.amount = quantize_money(ob_p.amount)
            existing.currency = ob_p.currency
            existing.due_day = _clamp_day(ob_p.due_day)
        else:
            slots.fixed_obligations.append(
                FixedObligationSlot(
                    id=ob_id,
                    name=ob_p.name[:100],
                    amount=quantize_money(ob_p.amount),
                    currency=ob_p.currency,
                    due_day=_clamp_day(ob_p.due_day),
                    category_slug=ob_p.category_slug,
                    source="user",
                )
            )
        mutated = True

    if patch.fixed_obligations_confirmed is True or (
        active_target_slot == "fixed_obligations"
        and not is_correction
        and patch.fixed_obligations_confirmed is not False
        and (patch.fixed_obligations_to_add or patch.fixed_obligations_confirmed is True)
    ):
        slots.fixed_obligations_confirmed = True
        mutated = True

    # Remove payment rails requested during natural-language corrections
    if patch.payment_rails_to_remove:
        rem_rails = [_fold_ascii_lower(tok) for tok in patch.payment_rails_to_remove if tok]
        kept_rails: list[PaymentRailSlot] = []
        for rail in slots.payment_rails:
            r_hay = f"{_fold_ascii_lower(rail.institution)} {_fold_ascii_lower(rail.name or '')}"
            if any(tok in r_hay for tok in rem_rails):
                mutated = True
            else:
                kept_rails.append(rail)
        slots.payment_rails = kept_rails

    for rail_p in patch.payment_rails_to_add:
        inst = rail_p.institution.strip()
        if not inst:
            continue
        usage = _normalize_usage_mode_for_rail(
            inst, rail_p.currency, rail_p.usage_mode, slots.life_situation.has_vn_trip_account
        )
        existing_r = next(
            (r for r in slots.payment_rails if r.institution.lower() == inst.lower()),
            None,
        )
        if existing_r is not None:
            existing_r.usage_mode = usage
        else:
            slots.payment_rails.append(
                PaymentRailSlot(
                    institution=inst[:80],
                    name=(rail_p.name or inst)[:100],
                    account_type=rail_p.account_type,
                    currency=rail_p.currency,
                    usage_mode=usage,
                )
            )
        if inst in EMAIL_AUTOFORWARD_CAPABLE_BANKS and (
            inst not in slots.statement_summary.email_autoforward_banks
        ):
            slots.statement_summary.email_autoforward_banks.append(inst)
        mutated = True

    if patch.payment_rails_confirmed is True or (
        len(patch.payment_rails_to_add) >= 1
        and not is_correction
        and active_target_slot in ("payment_rails", "life_situation")
    ):
        slots.payment_rails_confirmed = True
        mutated = True

    if patch.monthly_savings_jpy is not None and patch.monthly_savings_jpy >= Decimal("0"):
        slots.savings_goal.monthly_savings_jpy = quantize_money(patch.monthly_savings_jpy)
        slots.savings_goal.preset_key = patch.savings_preset_key or "custom"
        mutated = True
    elif patch.savings_preset_key is not None:
        slots.savings_goal.preset_key = patch.savings_preset_key
        if patch.savings_preset_key != "custom":
            presets, _ = build_savings_presets(
                monthly_income_base=slots.income.monthly_income_jpy,
                fixed_bills_total_base=_compute_fixed_total_jpy(slots.fixed_obligations),
                primary_currency="JPY",
                lang=lang,
            )
            hit = next((p for p in presets if p.key == patch.savings_preset_key), None)
            if hit is not None:
                slots.savings_goal.monthly_savings_jpy = hit.monthly_savings_target
        mutated = True

    for cr in patch.resolved_clusters:
        _apply_cluster_resolution(
            resolution=cr,
            slots=slots,
            staged_rows=state.staged_transactions,
            day1_rules=state.day1_rules,
            lang=lang,
        )
        mutated = True

    return mutated
