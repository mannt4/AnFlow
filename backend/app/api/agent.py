"""Pillar 4 Full Action Copilot API (`/api/v1/agent`): threads, multi-turn chat, HITL actions &
voice."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agent.actions import (
    ActionConfirmResponse,
    ActionIntentPayload,
    ActionProposalCard,
    CopilotActionService,
    ProposalExpiredError,
    ProposalNotFoundError,
    ProposalStateConflictError,
    proposal_row_to_card,
)
from app.agent.graph import AgentChatResponse, FinancialAgent, detect_locale, format_money_prose
from app.agent.graph_v2 import FinancialAgentV2
from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import AgentActionProposal, AgentMessage, AgentThread, User
from app.ingestion.intake_router import (
    UniversalIntakeRouter,
    classify_attachment_kind,
)
from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import ExtractedTransactionItem
from app.ingestion.tabular import has_corrupted_binary_payload, is_excel_filename_or_mime
from app.ledger.service import user_today
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier
from app.privacy.gate import PrivacyGate

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])

_MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB in-RAM cap (zero raw-file retention)
_MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB single receipt photo cap
_MAX_STATEMENT_BYTES = 20 * 1024 * 1024  # 20 MB per statement file
_MAX_STATEMENT_FILES = 3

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


class ExcludeEntityRequest(BaseModel):
    """Structured 1-tap UI exclusion trigger (`Không thuộc nhóm này` on EntityEvidenceStrip)."""

    merchant_raw: str = Field(min_length=1, max_length=255)
    exclude_from_brand: str = Field(min_length=1, max_length=120)


class AgentChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: uuid.UUID | None = None
    as_of_date: date | None = None
    locale: Literal["vi", "en", "ja"] | None = None
    exclude_entity: ExcludeEntityRequest | None = None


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


class ActionConfirmRequest(BaseModel):
    """Optional confirmation overrides (category/role chips & exclusions on Statement Cards)."""

    category_overrides: dict[str, str] = Field(default_factory=dict)
    role_overrides: dict[str, Literal["expense", "transfer", "income", "refund"]] = Field(
        default_factory=dict
    )
    excluded_row_refs: list[str] = Field(default_factory=list)
    acknowledged_reconciliation_warning: bool = False


def get_financial_agent(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> FinancialAgent | FinancialAgentV2:
    if settings.copilot_engine == "v2":
        return FinancialAgentV2(db=db, gateway=gateway, settings=settings)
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
) -> tuple[uuid.UUID, list[dict[str, Any]], dict[str, Any]]:
    """Load or create active RLS-enforced thread + last 10 turns + structured working memory."""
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
                    working_memory_json={},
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
                    .order_by(AgentMessage.seq_num.desc(), AgentMessage.created_at.desc())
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
        working_memory = (
            dict(thread.working_memory_json) if isinstance(thread.working_memory_json, dict) else {}
        )
        return thread.id, history, working_memory


async def _persist_turn(
    db: DatabaseManager,
    *,
    user_id: uuid.UUID,
    thread_id: uuid.UUID,
    raw_question: str,
    response: AgentChatResponse,
    working_memory_update: dict[str, Any] | None = None,
) -> None:
    """Persist PII-scrubbed user & assistant messages with strict monotonic ordering under RLS."""
    privacy = PrivacyGate()
    clean_q = privacy.process_text(
        raw_question, context_label="agent_message_user"
    ).sanitized_body_text
    user_ts = datetime.now(UTC)
    assistant_ts = user_ts + timedelta(milliseconds=1)
    resp_dump = response.model_dump(mode="json")

    async with db.tenant_session(user_id) as session:
        thread = (
            await session.execute(select(AgentThread).where(AgentThread.id == thread_id))
        ).scalar_one_or_none()
        if thread is None:
            return
        if not thread.title:
            thread.title = clean_q[:80]
        thread.updated_at = assistant_ts
        if working_memory_update is not None:
            thread.working_memory_json = dict(working_memory_update)

        max_seq = (
            await session.execute(
                select(func.coalesce(func.max(AgentMessage.seq_num), 0)).where(
                    AgentMessage.thread_id == thread.id
                )
            )
        ).scalar_one()
        next_seq = int(max_seq or 0) + 1

        session.add(
            AgentMessage(
                id=uuid.uuid4(),
                thread_id=thread.id,
                user_id=user_id,
                role="user",
                content=clean_q,
                payload_json={},
                seq_num=next_seq,
                created_at=user_ts,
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
                seq_num=next_seq + 1,
                created_at=assistant_ts,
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
                .order_by(AgentMessage.seq_num.asc(), AgentMessage.created_at.asc())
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
                role=m.role,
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
    agent: FinancialAgent | FinancialAgentV2 = Depends(get_financial_agent),  # noqa: B008
) -> AgentChatResponse:
    """Run the multi-turn LangGraph Copilot (v1 or v2), persist turn & working memory, return
    response."""
    thread_id, history, working_memory = await _resolve_thread_and_history(
        db,
        user_id=user_id,
        requested_thread_id=payload.thread_id,
    )
    try:
        if isinstance(agent, FinancialAgentV2):
            response = await agent.run(
                user_id=user_id,
                question=payload.question,
                thread_id=thread_id,
                history=history,
                working_memory=working_memory,
                exclude_entity_request=(
                    payload.exclude_entity.model_dump(mode="json")
                    if payload.exclude_entity
                    else None
                ),
                as_of_date=payload.as_of_date,
                locale=payload.locale,
            )
        else:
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
        working_memory_update=response.working_memory_snapshot,
    )
    return response


@router.post("/chat/stream")
async def agent_chat_stream(
    payload: AgentChatRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    agent: FinancialAgent | FinancialAgentV2 = Depends(get_financial_agent),  # noqa: B008
) -> StreamingResponse:
    """Stream LangGraph transitions, status updates, answer deltas, and final grounded response via
    SSE.
    """
    thread_id, history, working_memory = await _resolve_thread_and_history(
        db,
        user_id=user_id,
        requested_thread_id=payload.thread_id,
    )

    async def _event_stream() -> AsyncIterator[str]:
        stream_iter = (
            agent.stream_events(
                user_id=user_id,
                question=payload.question,
                thread_id=thread_id,
                history=history,
                working_memory=working_memory,
                exclude_entity_request=(
                    payload.exclude_entity.model_dump(mode="json")
                    if payload.exclude_entity
                    else None
                ),
                as_of_date=payload.as_of_date,
                locale=payload.locale,
            )
            if isinstance(agent, FinancialAgentV2)
            else agent.stream_events(
                user_id=user_id,
                question=payload.question,
                thread_id=thread_id,
                history=history,
                as_of_date=payload.as_of_date,
                locale=payload.locale,
            )
        )
        async for evt in stream_iter:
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
                    working_memory_update=final_resp.working_memory_snapshot,
                )
            yield f"event: {event_type}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")


async def _read_and_validate_uploads(
    *,
    files: list[UploadFile] | None,
    file: UploadFile | None,
) -> tuple[Literal["image", "statement"], list[tuple[str, str, bytes]]]:
    """Read uploaded bytes strictly into RAM and validate count/type/size/integrity upfront."""
    uploads: list[UploadFile] = []
    if files:
        uploads.extend(files)
    if file is not None:
        uploads.append(file)
    if not uploads:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Vui lòng đính kèm 1 ảnh hóa đơn hoặc 1–3 tệp sao kê CSV/Excel/PDF.",
        )

    kinds = [classify_attachment_kind(up.filename or "", up.content_type) for up in uploads]
    if "unsupported" in kinds:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "Chỉ hỗ trợ 1 ảnh hóa đơn (JPG/PNG/HEIC/WebP) "
                "hoặc 1–3 tệp sao kê CSV/Excel/PDF."
            ),
        )

    unique_kinds = set(kinds)
    if len(unique_kinds) > 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Vui lòng gửi riêng ảnh hóa đơn và tệp sao kê CSV/Excel/PDF trong từng lượt.",
        )

    attach_kind = kinds[0]
    if attach_kind == "image":
        if len(uploads) > 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Chỉ hỗ trợ tối đa 1 ảnh hóa đơn / chuyển khoản mỗi lượt (1 ảnh = 1 giao "
                    "dịch). "
                    "Để nạp nhiều giao dịch, vui lòng tải tệp sao kê CSV hoặc PDF."
                ),
            )
        up = uploads[0]
        fname = (up.filename or "receipt.jpg")[:120]
        raw_bytes = await up.read()
        if not raw_bytes:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Ảnh đính kèm bị trống.",
            )
        if len(raw_bytes) > _MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Ảnh đính kèm vượt quá giới hạn 15 MB.",
            )
        return "image", [(fname, up.content_type or "image/jpeg", raw_bytes)]

    # Statement branch: 1-3 CSV/Excel/PDF/TXT files
    if len(uploads) > _MAX_STATEMENT_FILES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Chỉ hỗ trợ tối đa {_MAX_STATEMENT_FILES} tệp sao kê CSV/Excel/PDF mỗi lượt.",
        )

    buffered: list[tuple[str, str, bytes]] = []
    for up in uploads:
        fname = (up.filename or "statement.csv")[:120]
        mime_full = up.content_type or ""
        mime = mime_full.split(";")[0].strip().lower()
        raw_bytes = await up.read()
        if not raw_bytes:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Tệp sao kê '{fname}' bị trống.",
            )
        if len(raw_bytes) > _MAX_STATEMENT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Tệp sao kê '{fname}' vượt quá giới hạn 20 MB.",
            )
        if is_excel_filename_or_mime(fname, mime, raw_bytes) and has_corrupted_binary_payload(
            raw_bytes, filename=fname, mime_type=mime
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Không thể đọc tệp Excel '{fname}' (tệp bị lỗi hoặc không đúng định dạng "
                    "bảng). "
                    "Bạn hãy xuất lại sang .xlsx chuẩn hoặc .csv/.pdf nhé."
                ),
            )
        if (
            not fname.lower().endswith(".pdf")
            and mime != "application/pdf"
            and not raw_bytes.lstrip().startswith(b"%PDF")
            and has_corrupted_binary_payload(raw_bytes, filename=fname, mime_type=mime)
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Không thể đọc tệp '{fname}'. "
                    "Vui lòng kiểm tra lại định dạng CSV/Excel/PDF."
                ),
            )
        buffered.append((fname, mime_full, raw_bytes))
    return "statement", buffered


async def _execute_attachment_propose(
    *,
    attach_kind: Literal["image", "statement"],
    buffered_files: list[tuple[str, str, bytes]],
    thread_id: uuid.UUID | None,
    caption: str | None,
    locale: Literal["vi", "en", "ja"] | None,
    as_of_date: date | None,
    pdf_password: str | None,
    user_id: uuid.UUID,
    db: DatabaseManager,
    gateway: LLMGateway,
    actions: CopilotActionService,
    on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> AgentChatResponse:
    """Shared Propose-then-Confirm execution engine for both JSON and SSE endpoints."""
    try:
        resolved_thread_id, _, _ = await _resolve_thread_and_history(
            db,
            user_id=user_id,
            requested_thread_id=thread_id,
        )

        privacy = PrivacyGate()
        clean_caption = (
            privacy.process_text(
                caption, context_label="chat_attachment_caption"
            ).sanitized_body_text.strip()[:300]
            if caption and caption.strip()
            else None
        )
        eff_locale: Literal["vi", "en", "ja"] = (
            locale
            if locale in ("vi", "en", "ja")
            else (detect_locale(clean_caption, None) if clean_caption else "vi")
        )

        async with db.readonly_tenant_session(user_id) as ro:
            user_row = (
                await ro.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user_row is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            base_ccy = user_row.base_currency.upper()
            tz_name = user_row.timezone or "Asia/Tokyo"

        eff_as_of = as_of_date or user_today(tz_name)
        extractor = MultimodalExtractor(gateway, privacy)
        trace_id = uuid.uuid4().hex

        async def _emit(
            stage: str,
            percent: int,
            vi_msg: str,
            en_msg: str,
            ja_msg: str,
            meta: dict[str, Any] | None = None,
        ) -> None:
            if on_progress is None:
                return
            msg = vi_msg if eff_locale == "vi" else (ja_msg if eff_locale == "ja" else en_msg)
            await on_progress(
                {
                    "event": "progress",
                    "stage": stage,
                    "percent": percent,
                    "message": msg,
                    "meta": meta or {},
                }
            )

        # --- Branch 1: 1 Single Receipt / Transfer Confirmation Image ---
        if attach_kind == "image":
            fname, content_type, raw_bytes = buffered_files[0]
            await _emit(
                "reading",
                25,
                "Đang đọc hóa đơn...",
                "Reading receipt...",
                "レシートを読み取り中...",
                {"filename": fname},
            )
            try:
                batch, llm_res = await extractor.extract_from_receipt_photo(
                    image_bytes=raw_bytes,
                    mime_type=content_type or "image/jpeg",
                    source_hint=clean_caption or fname,
                    reference_now=datetime.now(UTC),
                    user_timezone=tz_name,
                    base_currency=base_ccy,
                )
            finally:
                del raw_bytes
                buffered_files.clear()

            clean_fname = privacy.process_text(
                fname, context_label="attachment_name"
            ).sanitized_body_text.strip()
            user_msg_text = (
                f"[Hóa đơn: {clean_fname}]" + (f" {clean_caption}" if clean_caption else "")
                if eff_locale == "vi"
                else f"[Receipt: {clean_fname}]" + (f" {clean_caption}" if clean_caption else "")
            )

            is_non_financial = (
                (not batch.is_financial_document)
                or (not batch.items)
                or ((batch.extraction_notes or "").strip().lower() == "non_financial")
            )
            if is_non_financial:
                answer = (
                    "Ảnh này có vẻ không phải hóa đơn hoặc xác nhận chuyển khoản đơn lẻ, nên mình "
                    "chưa ghi vào sổ. "
                    "Bạn hãy gửi 1 ảnh hóa đơn rõ nét, hoặc đính kèm tệp sao kê CSV/PDF nhé."
                    if eff_locale == "vi"
                    else (
                        "この画像はレシートや振込明細ではないようです。1枚のレシート画像かCSV/PDF明細をお送りください。"
                        if eff_locale == "ja"
                        else (
                            "This image doesn't look like a single financial receipt or transfer "
                            "confirmation, so nothing was logged. Please attach a clear single "
                            "receipt photo or a CSV/PDF statement."
                        )
                    )
                )
                resp = AgentChatResponse(
                    thread_id=resolved_thread_id,
                    answer=answer,
                    intent="clarify",
                    tool_badge="guidance",
                    tool_name="attachment_receipt_non_financial",
                    base_currency=base_ccy,
                    data={"doc_kind": "non_financial", "filename": clean_fname},
                    action_proposal=None,
                    execution_path=[
                        "attachment_propose",
                        "receipt_vision",
                        "non_financial_rejected",
                    ],
                    trace_id=llm_res.trace_id or trace_id,
                )
                await _persist_turn(
                    db,
                    user_id=user_id,
                    thread_id=resolved_thread_id,
                    raw_question=user_msg_text,
                    response=resp,
                )
                return resp

            await _emit(
                "staging",
                85,
                "Đang chuẩn bị thẻ xác nhận...",
                "Preparing confirmation card...",
                "確認カードを作成中...",
            )
            item = batch.items[0]
            eff_tx_type: Literal["expense", "income", "transfer", "refund"] = (
                item.tx_type
                if item.tx_type in ("expense", "income", "transfer", "refund")
                else "expense"
            )
            intent_payload = ActionIntentPayload(
                action_type="log_transaction",
                amount=item.amount,
                currency=item.currency,
                merchant=item.merchant_normalized or item.merchant,
                tx_type=eff_tx_type,
                category_slug=item.category_hint,
                occurred_at=item.occurred_at.isoformat(),
                account_name=item.account_hint,
                note=clean_caption or item.note,
                source_channel="receipt_photo",
            )
            outcome = await actions.prepare_proposal(
                user_id=user_id,
                thread_id=resolved_thread_id,
                intent=intent_payload,
                as_of_date=eff_as_of,
                locale=eff_locale,
            )
            if outcome.proposal is None:
                answer = outcome.clarifying_question or (
                    "Mình chưa đọc rõ số tiền trên hóa đơn. Bạn gửi ảnh rõ hơn hoặc nhắn số tiền "
                    "giúp mình nhé."
                    if eff_locale == "vi"
                    else (
                        "I couldn't read the exact amount on this receipt. Please try a clearer "
                        "photo or type the amount."
                    )
                )
                resp = AgentChatResponse(
                    thread_id=resolved_thread_id,
                    answer=answer,
                    intent="clarify",
                    tool_badge="guidance",
                    tool_name="attachment_receipt_clarify",
                    base_currency=base_ccy,
                    action_proposal=None,
                    execution_path=["attachment_propose", "receipt_vision", "clarify"],
                    trace_id=llm_res.trace_id or trace_id,
                )
            else:
                p = outcome.proposal.preview
                amt_str = format_money_prose(
                    str(p.get("amount_original", item.amount)),
                    str(p.get("currency_original", item.currency)),
                )
                merch_str = str(p.get("merchant") or item.merchant)
                answer = (
                    f"Mình đã đọc hóa đơn {merch_str} ({amt_str}). "
                    "Kiểm tra lại thông tin và bấm Xác nhận bên dưới để lưu vào sổ nhé."
                    if eff_locale == "vi"
                    else (
                        f"{merch_str}（{amt_str}）のレシートを読み取りました。下のカードを確認して確定してください。"
                        if eff_locale == "ja"
                        else (
                            f"I read your receipt from {merch_str} ({amt_str}). Review the details "
                            "below and tap Confirm to save it."
                        )
                    )
                )
                resp = AgentChatResponse(
                    thread_id=resolved_thread_id,
                    answer=answer,
                    intent="propose_action",
                    tool_badge="action_proposal",
                    tool_name="log_transaction",
                    base_currency=base_ccy,
                    data={"source_channel": "receipt_photo", "filename": clean_fname},
                    action_proposal=outcome.proposal,
                    execution_path=["attachment_propose", "receipt_vision", "propose_action"],
                    trace_id=llm_res.trace_id or trace_id,
                )

            await _persist_turn(
                db,
                user_id=user_id,
                thread_id=resolved_thread_id,
                raw_question=user_msg_text,
                response=resp,
            )
            return resp

        # --- Branch 2: 1-3 CSV / Excel / PDF Bank or E-Wallet Statement Files ---
        intake = UniversalIntakeRouter(gateway, privacy)
        all_items: list[ExtractedTransactionItem] = []
        filenames: list[str] = []
        total_skipped_points = 0
        eff_tier: Literal["template", "llm"] = "template"
        eff_privacy_mode: str = "local_scrubbed_only"
        all_provenance: list[dict[str, Any]] = []
        reconciliations: list[dict[str, Any]] = []
        total_extract_cost = Decimal("0.000000")
        merged_extract_latency: dict[str, int] = {}
        password_needed_filename: str | None = None
        password_was_wrong = False

        files_total = len(buffered_files)
        for f_idx, (fname, mime_full, raw_bytes) in enumerate(buffered_files, start=1):
            await _emit(
                "reading",
                10,
                f"Đang đọc tệp {f_idx}/{files_total}...",
                f"Reading file {f_idx}/{files_total}...",
                f"ファイル {f_idx}/{files_total} を読み込み中...",
                {"file_index": f_idx, "files_total": files_total},
            )
            try:
                async with db.tenant_session(user_id) as schema_sess:
                    doc_res = await intake.extract_statement(
                        file_bytes=raw_bytes,
                        filename=fname,
                        mime_type=mime_full or None,
                        pdf_password=pdf_password,
                        db_session=schema_sess,
                        on_progress=on_progress,
                    )
            finally:
                # Zero raw-file retention
                del raw_bytes

            clean_fn = (
                privacy.process_text(
                    fname, context_label="attachment_name"
                ).sanitized_body_text.strip()
                or "statement.csv"
            )
            filenames.append(clean_fn)

            if doc_res.requires_password:
                password_needed_filename = clean_fn
                password_was_wrong = doc_res.password_error
                break

            all_items.extend(doc_res.batch.items)
            total_skipped_points += int(doc_res.skipped_points_rows)
            if doc_res.extraction_tier == "llm":
                eff_tier = "llm"
            if doc_res.privacy_mode == "visual_redacted_zdr":
                eff_privacy_mode = "visual_redacted_zdr"
            all_provenance.extend(doc_res.page_provenance)
            reconciliations.append(doc_res.reconciliation.model_dump(mode="json"))
            total_extract_cost += doc_res.total_cost_usd
            for k_ms, v_ms in (doc_res.latency_breakdown_ms or {}).items():
                merged_extract_latency[k_ms] = merged_extract_latency.get(k_ms, 0) + int(v_ms)

        # Discard raw file buffers immediately after extraction
        buffered_files.clear()
        pdf_password = None

        files_label = ", ".join(filenames)
        user_msg_text = (
            f"[Sao kê: {files_label}]" + (f" {clean_caption}" if clean_caption else "")
            if eff_locale == "vi"
            else f"[Statement: {files_label}]" + (f" {clean_caption}" if clean_caption else "")
        )

        if password_needed_filename is not None:
            answer = (
                (
                    f"Mật khẩu cho tệp PDF '{password_needed_filename}' chưa đúng. "
                    "Bạn nhập lại mật khẩu mở tệp (AnFlow chỉ mở tạm trong RAM và không bao giờ "
                    "lưu mật khẩu) nhé."
                    if password_was_wrong
                    else f"Tệp PDF '{password_needed_filename}' đang được bảo vệ bằng mật khẩu. "
                    "Bạn nhập mật khẩu bên dưới để AnFlow mở đọc tạm trong RAM nhé (không lưu mật "
                    "khẩu hay tệp gốc)."
                )
                if eff_locale == "vi"
                else (
                    f"The password for '{password_needed_filename}' was incorrect. Please try "
                    "again (unlocked in RAM only, never stored)."
                    if password_was_wrong
                    else (
                        f"'{password_needed_filename}' is password-protected. Enter the password "
                        "below to unlock it in RAM (never stored)."
                    )
                )
            )
            resp = AgentChatResponse(
                thread_id=resolved_thread_id,
                answer=answer,
                intent="clarify",
                tool_badge="guidance",
                tool_name="attachment_pdf_password_required",
                base_currency=base_ccy,
                data={
                    "requires_pdf_password": True,
                    "password_error": password_was_wrong,
                    "filename": password_needed_filename,
                },
                action_proposal=None,
                execution_path=["attachment_propose", "pdf_password_required"],
                trace_id=trace_id,
            )
            await _persist_turn(
                db,
                user_id=user_id,
                thread_id=resolved_thread_id,
                raw_question=user_msg_text,
                response=resp,
            )
            return resp

        # Pick worst-case reconciliation gate across uploaded files (red > amber > green)
        gate_rank = {"green": 0, "amber": 1, "red": 2}
        primary_rec = (
            max(reconciliations, key=lambda r: gate_rank.get(str(r.get("gate", "green")), 0))
            if reconciliations
            else None
        )

        if all_items and primary_rec is not None and primary_rec.get("gate") == "red":
            answer = (
                "Sao kê vừa gửi có nhiều dòng bị lệch đối soát số dư nghiêm trọng nên mình tạm "
                "dừng nạp "
                "để tránh làm sai lệch sổ chi tiêu. Bạn hãy xuất tệp CSV/Excel từ ứng dụng ngân "
                "hàng hoặc gửi bản PDF rõ nét hơn nhé."
                if eff_locale == "vi"
                else (
                    "This statement failed balance integrity verification across too many rows, so "
                    "import was paused to protect your ledger. Please export as CSV/Excel or "
                    "attach a clearer PDF."
                )
            )
            resp = AgentChatResponse(
                thread_id=resolved_thread_id,
                answer=answer,
                intent="clarify",
                tool_badge="guidance",
                tool_name="attachment_statement_red_gate",
                base_currency=base_ccy,
                data={
                    "filenames": filenames,
                    "reconciliation": primary_rec,
                    "privacy_mode": eff_privacy_mode,
                },
                action_proposal=None,
                execution_path=["attachment_propose", "statement_verify", "red_gate_blocked"],
                trace_id=trace_id,
            )
            await _persist_turn(
                db,
                user_id=user_id,
                thread_id=resolved_thread_id,
                raw_question=user_msg_text,
                response=resp,
            )
            return resp

        if not all_items:
            answer = (
                "Mình chưa tìm thấy giao dịch chi tiêu hợp lệ nào trong tệp sao kê vừa gửi. "
                "Bạn kiểm tra lại tệp CSV/Excel/PDF xuất từ ứng dụng ngân hàng/ví nhé."
                if eff_locale == "vi"
                else (
                    "I couldn't find readable transactions in the attached statement file(s). "
                    "Please double-check your exported CSV/Excel/PDF."
                )
            )
            resp = AgentChatResponse(
                thread_id=resolved_thread_id,
                answer=answer,
                intent="clarify",
                tool_badge="guidance",
                tool_name="attachment_statement_empty",
                base_currency=base_ccy,
                data={"filenames": filenames, "skipped_points_count": total_skipped_points},
                action_proposal=None,
                execution_path=["attachment_propose", "statement_parse", "empty"],
                trace_id=trace_id,
            )
            await _persist_turn(
                db,
                user_id=user_id,
                thread_id=resolved_thread_id,
                raw_question=user_msg_text,
                response=resp,
            )
            return resp

        await _emit(
            "resolving",
            70,
            f"Đang phân loại {len(all_items)} giao dịch và lọc tính trùng...",
            f"Classifying {len(all_items)} transactions and filtering duplicates...",
            f"{len(all_items)}件の取引を分類・重複チェック中...",
            {"rows_total": len(all_items)},
        )

        proposal = await actions.prepare_statement_import_proposal(
            user_id=user_id,
            thread_id=resolved_thread_id,
            items=all_items,
            filenames=filenames,
            skipped_points_count=total_skipped_points,
            extraction_tier=eff_tier,
            reconciliation=primary_rec,
            privacy_mode=eff_privacy_mode,
            page_provenance=all_provenance,
            extraction_cost_usd=total_extract_cost,
            extraction_latency_ms=merged_extract_latency,
            as_of_date=eff_as_of,
            locale=eff_locale,
            on_progress=on_progress,
        )
        prev = proposal.preview
        exp_cnt = int(prev.get("true_expense_count", 0))
        exp_total_str = format_money_prose(str(prev.get("true_expense_total_base", "0")), base_ccy)
        filt_cnt = int(prev.get("filtered_non_expense_count", 0))

        answer = (
            f"Mình đã đọc xong {len(filenames)} tệp sao kê: {exp_cnt} giao dịch chi tiêu thật "
            f"({exp_total_str}) và tự lọc {filt_cnt} dòng nạp ví / chuyển nội bộ / điểm thưởng. "
            "Kiểm tra nhanh và bấm Xác nhận nạp để lưu vào sổ nhé."
            if eff_locale == "vi"
            else (
                f"{len(filenames)}件の明細を読み取りました：実支出 {exp_cnt}件（{exp_total_str}）、"
                f"チャージ・振替・ポイント {filt_cnt}件を除外済み。"
                "内容を確認してインポートを確定してください。"
                if eff_locale == "ja"
                else f"Parsed {len(filenames)} statement file{'s' if len(filenames) != 1 else ''}: "
                f"{exp_cnt} real expense{'s' if exp_cnt != 1 else ''} ({exp_total_str}) and "
                "filtered "
                f"{filt_cnt} non-expense rows (top-ups, transfers, points). Review and tap Confirm "
                "import."
            )
        )
        resp = AgentChatResponse(
            thread_id=resolved_thread_id,
            answer=answer,
            intent="propose_action",
            tool_badge="action_proposal",
            tool_name="import_statement",
            base_currency=base_ccy,
            data={
                "filenames": filenames,
                "true_expense_count": exp_cnt,
                "true_expense_total_base": str(prev.get("true_expense_total_base", "0")),
                "filtered_non_expense_count": filt_cnt,
            },
            action_proposal=proposal,
            execution_path=["attachment_propose", "statement_parse", "propose_import_statement"],
            trace_id=trace_id,
        )
        await _persist_turn(
            db,
            user_id=user_id,
            thread_id=resolved_thread_id,
            raw_question=user_msg_text,
            response=resp,
        )
        return resp
    finally:
        buffered_files.clear()
        pdf_password = None


@router.post("/attachments/propose", response_model=AgentChatResponse)
async def propose_from_chat_attachments(
    files: Annotated[list[UploadFile] | None, File()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    thread_id: Annotated[uuid.UUID | None, Form()] = None,
    caption: Annotated[str | None, Form()] = None,
    locale: Annotated[Literal["vi", "en", "ja"] | None, Form()] = None,
    as_of_date: Annotated[date | None, Form()] = None,
    pdf_password: Annotated[str | None, Form()] = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
    actions: CopilotActionService = Depends(get_action_service),  # noqa: B008
) -> AgentChatResponse:
    """Propose-then-Confirm ingestion for 1 receipt image OR 1-3 CSV/XLSX/PDF statements in chat."""
    attach_kind, buffered_files = await _read_and_validate_uploads(files=files, file=file)
    return await _execute_attachment_propose(
        attach_kind=attach_kind,
        buffered_files=buffered_files,
        thread_id=thread_id,
        caption=caption,
        locale=locale,
        as_of_date=as_of_date,
        pdf_password=pdf_password,
        user_id=user_id,
        db=db,
        gateway=gateway,
        actions=actions,
    )


@router.post("/attachments/propose/stream")
async def propose_from_chat_attachments_stream(
    files: Annotated[list[UploadFile] | None, File()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    thread_id: Annotated[uuid.UUID | None, Form()] = None,
    caption: Annotated[str | None, Form()] = None,
    locale: Annotated[Literal["vi", "en", "ja"] | None, Form()] = None,
    as_of_date: Annotated[date | None, Form()] = None,
    pdf_password: Annotated[str | None, Form()] = None,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
    actions: CopilotActionService = Depends(get_action_service),  # noqa: B008
) -> StreamingResponse:
    """Stream real-time progress events & final Propose-then-Confirm response via SSE.

    Designed for large multi-page PDFs (20-40 pages) and 500-2,000 row statements so clients
    receive live stage updates without HTTP timeouts while preserving Zero Raw-File Retention.
    """
    attach_kind, buffered_files = await _read_and_validate_uploads(files=files, file=file)

    async def _event_stream() -> AsyncIterator[str]:
        nonlocal pdf_password
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def _push_progress(evt: dict[str, Any]) -> None:
            await queue.put(evt)

        async def _worker() -> None:
            try:
                resp = await _execute_attachment_propose(
                    attach_kind=attach_kind,
                    buffered_files=buffered_files,
                    thread_id=thread_id,
                    caption=caption,
                    locale=locale,
                    as_of_date=as_of_date,
                    pdf_password=pdf_password,
                    user_id=user_id,
                    db=db,
                    gateway=gateway,
                    actions=actions,
                    on_progress=_push_progress,
                )
                await queue.put(
                    {
                        "event": "final",
                        "response": resp.model_dump(mode="json"),
                    }
                )
            except HTTPException as exc:
                await queue.put(
                    {
                        "event": "error",
                        "status_code": exc.status_code,
                        "detail": str(exc.detail),
                    }
                )
            except Exception:
                await queue.put(
                    {
                        "event": "error",
                        "status_code": 500,
                        "detail": "Không thể xử lý tệp đính kèm lúc này. Vui lòng thử lại nhé.",
                    }
                )
            finally:
                await queue.put(None)

        task = asyncio.create_task(_worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                ev_type = str(item.get("event", "progress"))
                yield f"event: {ev_type}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()
            buffered_files.clear()
            pdf_password = None

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/actions/{proposal_id}/confirm", response_model=ActionConfirmResponse)
async def confirm_action_proposal(
    proposal_id: uuid.UUID,
    payload: ActionConfirmRequest | None = Body(default=None),  # noqa: B008
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    actions: CopilotActionService = Depends(get_action_service),  # noqa: B008
) -> ActionConfirmResponse:
    """Confirm and execute a server-persisted HITL Action Proposal (idempotent + RLS + TTL)."""
    try:
        return await actions.confirm_proposal(
            user_id=user_id,
            proposal_id=proposal_id,
            category_overrides=payload.category_overrides if payload else None,
            role_overrides=payload.role_overrides if payload else None,
            excluded_row_refs=payload.excluded_row_refs if payload else None,
        )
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
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "Transcribe the user's spoken personal-finance question or command accurately "
                "into clean Vietnamese, English, or Japanese (preserving JPY/VND/man/triệu "
                "numbers). "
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
