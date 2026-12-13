"""Pillar 1 Ingestion API endpoints.

Endpoints:
- POST /api/v1/ingest/email-webhook   (HMAC-SHA256 verified Cloudflare Email Worker endpoint)
- POST /api/v1/ingest/mock-email      (Local dev/test email simulation endpoint)
- POST /api/v1/ingest/multimodal      (Batch screenshot, receipt photo, 3s voice audio, quick-text)
- POST /api/v1/ingest/statement       (CSV / PDF bank statement import)

All endpoints uphold Zero Raw-Email Retention and strict PostgreSQL RLS tenant isolation.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.auth import decode_access_token, get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.security import extract_ingest_alias, verify_webhook_signature
from app.db.models import IngestJob
from app.ingestion.schemas import IngestResult
from app.ingestion.service import IngestionService
from app.llm.gateway import LLMGateway, get_llm_gateway

router = APIRouter(prefix="/api/v1/ingest", tags=["ingest"])

MAX_MEDIA_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_STATEMENT_BYTES = 20 * 1024 * 1024  # 20 MB


class EmailWebhookPayload(BaseModel):
    """Normalized MIME payload forwarded by Cloudflare Email Workers."""

    recipient: str = Field(min_length=3, max_length=320)
    sender: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=1000)
    body_text: str = Field(default="")
    body_html: str | None = Field(default=None)
    message_id: str | None = Field(default=None, max_length=255)


class MockEmailPayload(BaseModel):
    """Local dev/testing payload exercising the full Privacy Gate + Template Engine pipeline."""

    user_id: uuid.UUID | None = None
    recipient: str | None = None
    sender: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=1000)
    body_text: str = Field(default="")
    body_html: str | None = Field(default=None)
    message_id: str | None = Field(default=None, max_length=255)


def get_ingestion_service(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> IngestionService:
    """FastAPI dependency returning an `IngestionService` wired to shared DB & LLM gateway."""
    return IngestionService(db=db, gateway=gateway, settings=settings)


class IngestJobSummary(BaseModel):
    id: uuid.UUID
    channel: str
    job_type: str
    status: str
    attempts: int
    extraction_tier: str | None = None
    latency_ms: int | None = None
    estimated_cost_usd: Decimal
    error_code: str | None = None
    result_json: dict[str, Any] | None = None
    created_at: datetime
    completed_at: datetime | None = None


@router.post("/email-webhook", response_model=IngestResult)
async def ingest_email_webhook(
    request: Request,
    x_anflow_signature: Annotated[str | None, Header(alias="X-AnFlow-Signature")] = None,
    x_anflow_timestamp: Annotated[str | None, Header(alias="X-AnFlow-Timestamp")] = None,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> IngestResult:
    """HMAC-SHA256 verified inbound email webhook for Cloudflare Email Workers."""
    raw_body = await request.body()
    valid, reason = verify_webhook_signature(
        secret=settings.webhook_hmac_secret,
        timestamp=x_anflow_timestamp,
        signature=x_anflow_signature,
        raw_body=raw_body,
        max_skew_seconds=settings.webhook_max_skew_seconds,
    )
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Webhook authentication failed: {reason}",
        )

    try:
        payload = EmailWebhookPayload.model_validate_json(raw_body)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid webhook payload: {exc}",
        ) from exc

    alias_token = extract_ingest_alias(payload.recipient)
    if not alias_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing or malformed recipient alias",
        )

    user_id = await db.resolve_user_id_by_ingest_alias(alias_token)
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown ingest recipient alias",
        )

    return await service.ingest_email(
        user_id=user_id,
        sender=payload.sender,
        subject=payload.subject,
        body_text=payload.body_text,
        body_html=payload.body_html,
        message_id=payload.message_id,
    )


@router.post("/mock-email", response_model=IngestResult)
async def ingest_mock_email(
    payload: MockEmailPayload,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> IngestResult:
    """Local/dev endpoint to simulate inbound bank/receipt emails without HMAC setup."""
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Mock email ingestion is disabled in production",
        )

    target_user_id = payload.user_id
    if target_user_id is None and payload.recipient:
        alias = extract_ingest_alias(payload.recipient)
        if alias:
            target_user_id = await db.resolve_user_id_by_ingest_alias(alias)

    if target_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either a valid user_id or a registered recipient alias",
        )

    return await service.ingest_email(
        user_id=target_user_id,
        sender=payload.sender,
        subject=payload.subject,
        body_text=payload.body_text,
        body_html=payload.body_html,
        message_id=payload.message_id,
    )


@router.post("/multimodal", response_model=IngestResult)
async def ingest_multimodal(
    channel: Annotated[
        Literal["batch_screenshot", "receipt_photo", "voice", "quick_text"],
        Form(),
    ],
    user_id: Annotated[uuid.UUID | None, Form()] = None,
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    text: Annotated[str | None, Form()] = None,
    source_hint: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    settings: Settings = Depends(get_settings),  # noqa: B008
    service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> IngestResult:
    """Multimodal ingestion for batch screenshots, receipts, 3s voice audio, and quick-text."""
    resolved_uid = _resolve_user_uuid(user_id, x_user_id, authorization, settings)

    file_bytes: bytes | None = None
    mime_type: str | None = None
    if file is not None:
        file_bytes = await file.read()
        if len(file_bytes) > MAX_MEDIA_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Uploaded media exceeds 15 MB limit",
            )
        mime_type = file.content_type

    try:
        return await service.ingest_multimodal(
            user_id=resolved_uid,
            channel=channel,
            file_bytes=file_bytes,
            mime_type=mime_type,
            raw_text=text,
            source_hint=source_hint,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post("/statement", response_model=IngestResult)
async def ingest_statement(
    file: Annotated[UploadFile, File()],
    user_id: Annotated[uuid.UUID | None, Form()] = None,
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    currency_hint: Annotated[str | None, Form()] = None,
    settings: Settings = Depends(get_settings),  # noqa: B008
    service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> IngestResult:
    """Import CSV or PDF bank statement with PII scrubbing, chunking, and idempotent dedup."""
    resolved_uid = _resolve_user_uuid(user_id, x_user_id, authorization, settings)
    filename = file.filename or "statement.csv"
    lower_name = filename.lower()
    mime_type = (file.content_type or "").lower()

    is_supported = (
        lower_name.endswith((".csv", ".pdf"))
        or "csv" in mime_type
        or "pdf" in mime_type
        or mime_type == "text/plain"
    )
    if not is_supported:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only CSV and PDF statements are supported",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded statement file is empty",
        )
    if len(file_bytes) > MAX_STATEMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Statement file exceeds 20 MB limit",
        )

    return await service.ingest_statement(
        user_id=resolved_uid,
        file_bytes=file_bytes,
        filename=filename,
        mime_type=file.content_type,
        currency_hint=currency_hint,
    )


@router.get("/jobs", response_model=list[IngestJobSummary])
async def list_ingest_jobs(
    limit: int = Query(default=30, ge=1, le=200),
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> list[IngestJobSummary]:
    """List recent ingestion & async background jobs for the authenticated user."""
    async with db.readonly_tenant_session(user_id) as session:
        rows = (
            (
                await session.execute(
                    select(IngestJob).order_by(IngestJob.created_at.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            IngestJobSummary(
                id=j.id,
                channel=j.channel,
                job_type=j.job_type,
                status=j.status,
                attempts=j.attempts,
                extraction_tier=j.extraction_tier,
                latency_ms=j.latency_ms,
                estimated_cost_usd=j.estimated_cost_usd,
                error_code=j.error_code,
                result_json=j.result_json,
                created_at=j.created_at,
                completed_at=j.completed_at,
            )
            for j in rows
        ]


def _resolve_user_uuid(
    form_uid: uuid.UUID | None,
    header_uid: str | None,
    authorization: str | None,
    settings: Settings,
) -> uuid.UUID:
    if authorization:
        scheme, _, token = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            claims = decode_access_token(token.strip(), settings=settings)
            return uuid.UUID(claims.sub)
    if form_uid is not None:
        return form_uid
    if header_uid:
        try:
            return uuid.UUID(header_uid.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid X-User-Id UUID header",
            ) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Authorization Bearer token, user_id form field, or X-User-Id header is required",
    )
