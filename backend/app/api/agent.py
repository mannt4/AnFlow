"""Pillar 4 Full Action Copilot API (`/api/v1/agent`): threads, multi-turn chat, HITL actions & voice."""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.actions import (
    ActionConfirmResponse,
    ActionProposalCard,
    CopilotActionService,
    ProposalExpiredError,
    ProposalNotFoundError,
    ProposalStateConflictError,
    proposal_row_to_card,
)
from app.agent.graph import AgentChatResponse, FinancialAgent
from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import AgentActionProposal, AgentMessage, AgentThread
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier
from app.privacy.gate import PrivacyGate

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])

_MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB in-RAM cap (zero raw-file retention)

_AUDIO_MIME_FORMAT: dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
}


class AgentChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: uuid.UUID | None = None
    as_of_date: date | None = None
    locale: Literal["vi", "en", "ja"] | None = None


class AgentMessageOut(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    payload: dict[str, Any] | None = None
    action_proposal: ActionProposalCard | None = None
    created_at: datetime


class AgentThreadResponse(BaseModel):
    id: uuid.UUID
    title: str | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[AgentMessageOut] = Field(default_factory=list)


class VoiceTranscribeResponse(BaseModel):
    transcript: str


def get_financial_agent(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> FinancialAgent:
    return FinancialAgent(db=db, gateway=gateway, settings=settings)


def get_action_service(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> CopilotActionService:
    return CopilotActionService(db=db, gateway=gateway, settings=settings)


async def _resolve_thread_and_history(
    db: DatabaseManager,
    *,
    user_id: uuid.UUID,
    requested_thread_id: uuid.UUID | None,
) -> tuple[uuid.UUID, list[dict[str, Any]]]:
    """Load or create active RLS-enforced thread + last 10 turns for multi-turn routing."""
    now_utc = datetime.now(UTC)
    async with db.tenant_session(user_id) as session:
        thread: AgentThread | None = None
        if requested_thread_id is not None:
            thread = (
                await session.execute(
                    select(AgentThread).where(AgentThread.id == requested_thread_id)
                )
            ).scalar_one_or_none()
            if thread is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Thread not found: {requested_thread_id}",
                )
        else:
            thread = (
                await session.execute(
                    select(AgentThread).order_by(AgentThread.updated_at.desc()).limit(1)
                )
            ).scalar_one_or_none()
            if thread is None:
                thread = AgentThread(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    title=None,
                    created_at=now_utc,
                    updated_at=now_utc,
                )
                session.add(thread)
                await session.flush()

        recent_msgs = list(
            (
                await session.execute(
                    select(AgentMessage)
                    .where(AgentMessage.thread_id == thread.id)
                    .order_by(AgentMessage.created_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        recent_msgs.reverse()
        history = [
            {
                "role": m.role,
                "content": m.content,
                "payload": dict(m.payload_json) if isinstance(m.payload_json, dict) else None,
            }
            for m in recent_msgs
        ]
        return thread.id, history


async def _persist_turn(
    db: DatabaseManager,
    *,
    user_id: uuid.UUID,
    thread_id: uuid.UUID,
    raw_question: str,
    response: AgentChatResponse,
) -> None:
    """Persist PII-scrubbed user & assistant messages into `agent_messages` under RLS."""
    privacy = PrivacyGate()
    clean_q = privacy.process_text(raw_question, context_label="agent_message_user").sanitized_body_text
    now_utc = datetime.now(UTC)
    resp_dump = response.model_dump(mode="json")

    async with db.tenant_session(user_id) as session:
        thread = (
            await session.execute(select(AgentThread).where(AgentThread.id == thread_id))
        ).scalar_one_or_none()
        if thread is None:
            return
        if not thread.title:
            thread.title = clean_q[:80]
        thread.updated_at = now_utc

        session.add(
            AgentMessage(
                id=uuid.uuid4(),
                thread_id=thread.id,
                user_id=user_id,
                role="user",
                content=clean_q,
                payload_json=None,
                created_at=now_utc,
            )
        )
        session.add(
            AgentMessage(
                id=uuid.uuid4(),
                thread_id=thread.id,
                user_id=user_id,
                role="assistant",
                content=response.answer,
                payload_json=resp_dump,
                created_at=now_utc,
            )
        )
        await session.flush()


async def _hydrate_thread_response(
    db: DatabaseManager,
    *,
    user_id: uuid.UUID,
    thread: AgentThread,
    session: Any,
) -> AgentThreadResponse:
    now_utc = datetime.now(UTC)
    # Mark expired pending proposals in this thread automatically
    proposals = list(
        (
            await session.execute(
                select(AgentActionProposal).where(AgentActionProposal.thread_id == thread.id)
            )
        )
        .scalars()
        .all()
    )
    prop_by_id: dict[str, ActionProposalCard] = {}
    for p in proposals:
        if p.status == "pending" and now_utc > p.expires_at:
            p.status = "expired"
            p.resolved_at = now_utc
        prop_by_id[str(p.id)] = proposal_row_to_card(p)
    await session.flush()

    msgs = list(
        (
            await session.execute(
                select(AgentMessage)
                .where(AgentMessage.thread_id == thread.id)
                .order_by(AgentMessage.created_at.asc())
                .limit(60)
            )
        )
        .scalars()
        .all()
    )

    out_msgs: list[AgentMessageOut] = []
    for m in msgs:
        payload = dict(m.payload_json) if isinstance(m.payload_json, dict) else None
        live_card: ActionProposalCard | None = None
        if payload and isinstance(payload.get("action_proposal"), dict):
            pid = str(payload["action_proposal"].get("id") or "")
            if pid in prop_by_id:
                live_card = prop_by_id[pid]
                payload["action_proposal"] = live_card.model_dump(mode="json")
        out_msgs.append(
            AgentMessageOut(
                id=m.id,
                role=m.role,  # type: ignore[arg-type]
                content=m.content,
                payload=payload,
                action_proposal=live_card,
                created_at=m.created_at,
            )
        )

    return AgentThreadResponse(
        id=thread.id,
        title=thread.title,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        messages=out_msgs,
    )


@router.get("/threads/current", response_model=AgentThreadResponse)
async def get_current_thread(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AgentThreadResponse:
    """Return the user's active conversation thread with messages and live Action Card states."""
    now_utc = datetime.now(UTC)
    async with db.tenant_session(user_id) as session:
        thread = (
            await session.execute(
                select(AgentThread).order_by(AgentThread.updated_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if thread is None:
            thread = AgentThread(
                id=uuid.uuid4(),
                user_id=user_id,
                title=None,
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(thread)
            await session.flush()
        return await _hydrate_thread_response(db, user_id=user_id, thread=thread, session=session)


@router.post("/threads/reset", response_model=AgentThreadResponse)
async def reset_thread(
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> AgentThreadResponse:
    """Create a fresh conversation thread (preserves past history in DB, starts clean context)."""
    now_utc = datetime.now(UTC)
    async with db.tenant_session(user_id) as session:
        thread = AgentThread(
            id=uuid.uuid4(),
            user_id=user_id,
            title=None,
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(thread)
        await session.flush()
        return AgentThreadResponse(
            id=thread.id,
            title=thread.title,
            created_at=thread.created_at,
            updated_at=thread.updated_at,
            messages=[],
        )


@router.post("/chat", response_model=AgentChatResponse)
async def agent_chat(
    payload: AgentChatRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    agent: FinancialAgent = Depends(get_financial_agent),  # noqa: B008
) -> AgentChatResponse:
    """Run the multi-turn LangGraph Copilot, persist turn in thread, and return grounded response."""
    thread_id, history = await _resolve_thread_and_history(
        db,
        user_id=user_id,
        requested_thread_id=payload.thread_id,
    )
    try:
        response = await agent.run(
            user_id=user_id,
            question=payload.question,
            thread_id=thread_id,
            history=history,
            as_of_date=payload.as_of_date,
            locale=payload.locale,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    response.thread_id = thread_id
    await _persist_turn(
        db,
        user_id=user_id,
        thread_id=thread_id,
        raw_question=payload.question,
        response=response,
    )
    return response


@router.post("/chat/stream")
async def agent_chat_stream(
    payload: AgentChatRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    agent: FinancialAgent = Depends(get_financial_agent),  # noqa: B008
) -> StreamingResponse:
    """Stream LangGraph transitions, answer deltas, and final grounded response via SSE."""
    thread_id, history = await _resolve_thread_and_history(
        db,
        user_id=user_id,
        requested_thread_id=payload.thread_id,
    )

    async def _event_stream() -> AsyncIterator[str]:
        async for evt in agent.stream_events(
            user_id=user_id,
            question=payload.question,
            thread_id=thread_id,
            history=history,
            as_of_date=payload.as_of_date,
            locale=payload.locale,
        ):
            event_type = evt.get("event", "message")
            if event_type == "final" and isinstance(evt.get("response"), dict):
                evt["response"]["thread_id"] = str(thread_id)
                final_resp = AgentChatResponse.model_validate(evt["response"])
                await _persist_turn(
                    db,
                    user_id=user_id,
                    thread_id=thread_id,
                    raw_question=payload.question,
                    response=final_resp,
                )
            yield f"event: {event_type}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


@router.post("/actions/{proposal_id}/confirm", response_model=ActionConfirmResponse)
async def confirm_action_proposal(
    proposal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    actions: CopilotActionService = Depends(get_action_service),  # noqa: B008
) -> ActionConfirmResponse:
    """Confirm and execute a server-persisted HITL Action Proposal (idempotent + RLS + TTL)."""
    try:
        return await actions.confirm_proposal(user_id=user_id, proposal_id=proposal_id)
    except ProposalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except ProposalStateConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/actions/{proposal_id}/cancel", response_model=ActionProposalCard)
async def cancel_action_proposal(
    proposal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    actions: CopilotActionService = Depends(get_action_service),  # noqa: B008
) -> ActionProposalCard:
    """Cancel a pending HITL Action Proposal without modifying ledger tables."""
    try:
        return await actions.cancel_proposal(user_id=user_id, proposal_id=proposal_id)
    except ProposalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProposalStateConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_agent_voice(
    file: UploadFile = File(...),  # noqa: B008
    _user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> VoiceTranscribeResponse:
    """Transcribe a short voice question in RAM (zero raw-audio retention) and scrub PII."""
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Empty audio recording.",
        )
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Audio recording exceeds 15 MB limit.",
        )

    mime = (file.content_type or "audio/webm").split(";")[0].strip().lower()
    audio_fmt = _AUDIO_MIME_FORMAT.get(mime, "webm")
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    messages = [
        {
            "role": "system",
            "content": (
                "Transcribe the user's spoken personal-finance question or command accurately "
                "into clean Vietnamese, English, or Japanese (preserving JPY/VND/man/triệu numbers). "
                "Return ONLY the plain transcript text with no quotes or commentary."
            ),
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Transcribe this voice message for the AnFlow copilot."},
                {"type": "input_audio", "input_audio": {"data": b64, "format": audio_fmt}},
            ],
        },
    ]
    res = await gateway.complete(
        messages=messages,
        tier=ModelTier.TIER_1_MULTIMODAL,
        temperature=0.0,
        span_name="transcribe_agent_voice",
        metadata={"task": "transcribe_agent_voice"},
    )
    clean_transcript = (
        PrivacyGate()
        .process_text(res.content.strip(), context_label="agent_voice_transcript")
        .sanitized_body_text.strip()
    )
    return VoiceTranscribeResponse(transcript=clean_transcript)
