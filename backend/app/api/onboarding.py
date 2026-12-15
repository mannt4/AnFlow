"""Adaptive 1-Question-Per-Screen Onboarding Agent API (`/api/v1/onboarding/agent/*`)."""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select

from app.api.auth import (
    OnboardingResponse,
    _normalize_claim_email,
    _to_profile,
)
from app.api.ingest import get_ingestion_service
from app.api.ledger import AccountResponse, ObligationResponse, _normalize_usage_mode
from app.core.auth import create_access_token, get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.errors import StructuredHTTPException
from app.core.rate_limit import onboarding_analyze_limiter
from app.db.models import RecurringObligation, User
from app.ingestion.service import IngestionService
from app.intelligence.onboarding_agent import (
    AdaptiveOnboardingAgentService,
    CommitOverrides,
    OnboardingAgentTurnResponse,
    OnboardingSessionExpiredError,
    OnboardingSessionNotFoundError,
    OnboardingSessionStateError,
)
from app.intelligence.onboarding_profiler import OnboardingLang, UploadedInput
from app.llm.gateway import LLMGateway, get_llm_gateway

router = APIRouter(prefix="/api/v1/onboarding/agent", tags=["onboarding"])

MAX_AGENT_FILES = 3
MAX_AGENT_FILE_BYTES = 10 * 1024 * 1024  # 10 MB per file
MAX_AGENT_TOTAL_BYTES = 25 * 1024 * 1024  # 25 MB per request
MAX_AGENT_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_FREE_TEXT_LEN = 2500


class StartOnboardingAgentRequest(BaseModel):
    lang: OnboardingLang = "vi"
    resume: bool = True


class BackOnboardingAgentRequest(BaseModel):
    session_id: uuid.UUID


class CommitOnboardingAgentRequest(CommitOverrides):
    session_id: uuid.UUID


def _parse_selected_options_json(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return []
    text = raw.strip()
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="selected_options_json must be a valid JSON list of option IDs.",
        ) from exc
    if not isinstance(loaded, list):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="selected_options_json must be a JSON array.",
        )
    return [str(x).strip()[:120] for x in loaded if str(x).strip()][:12]


@router.post("/start", response_model=OnboardingAgentTurnResponse)
async def start_onboarding_agent(
    payload: StartOnboardingAgentRequest | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> OnboardingAgentTurnResponse:
    """Start or resume an Adaptive 1-Question-Per-Screen Onboarding session under RLS."""
    req = payload or StartOnboardingAgentRequest()

    async with db.readonly_tenant_session(user_id) as session:
        user_row = (
            await session.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        is_guest = bool((user_row.settings_json or {}).get("is_guest", False))

    if is_guest and settings.effective_rate_limit_enabled:
        allowed, retry_after = onboarding_analyze_limiter.check_and_record(
            f"guest:{user_id}",
            limit=settings.onboarding_analyze_rate_limit_per_guest,
            window_seconds=86400,
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    "Too many onboarding sessions started for this guest. Please try again later."
                ),
                headers={"Retry-After": str(retry_after)},
            )

    svc = AdaptiveOnboardingAgentService(db=db, gateway=gateway, settings=settings)
    return await svc.start_session(user_id=user_id, lang=req.lang, resume=req.resume)


@router.post("/turn", response_model=OnboardingAgentTurnResponse)
async def submit_onboarding_agent_turn(
    session_id: Annotated[uuid.UUID, Form()],
    selected_options_json: Annotated[str | None, Form()] = None,
    free_text: Annotated[str | None, Form()] = None,
    audio: Annotated[UploadFile | None, File()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
    skip: Annotated[bool, Form()] = False,
    lang: Annotated[Literal["vi", "en"], Form()] = "vi",
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> OnboardingAgentTurnResponse:
    """Process one multimodal onboarding turn (chips, free text, voice, and/or 1-3 CSV/PDF)."""
    selected_options = _parse_selected_options_json(selected_options_json)
    clean_text = (free_text or "").strip()[:MAX_FREE_TEXT_LEN]
    uploaded_files = list(files or [])

    if len(uploaded_files) > MAX_AGENT_FILES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Maximum {MAX_AGENT_FILES} statement files (.csv/.pdf) can be uploaded per turn."
            ),
        )

    if (
        not selected_options
        and not clean_text
        and audio is None
        and not uploaded_files
        and not skip
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide selected options, text, voice audio, CSV/PDF statement, or skip=true.",
        )

    # Read files transiently into RAM (zero raw-file retention)
    in_memory_files: list[UploadedInput] = []
    total_bytes = 0
    for up in uploaded_files:
        raw = await up.read()
        if len(raw) > MAX_AGENT_FILE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File '{up.filename or 'statement'}' exceeds the 10 MB limit.",
            )
        total_bytes += len(raw)
        if total_bytes > MAX_AGENT_TOTAL_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Total upload size exceeds the 25 MB per-turn limit.",
            )
        in_memory_files.append(
            UploadedInput(
                filename=up.filename or "statement.csv",
                content_type=up.content_type or "application/octet-stream",
                data=raw,
            )
        )

    in_memory_audio: UploadedInput | None = None
    if audio is not None:
        raw_audio = await audio.read()
        if len(raw_audio) > MAX_AGENT_AUDIO_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Audio clip exceeds the 10 MB limit.",
            )
        total_bytes += len(raw_audio)
        if total_bytes > MAX_AGENT_TOTAL_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Total upload size exceeds the 25 MB per-turn limit.",
            )
        if raw_audio:
            in_memory_audio = UploadedInput(
                filename=audio.filename or "voice.webm",
                content_type=audio.content_type or "audio/webm",
                data=raw_audio,
            )

    svc = AdaptiveOnboardingAgentService(db=db, gateway=gateway, settings=settings)
    try:
        return await svc.handle_turn(
            user_id=user_id,
            session_id=session_id,
            selected_options=selected_options,
            free_text=clean_text or None,
            audio=in_memory_audio,
            files=in_memory_files or None,
            skip=skip,
            lang=lang,
        )
    except OnboardingSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OnboardingSessionExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except OnboardingSessionStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/back", response_model=OnboardingAgentTurnResponse)
async def go_back_onboarding_agent(
    payload: BackOnboardingAgentRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> OnboardingAgentTurnResponse:
    """Rewind one onboarding turn cleanly using the pre-turn state snapshot."""
    svc = AdaptiveOnboardingAgentService(db=db, gateway=gateway, settings=settings)
    try:
        return await svc.go_back(user_id=user_id, session_id=payload.session_id)
    except OnboardingSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OnboardingSessionExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except OnboardingSessionStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/commit", response_model=OnboardingResponse)
async def commit_onboarding_agent(
    payload: CommitOnboardingAgentRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
    ingestion_service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> OnboardingResponse:
    """Atomically commit onboarding slots, Day-1 rules & staged transactions under RLS."""

    async def _validate_claim_email(raw_email: str, current_uid: uuid.UUID) -> str:
        normalized = _normalize_claim_email(raw_email)
        existing_uid = await db.resolve_user_id_by_email(normalized)
        if existing_uid is not None and existing_uid != current_uid:
            raise StructuredHTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An AnFlow account with this email already exists.",
                code="email_already_exists",
                extra={"email": normalized},
            )
        return normalized

    def _issue_token(uid: uuid.UUID, email: str) -> tuple[str, int]:
        return create_access_token(user_id=uid, email=email, mode="user", settings=settings)

    svc = AdaptiveOnboardingAgentService(db=db, gateway=gateway, settings=settings)
    overrides = CommitOverrides.model_validate(payload.model_dump(exclude={"session_id"}))
    try:
        res = await svc.commit_session(
            user_id=user_id,
            session_id=payload.session_id,
            overrides=overrides,
            ingestion_service=ingestion_service,
            claim_email_validator=_validate_claim_email,
            token_issuer=_issue_token,
        )
    except OnboardingSessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OnboardingSessionExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except OnboardingSessionStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    all_obs: list[RecurringObligation] = res["obligations"]
    primary_ob_id = res["primary_ob_id"]
    primary_ob = next((o for o in all_obs if o.id == primary_ob_id), None)
    if primary_ob is None and all_obs:
        primary_ob = all_obs[0]

    def _ob_resp(o: RecurringObligation) -> ObligationResponse:
        return ObligationResponse(
            id=o.id,
            name=o.name,
            merchant_pattern=o.merchant_pattern,
            amount=o.amount,
            currency=o.currency,
            cadence=o.cadence,
            next_due_date=o.next_due_date,
            is_confirmed=o.is_confirmed,
            detected_by=o.detected_by,
            created_at=o.created_at,
        )

    return OnboardingResponse(
        user=_to_profile(res["user"], settings),
        accounts=[
            AccountResponse(
                id=a.id,
                name=a.name,
                institution=a.institution,
                currency=a.currency,
                account_type=a.account_type,
                usage_mode=_normalize_usage_mode(getattr(a, "usage_mode", "daily")),
                last4_masked=a.last4_masked,
                current_balance=a.current_balance,
                last_reconciled_at=a.last_reconciled_at,
                created_at=a.created_at,
            )
            for a in res["accounts"]
        ],
        recurring_obligation=_ob_resp(primary_ob) if primary_ob is not None else None,
        obligations=[_ob_resp(o) for o in all_obs],
        safe_to_spend=res["safe_to_spend"],
        imported_transactions_count=res["imported_transactions_count"],
        skipped_duplicates_count=res["skipped_duplicates_count"],
        created_rules_count=res["created_rules_count"],
        access_token=res["access_token"],
        expires_in=res["expires_in"],
    )
