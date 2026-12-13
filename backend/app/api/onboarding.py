"""Context-First 3-Step AI Onboarding Analysis API (`POST /api/v1/onboarding/analyze`)."""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select

from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.rate_limit import onboarding_analyze_limiter
from app.db.models import User
from app.intelligence.onboarding_profiler import (
    LivingContext,
    OnboardingAnalysisResponse,
    OnboardingMergeExpiredError,
    OnboardingMergeNotFoundError,
    OnboardingProfiler,
    TransitIcMode,
    UploadedInput,
)
from app.llm.gateway import LLMGateway, get_llm_gateway

router = APIRouter(prefix="/api/v1/onboarding", tags=["onboarding"])

MAX_ONBOARDING_FILES = 15
MAX_ONBOARDING_FILE_BYTES = 10 * 1024 * 1024  # 10 MB per file
MAX_ONBOARDING_TOTAL_BYTES = 35 * 1024 * 1024  # 35 MB per request
MAX_ONBOARDING_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_BIO_TEXT_LEN = 2500


def _parse_selected_institutions(raw_values: list[str] | None) -> list[str]:
    """Accept repeated form fields, a JSON list string, or a comma-separated string."""
    if not raw_values:
        return []
    parsed: list[str] = []
    seen: set[str] = set()
    for entry in raw_values:
        text = (entry or "").strip()
        if not text:
            continue
        candidates: list[str]
        if text.startswith("[") and text.endswith("]"):
            try:
                loaded = json.loads(text)
                candidates = [str(x) for x in loaded] if isinstance(loaded, list) else [text]
            except json.JSONDecodeError:
                candidates = [text]
        elif "," in text and "/" not in text:
            candidates = [part.strip() for part in text.split(",")]
        else:
            candidates = [text]
        for cand in candidates:
            clean = cand.strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                parsed.append(clean[:120])
    return parsed[:25]


@router.post("/analyze", response_model=OnboardingAnalysisResponse)
async def analyze_onboarding_inputs(
    files: Annotated[list[UploadFile] | None, File()] = None,
    audio: Annotated[UploadFile | None, File()] = None,
    bio_text: Annotated[str | None, Form()] = None,
    lang: Annotated[Literal["vi", "en"], Form()] = "vi",
    living_context: Annotated[LivingContext | None, Form()] = None,
    selected_institutions: Annotated[list[str] | None, Form()] = None,
    transit_ic_mode: Annotated[TransitIcMode, Form()] = "topup_as_transport",
    merge_analysis_id: Annotated[uuid.UUID | None, Form()] = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> OnboardingAnalysisResponse:
    """Analyze 0-15 history files, optional voice/bio, context priors, or multi-wave merges."""
    uploaded_files = list(files or [])
    if len(uploaded_files) > MAX_ONBOARDING_FILES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Maximum {MAX_ONBOARDING_FILES} files can be analyzed at once.",
        )

    clean_bio = (bio_text or "").strip()
    if len(clean_bio) > MAX_BIO_TEXT_LEN:
        clean_bio = clean_bio[:MAX_BIO_TEXT_LEN]

    parsed_institutions = _parse_selected_institutions(selected_institutions)

    if (
        not uploaded_files
        and audio is None
        and not clean_bio
        and merge_analysis_id is None
        and living_context is None
        and not parsed_institutions
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Provide at least one screenshot/statement file, a voice clip, a short bio, "
                "or a living context selection."
            ),
        )

    # Check per-guest rate limit cleanly (bypassed in APP_ENV=test unless overridden)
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
                    "Too many onboarding analyses for this guest session. Please try again later."
                ),
                headers={"Retry-After": str(retry_after)},
            )

    # Read files transiently into RAM enforcing strict 10 MB/file and 35 MB/request caps
    in_memory_files: list[UploadedInput] = []
    total_request_bytes = 0
    for up in uploaded_files:
        raw = await up.read()
        if len(raw) > MAX_ONBOARDING_FILE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File '{up.filename or 'upload'}' exceeds the 10 MB limit.",
            )
        total_request_bytes += len(raw)
        if total_request_bytes > MAX_ONBOARDING_TOTAL_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Total uploaded size exceeds the 35 MB per-request limit.",
            )
        in_memory_files.append(
            UploadedInput(
                filename=up.filename or "upload",
                content_type=up.content_type or "application/octet-stream",
                data=raw,
            )
        )

    in_memory_audio: UploadedInput | None = None
    if audio is not None:
        raw_audio = await audio.read()
        if len(raw_audio) > MAX_ONBOARDING_AUDIO_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Uploaded audio exceeds the 10 MB limit.",
            )
        total_request_bytes += len(raw_audio)
        if total_request_bytes > MAX_ONBOARDING_TOTAL_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Total uploaded size exceeds the 35 MB per-request limit.",
            )
        if raw_audio:
            in_memory_audio = UploadedInput(
                filename=audio.filename or "voice.webm",
                content_type=audio.content_type or "audio/webm",
                data=raw_audio,
            )

    profiler = OnboardingProfiler(db=db, gateway=gateway, settings=settings)
    try:
        return await profiler.analyze(
            user_id=user_id,
            files=in_memory_files,
            audio=in_memory_audio,
            bio_text=clean_bio or None,
            lang=lang,
            living_context=living_context,
            selected_institutions=parsed_institutions,
            transit_ic_mode=transit_ic_mode,
            merge_analysis_id=merge_analysis_id,
        )
    except OnboardingMergeNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OnboardingMergeExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=str(exc),
        ) from exc
