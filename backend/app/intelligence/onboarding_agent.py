"""Adaptive 1-Question-Per-Screen Onboarding Agent Service (LangGraph Conversational Brain).

Architecture:
1. LangGraph `StateGraph` (`onboarding_graph.py` — Split 2-LLM-Node + Fast-Path):
   - `ingest_scrub_node`: RAM voice STT -> Tier 0 `PrivacyGate` -> RAM CSV/PDF parse ->
     Server-Side Structured Chip Registry lookup (Fast-Path skips Extractor 0ms on chips/CSV).
   - `extract_and_route_node`: lightweight flat-schema LLM classifying `turn_intent` and
     extracting `SlotPatch` (multi-slot, variable/hourly income, corrections/removals).
   - `deterministic_state_node`: 100% Python `Decimal` math (Conservative Floor for variable
     income, fixed total, disposable, 3 savings presets, Safe-to-Spend) + Constrained Dynamic
     Ordering + Turn Budget Algebra (`progress_turn_count <= 6`, `clarification_turns <= 2`).
   - `question_planner_node` / `summary_brief_node`: Flash LLM crafting contextual `ack`,
     adaptive question/chips (with server-side `ChipEffect`s) or a 2-3 sentence summary brief.
   - `guard_and_finalize_node`: Tiered `numeric_guard` + `ChipSanityValidator` + DialogueMemory.
2. PostgreSQL RLS Session Persistence (`ingest_jobs`, `job_type='onboarding_agent_session'`,
   24h TTL) with exact 1-step Back/Undo rollback and atomic ledger commit.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.db.models import (
    Account,
    Category,
    IngestJob,
    RecurringObligation,
    User,
    UserRule,
)
from app.ingestion.schemas import ExtractedTransactionItem
from app.ingestion.service import IngestionService
from app.intelligence.onboarding_graph import (
    OnboardingConversationalGraph,
    _apply_skip_for_target,
    _finalize_ready_state,
    _merge_statement_bundle_into_state,
)
from app.intelligence.onboarding_profiler import (
    STAGED_TTL_HOURS,
    OnboardingLang,
    UploadedInput,
    _clamp_day,
)
from app.intelligence.onboarding_schemas import (
    MAX_CLARIFICATION_TURNS,
    MAX_DIALOGUE_TURNS_STORED,
    MAX_FOLLOWUP_TURNS,
    MAX_ONBOARDING_TURNS,
    ONBOARDING_SESSION_JOB_TYPE,
    ChipEffect,
    ClusterResolutionPatch,
    CommitOverrides,
    Day1RuleSpec,
    DeterministicPlanSummary,
    DialogueTurn,
    FixedObligationPatch,
    FixedObligationSlot,
    IncomeSlot,
    LifeSituationSlot,
    LLMTurnControllerOutput,
    OnboardingAgentTurnResponse,
    OnboardingExtractRouteOutput,
    OnboardingQuestionCard,
    OnboardingQuestionPlanOutput,
    OnboardingSessionState,
    OnboardingSlots,
    OnboardingSummaryBriefOutput,
    OnboardingTurnIntent,
    PaymentRailPatch,
    PaymentRailSlot,
    PlannedChipSpec,
    QuestionOption,
    SavingsGoalSlot,
    SlotPatch,
    StatementSummarySlot,
    TurnHistoryEntry,
    UnderstoodPill,
    _apply_chip_selections_deterministic,
    _apply_cluster_resolution,
    _build_rule_condition,
    _compute_fixed_total_jpy,
    _normalize_usage_mode_for_rail,
    _resolve_due_date_in_cycle,
    apply_slot_patch_deterministic,
    build_question_for_slot,
    build_understood_pills,
    compute_deterministic_plan,
    compute_eligible_next_slots,
    get_missing_slots,
)
from app.ledger.fx_service import FxService, quantize_money
from app.ledger.safe_to_spend import SafeToSpendCalculator, SafeToSpendResult, compute_cycle_bounds
from app.llm.gateway import LLMGateway
from app.privacy.gate import PrivacyGate

logger = logging.getLogger(__name__)

__all__ = [
    "AdaptiveOnboardingAgentService",
    "ChipEffect",
    "ClusterResolutionPatch",
    "CommitOverrides",
    "Day1RuleSpec",
    "DeterministicPlanSummary",
    "DialogueTurn",
    "FixedObligationPatch",
    "FixedObligationSlot",
    "IncomeSlot",
    "LLMTurnControllerOutput",
    "LifeSituationSlot",
    "MAX_CLARIFICATION_TURNS",
    "MAX_DIALOGUE_TURNS_STORED",
    "MAX_FOLLOWUP_TURNS",
    "MAX_ONBOARDING_TURNS",
    "ONBOARDING_SESSION_JOB_TYPE",
    "OnboardingAgentTurnResponse",
    "OnboardingConversationalGraph",
    "OnboardingExtractRouteOutput",
    "OnboardingQuestionCard",
    "OnboardingQuestionPlanOutput",
    "OnboardingSessionExpiredError",
    "OnboardingSessionNotFoundError",
    "OnboardingSessionState",
    "OnboardingSessionStateError",
    "OnboardingSlots",
    "OnboardingSummaryBriefOutput",
    "OnboardingTurnIntent",
    "PaymentRailPatch",
    "PaymentRailSlot",
    "PlannedChipSpec",
    "QuestionOption",
    "SavingsGoalSlot",
    "SlotPatch",
    "StatementSummarySlot",
    "TurnHistoryEntry",
    "UnderstoodPill",
    "_apply_chip_selections_deterministic",
    "_apply_cluster_resolution",
    "_apply_skip_for_target",
    "_build_rule_condition",
    "_compute_fixed_total_jpy",
    "_finalize_ready_state",
    "_merge_statement_bundle_into_state",
    "_normalize_usage_mode_for_rail",
    "_resolve_due_date_in_cycle",
    "apply_slot_patch_deterministic",
    "build_question_for_slot",
    "build_understood_pills",
    "compute_deterministic_plan",
    "compute_eligible_next_slots",
    "get_missing_slots",
]


class OnboardingSessionNotFoundError(Exception):
    """Raised when an onboarding session does not exist or belongs to another tenant."""


class OnboardingSessionExpiredError(Exception):
    """Raised when an onboarding session has exceeded the 24-hour TTL."""


class OnboardingSessionStateError(Exception):
    """Raised on invalid state transition (e.g., already committed or cannot go back)."""


class AdaptiveOnboardingAgentService:
    """Orchestrates RLS-backed Agentic Onboarding sessions powered by LangGraph."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        gateway: LLMGateway,
        settings: Settings | None = None,
        privacy_gate: PrivacyGate | None = None,
    ) -> None:
        self._db = db
        self._gateway = gateway
        self._settings = settings or get_settings()
        self._privacy = privacy_gate or PrivacyGate()
        self._conv_graph = OnboardingConversationalGraph(
            gateway=self._gateway,
            settings=self._settings,
            privacy_gate=self._privacy,
        )

    async def start_session(
        self,
        *,
        user_id: uuid.UUID,
        lang: OnboardingLang = "vi",
        resume: bool = True,
    ) -> OnboardingAgentTurnResponse:
        """Start a fresh onboarding session or resume an active (<24h) RLS session."""
        now_utc = datetime.now(UTC)

        if resume:
            async with self._db.tenant_session(user_id) as session:
                existing_job = (
                    await session.execute(
                        select(IngestJob)
                        .where(IngestJob.job_type == ONBOARDING_SESSION_JOB_TYPE)
                        .order_by(IngestJob.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

                if (
                    existing_job is not None
                    and not (existing_job.payload_json or {}).get("purged")
                    and now_utc - existing_job.created_at <= timedelta(hours=STAGED_TTL_HOURS)
                ):
                    try:
                        state = OnboardingSessionState.model_validate(existing_job.payload_json)
                        if state.phase != "committed":
                            if state.lang != lang:
                                state.lang = lang
                                if state.phase == "interviewing":
                                    missing = get_missing_slots(state.slots)
                                    target = (
                                        state.current_question.target_slot
                                        if state.current_question
                                        else (missing[0] if missing else "life_situation")
                                    )
                                    state.current_question = build_question_for_slot(
                                        target, state.slots, lang=lang
                                    )
                                    state.current_option_effects = {}
                                existing_job.payload_json = state.model_dump(mode="json")
                            return self._to_turn_response(state)
                    except Exception:
                        logger.debug("Ignoring unreadable legacy onboarding session payload")

        session_id = uuid.uuid4()
        initial_slots = OnboardingSlots()
        first_q = build_question_for_slot("life_situation", initial_slots, lang=lang)
        state = OnboardingSessionState(
            session_id=session_id,
            lang=lang,
            turn_count=0,
            max_turns=MAX_ONBOARDING_TURNS,
            phase="interviewing",
            slots=initial_slots,
            current_question=first_q,
            current_option_effects={},
        )

        async with self._db.tenant_session(user_id) as session:
            job = IngestJob(
                id=session_id,
                user_id=user_id,
                channel="onboarding_agent",
                job_type=ONBOARDING_SESSION_JOB_TYPE,
                status="processing",
                extraction_tier="llm",
                payload_json=state.model_dump(mode="json"),
                created_at=now_utc,
            )
            session.add(job)
            await session.flush()

        return self._to_turn_response(state)

    async def handle_turn(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        selected_options: list[str] | None = None,
        free_text: str | None = None,
        audio: UploadedInput | None = None,
        files: list[UploadedInput] | None = None,
        skip: bool = False,
        lang: OnboardingLang = "vi",
    ) -> OnboardingAgentTurnResponse:
        """Process one multimodal turn through the LangGraph StateGraph under RLS."""
        state = await self._load_active_session(user_id=user_id, session_id=session_id)
        if state.phase == "committed":
            raise OnboardingSessionStateError("Onboarding session has already been committed.")

        graph_res = await self._conv_graph.run_turn(
            session_state=state,
            selected_options=selected_options,
            free_text=free_text,
            audio=audio,
            files=files,
            skip=skip,
            lang=lang,
        )

        await self._save_session(user_id=user_id, state=state)
        return self._to_turn_response(
            state,
            voice_transcript=graph_res.get("voice_transcript"),
            warnings=graph_res.get("warnings"),
            turn_pii_redactions=int(graph_res.get("turn_pii_redactions") or 0),
            execution_path=list(graph_res.get("execution_path") or []),
        )

    async def go_back(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
    ) -> OnboardingAgentTurnResponse:
        """Undo the last turn cleanly using the saved pre-turn snapshot."""
        state = await self._load_active_session(user_id=user_id, session_id=session_id)
        if state.phase == "committed":
            raise OnboardingSessionStateError("Onboarding session has already been committed.")
        if not state.history:
            return self._to_turn_response(state)

        last = state.history.pop()
        state.slots = OnboardingSlots.model_validate(last.slots_before)
        state.turn_count = last.turn_count_before
        state.clarification_turns = last.clarification_turns_before
        state.followup_used = last.followup_used_before
        state.dialogue_turns = state.dialogue_turns[: last.dialogue_len_before]
        state.current_option_effects = {
            k: ChipEffect.model_validate(v) for k, v in (last.option_effects_before or {}).items()
        }
        state.last_user_summary = last.last_user_summary_before
        state.last_turn_intent = last.last_turn_intent_before
        state.coach_summary_brief = last.coach_summary_brief_before
        state.phase = "interviewing"
        state.staged_transactions = state.staged_transactions[: last.staged_tx_count_before]
        state.day1_rules = state.day1_rules[: last.day1_rules_count_before]

        if last.question_before:
            state.current_question = OnboardingQuestionCard.model_validate(last.question_before)
        else:
            state.current_question = build_question_for_slot(
                last.target_slot, state.slots, lang=state.lang
            )

        await self._save_session(user_id=user_id, state=state)
        return self._to_turn_response(state)

    async def commit_session(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        overrides: CommitOverrides | None,
        ingestion_service: IngestionService,
        claim_email_validator: Any,
        token_issuer: Any,
    ) -> dict[str, Any]:
        """Atomically persist accounts, obligations, Day-1 rules, settings & staged txns."""
        state = await self._load_active_session(user_id=user_id, session_id=session_id)
        if state.phase == "committed":
            raise OnboardingSessionStateError("Onboarding session has already been committed.")

        ov = overrides or CommitOverrides()

        # 1. Validate optional claim_email BEFORE mutating any table or purging staged txns!
        normalized_claim_email: str | None = None
        if ov.claim_email and ov.claim_email.strip():
            normalized_claim_email = await claim_email_validator(ov.claim_email, user_id)

        # 2. Apply optional inline edits from SummaryView before final Decimal calculation
        if ov.monthly_income_jpy is not None:
            state.slots.income.monthly_income_jpy = quantize_money(ov.monthly_income_jpy)
            state.slots.income.source = "user"
            if ov.monthly_income_jpy > Decimal("0"):
                state.slots.income.income_declined = False
        if ov.payday_day is not None:
            state.slots.income.payday_day = _clamp_day(ov.payday_day)
        if ov.fixed_obligations is not None:
            state.slots.fixed_obligations = list(ov.fixed_obligations)
            state.slots.fixed_obligations_confirmed = True
        if ov.accounts is not None:
            state.slots.payment_rails = list(ov.accounts)
            state.slots.payment_rails_confirmed = True
        if ov.savings_preset_key is not None:
            state.slots.savings_goal.preset_key = ov.savings_preset_key
            if ov.monthly_savings_jpy is None and ov.savings_preset_key != "custom":
                state.slots.savings_goal.monthly_savings_jpy = None
        if ov.monthly_savings_jpy is not None:
            state.slots.savings_goal.monthly_savings_jpy = quantize_money(ov.monthly_savings_jpy)

        plan = compute_deterministic_plan(state.slots, lang=state.lang, day1_rules=state.day1_rules)

        staged_items = [
            ExtractedTransactionItem.model_validate(row) for row in state.staged_transactions
        ]
        created_rules_count = 0
        minted_token: str | None = None
        minted_expires_in: int | None = None
        primary_ob_id: uuid.UUID | None = None

        # 3. Persist profile, accounts, obligations & Day-1 rules inside tenant_session(user_id)
        async with self._db.tenant_session(user_id) as session:
            user = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user is None:
                raise OnboardingSessionNotFoundError("User not found.")

            user.base_currency = "JPY"
            user.timezone = "Asia/Tokyo"

            s_json = dict(user.settings_json or {})
            s_json["cycle_start_day"] = plan.payday_day
            s_json["monthly_income"] = str(plan.monthly_income_base)
            s_json["monthly_savings_target"] = str(plan.monthly_savings_goal_base)
            s_json["budget_mode"] = (
                "paycheck_cycle" if plan.monthly_income_base > Decimal("0") else "liquid_balance"
            )
            s_json["income_stability"] = state.slots.income.income_stability
            if state.slots.life_situation.work_mode:
                s_json["work_mode"] = state.slots.life_situation.work_mode
            if state.slots.statement_summary.email_autoforward_banks:
                s_json["email_autoforward_banks"] = list(
                    state.slots.statement_summary.email_autoforward_banks
                )
            s_json["onboarding_completed"] = True

            # Upgrade guest email in-place if requested
            if normalized_claim_email and normalized_claim_email != user.email.lower():
                user.email = normalized_claim_email
                if user.display_name.strip().lower() in ("guest", "anflow guest", ""):
                    user.display_name = normalized_claim_email.split("@", 1)[0][:120]
                s_json["is_guest"] = False
                minted_token, minted_expires_in = token_issuer(user.id, user.email)

            # Day-1 deterministic UserRule creation from resolved statement clusters
            if state.day1_rules:
                cat_by_slug = {
                    c.slug: c for c in (await session.execute(select(Category))).scalars().all()
                }
                existing_rules = list(
                    (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
                    .scalars()
                    .all()
                )
                for r_spec in state.day1_rules:
                    cond = _build_rule_condition(r_spec.merchant_pattern)
                    cat_obj = cat_by_slug.get(r_spec.target_category_slug)
                    cat_id = cat_obj.id if cat_obj is not None else None
                    matched_rule = next(
                        (er for er in existing_rules if (er.match_condition_json or {}) == cond),
                        None,
                    )
                    if matched_rule is not None:
                        matched_rule.target_category_id = cat_id
                        matched_rule.target_tx_type = r_spec.target_tx_type
                        matched_rule.priority = 20
                    else:
                        new_rule = UserRule(
                            user_id=user_id,
                            match_condition_json=cond,
                            target_category_id=cat_id,
                            target_tx_type=r_spec.target_tx_type,
                            priority=20,
                        )
                        session.add(new_rule)
                        existing_rules.append(new_rule)
                        created_rules_count += 1

            # Upsert accounts idempotently by (name_lower, currency)
            existing_accts = list(
                (await session.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            acct_index = {(a.name.strip().lower(), a.currency.upper()): a for a in existing_accts}
            accounts_to_save = plan.accounts or [
                PaymentRailSlot(
                    institution="MUFG",
                    name="MUFG",
                    account_type="bank",
                    currency="JPY",
                    usage_mode="daily",
                ),
                PaymentRailSlot(
                    institution="PayPay",
                    name="PayPay",
                    account_type="e_wallet",
                    currency="JPY",
                    usage_mode="daily",
                ),
            ]
            for rail in accounts_to_save:
                clean_name = (rail.name or rail.institution).strip()
                if not clean_name:
                    continue
                acct_ccy = rail.currency.upper()
                key = (clean_name.lower(), acct_ccy)
                ex = acct_index.get(key)
                if ex is not None:
                    ex.account_type = rail.account_type
                    ex.usage_mode = rail.usage_mode
                    if rail.opening_balance > Decimal("0"):
                        ex.current_balance = quantize_money(rail.opening_balance)
                else:
                    new_a = Account(
                        user_id=user_id,
                        name=clean_name[:120],
                        institution=rail.institution[:120],
                        currency=acct_ccy,
                        account_type=rail.account_type,
                        usage_mode=rail.usage_mode,
                        current_balance=quantize_money(rail.opening_balance),
                    )
                    session.add(new_a)
                    acct_index[key] = new_a

            await session.flush()
            s_json["account_modes"] = {str(a.id): a.usage_mode for a in acct_index.values()}
            user.settings_json = s_json

            # Upsert confirmed monthly RecurringObligation rows
            tz = ZoneInfo("Asia/Tokyo")
            today_local = datetime.now(tz).date()
            cycle_start, cycle_end = compute_cycle_bounds(today_local, plan.payday_day)

            existing_obs = list(
                (await session.execute(select(RecurringObligation))).scalars().all()
            )
            ob_index = {
                (o.merchant_pattern.strip().upper(), o.currency.upper()): o for o in existing_obs
            }
            for ob in plan.fixed_obligations:
                clean_ob_name = ob.name.strip()
                if not clean_ob_name or ob.amount <= Decimal("0"):
                    continue
                pat = clean_ob_name.upper()[:255]
                ob_ccy = ob.currency.upper()
                due_dt = _resolve_due_date_in_cycle(cycle_start, cycle_end, ob.due_day)
                ex_ob = ob_index.get((pat, ob_ccy))
                if ex_ob is not None:
                    ex_ob.name = clean_ob_name[:160]
                    ex_ob.amount = quantize_money(ob.amount)
                    ex_ob.next_due_date = due_dt
                    ex_ob.is_confirmed = True
                    target_ob = ex_ob
                else:
                    target_ob = RecurringObligation(
                        user_id=user_id,
                        name=clean_ob_name[:160],
                        merchant_pattern=pat,
                        amount=quantize_money(ob.amount),
                        currency=ob_ccy,
                        cadence="monthly",
                        next_due_date=due_dt,
                        is_confirmed=True,
                        detected_by="user",
                    )
                    session.add(target_ob)
                    ob_index[(pat, ob_ccy)] = target_ob
                await session.flush()
                if primary_ob_id is None:
                    primary_ob_id = target_ob.id

            await session.flush()

        # 4. Ingest staged transactions (if requested) & immediately purge staged blob!
        imported_count = 0
        skipped_dups = 0
        if ov.import_transactions and staged_items:
            ingest_res = await ingestion_service.ingest_staged_onboarding_items(
                user_id=user_id,
                items=staged_items,
            )
            imported_count = ingest_res.transactions_created
            skipped_dups = ingest_res.transactions_skipped_duplicate

        async with self._db.tenant_session(user_id) as purge_session:
            job = (
                await purge_session.execute(
                    select(IngestJob).where(
                        IngestJob.id == session_id,
                        IngestJob.job_type == ONBOARDING_SESSION_JOB_TYPE,
                    )
                )
            ).scalar_one_or_none()
            if job is not None:
                job.status = "done"
                job.completed_at = datetime.now(UTC)
                job.payload_json = {
                    "session_id": str(session_id),
                    "phase": "committed",
                    "purged": True,
                    "imported": bool(ov.import_transactions),
                    "imported_count": imported_count,
                    "skipped_duplicates": skipped_dups,
                }

        # 5. Compute live Safe-to-Spend & return full data bundle for API serialization
        async with self._db.readonly_tenant_session(user_id) as ro_session:
            user_row = (
                await ro_session.execute(select(User).where(User.id == user_id))
            ).scalar_one()
            all_accounts = list(
                (await ro_session.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            all_obs = list(
                (
                    await ro_session.execute(
                        select(RecurringObligation)
                        .where(RecurringObligation.is_confirmed.is_(True))
                        .order_by(RecurringObligation.created_at.asc())
                    )
                )
                .scalars()
                .all()
            )
            calc = SafeToSpendCalculator(fx_service=FxService(settings=self._settings))
            sts: SafeToSpendResult = await calc.calculate(ro_session, user_id=user_id)

        return {
            "user": user_row,
            "accounts": all_accounts,
            "obligations": all_obs,
            "primary_ob_id": primary_ob_id,
            "safe_to_spend": sts,
            "imported_transactions_count": imported_count,
            "skipped_duplicates_count": skipped_dups,
            "created_rules_count": created_rules_count,
            "access_token": minted_token,
            "expires_in": minted_expires_in,
        }

    # ------------------------------------------------------------------
    # Internal RLS Persistence & Serialization Helpers
    # ------------------------------------------------------------------

    async def _load_active_session(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
    ) -> OnboardingSessionState:
        async with self._db.tenant_session(user_id) as session:
            job = (
                await session.execute(
                    select(IngestJob).where(
                        IngestJob.id == session_id,
                        IngestJob.job_type == ONBOARDING_SESSION_JOB_TYPE,
                    )
                )
            ).scalar_one_or_none()
            if job is None:
                raise OnboardingSessionNotFoundError("Onboarding session not found.")
            if datetime.now(UTC) - job.created_at > timedelta(hours=STAGED_TTL_HOURS):
                job.payload_json = {"purged": True, "reason": "expired"}
                job.status = "failed"
                raise OnboardingSessionExpiredError("Onboarding session has expired (24h limit).")
            payload = dict(job.payload_json or {})
            if payload.get("purged") and payload.get("phase") == "committed":
                raise OnboardingSessionStateError("Onboarding session has already been committed.")
            return OnboardingSessionState.model_validate(payload)

    async def _save_session(
        self,
        *,
        user_id: uuid.UUID,
        state: OnboardingSessionState,
    ) -> None:
        async with self._db.tenant_session(user_id) as session:
            job = (
                await session.execute(
                    select(IngestJob).where(
                        IngestJob.id == state.session_id,
                        IngestJob.job_type == ONBOARDING_SESSION_JOB_TYPE,
                    )
                )
            ).scalar_one_or_none()
            if job is None:
                raise OnboardingSessionNotFoundError("Onboarding session not found.")
            job.payload_json = state.model_dump(mode="json")
            job.attempts = state.turn_count
            await session.flush()

    def _to_turn_response(
        self,
        state: OnboardingSessionState,
        *,
        voice_transcript: str | None = None,
        warnings: list[str] | None = None,
        turn_pii_redactions: int = 0,
        execution_path: list[str] | None = None,
    ) -> OnboardingAgentTurnResponse:
        missing = get_missing_slots(state.slots)
        est_total = (
            max(1, state.turn_count)
            if state.phase == "ready_to_confirm"
            else min(state.max_turns, max(state.turn_count + len(missing), state.turn_count + 1))
        )
        plan: DeterministicPlanSummary | None = None
        if state.phase == "ready_to_confirm" or (
            state.slots.income.monthly_income_jpy is not None
            and state.slots.income.monthly_income_jpy > Decimal("0")
        ):
            plan = compute_deterministic_plan(
                state.slots, lang=state.lang, day1_rules=state.day1_rules
            )
        return OnboardingAgentTurnResponse(
            session_id=state.session_id,
            lang=state.lang,
            turn_count=state.turn_count,
            max_turns=state.max_turns,
            estimated_total_turns=est_total,
            can_go_back=len(state.history) > 0 and state.phase != "committed",
            phase=state.phase,
            question=state.current_question if state.phase == "interviewing" else None,
            understood_pills=build_understood_pills(state.slots, lang=state.lang),
            slots=state.slots,
            plan=plan,
            voice_transcript=voice_transcript,
            warnings=list(warnings or []),
            pii_redactions=turn_pii_redactions,
            clarification_turns=state.clarification_turns,
            last_user_summary=state.last_user_summary,
            last_turn_intent=state.last_turn_intent,
            coach_summary_brief=state.coach_summary_brief,
            execution_path=list(execution_path or []),
        )
