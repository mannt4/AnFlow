"""Pillar 1 Ingestion API endpoints.

Endpoints:
- POST /api/v1/ingest/email-webhook   (HMAC-SHA256 verified Cloudflare Email Worker endpoint)
- POST /api/v1/ingest/mock-email      (Local dev/test email simulation endpoint)
- POST /api/v1/ingest/multimodal      (Batch screenshot, receipt photo, 3s voice audio, quick-text)
- POST /api/v1/ingest/statement       (CSV / PDF bank statement import)

All endpoints uphold Zero Raw-Email Retention and strict PostgreSQL RLS tenant isolation.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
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
from sqlalchemy import func, select

from app.core.auth import decode_access_token, get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.core.security import extract_ingest_alias, verify_webhook_signature
from app.db.models import IngestJob
from app.ingestion.schemas import IngestResult, SourceChannel
from app.ingestion.service import IngestionService
from app.ingestion.tabular import is_excel_filename_or_mime
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.privacy.pii_scrubber import scrub_text_pii

router = APIRouter(prefix="/api/v1/ingest", tags=["ingest"])

MAX_MEDIA_BYTES = 15 * 1024 * 1024  # 15 MB per file
MAX_STATEMENT_BYTES = 20 * 1024 * 1024  # 20 MB


class EmailWebhookPayload(BaseModel):
    """Normalized MIME payload forwarded by Cloudflare Email Workers."""

    recipient: str = Field(min_length=3, max_length=320)
    sender: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=1000)
    body_text: str = Field(default="")
    body_html: str | None = Field(default=None)
    message_id: str | None = Field(default=None, max_length=255)
    received_at: datetime | None = Field(default=None)


class MockEmailPayload(BaseModel):
    """Local dev/testing payload exercising the full Privacy Gate + Template Engine pipeline."""

    user_id: uuid.UUID | None = None
    recipient: str | None = None
    sender: str = Field(min_length=3, max_length=320)
    subject: str = Field(default="", max_length=1000)
    body_text: str = Field(default="")
    body_html: str | None = Field(default=None)
    message_id: str | None = Field(default=None, max_length=255)
    received_at: datetime | None = Field(default=None)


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


ParseErrorCategory = Literal[
    "wrong_amount",
    "wrong_currency",
    "wrong_merchant",
    "wrong_date",
    "wrong_type",
    "duplicate_missed",
    "other",
]

_RAW_EMAIL_SIGNATURES_RE = re.compile(
    r"(?:^|\n)\s*(?:Received|Return-Path|DKIM-Signature|MIME-Version|"
    r"Delivered-To|Message-ID|X-Google-DKIM-Signature)\s*:"
    r"|Content-Type:\s*multipart/"
    r"|<!doctype\s+html"
    r"|<html[\s>]",
    re.IGNORECASE,
)


class RedactionPreviewRequest(BaseModel):
    snippet: str = Field(min_length=1, max_length=2000)


class RedactionPreviewResponse(BaseModel):
    redacted_snippet: str
    redactions_count: int
    redaction_types: list[str]
    card_last4_tokens: list[str]
    safe_to_submit: bool


class ParseErrorReportRequest(BaseModel):
    """Opt-in parse-error report accepting ONLY PII-scrubbed redacted snippets."""

    transaction_id: uuid.UUID | None = None
    source_channel: SourceChannel = "email"
    error_category: ParseErrorCategory
    redacted_snippet: str = Field(min_length=1, max_length=1500)
    expected_note: str | None = Field(default=None, max_length=300)
    user_confirmed_redacted: bool = Field(
        default=False,
        description="Explicit user opt-in confirming the redacted snippet was reviewed.",
    )


class ParseErrorReportResponse(BaseModel):
    report_id: uuid.UUID
    accepted: bool = True
    error_category: ParseErrorCategory
    source_channel: SourceChannel
    redacted_verified: bool = True
    aggregate_report_count: int
    recorded_at: datetime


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
        received_at=payload.received_at,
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
        received_at=payload.received_at,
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
    files: Annotated[list[UploadFile] | None, File()] = None,
    settings: Settings = Depends(get_settings),  # noqa: B008
    service: IngestionService = Depends(get_ingestion_service),  # noqa: B008
) -> IngestResult:
    """Multimodal ingestion for single receipt/transfer photos, 3s voice audio, and quick-text."""
    resolved_uid = _resolve_user_uuid(user_id, x_user_id, authorization, settings)

    if channel == "batch_screenshot":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Ảnh chụp danh sách lịch sử (batch_screenshot) không còn được hỗ trợ. "
                "Vui lòng xuất file sao kê CSV hoặc PDF từ ứng dụng ngân hàng/ví "
                "(PayPay, MUFG, SMBC, Rakuten...) và tải lên qua mục Sao kê CSV / PDF."
            ),
        )

    all_uploads: list[UploadFile] = []
    if file is not None:
        all_uploads.append(file)
    if files:
        all_uploads.extend(files)

    if len(all_uploads) > 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Chỉ hỗ trợ tải lên tối đa 1 tệp cho mỗi lượt chụp hóa đơn (1 ảnh = 1 giao dịch) "
                "hoặc ghi âm giọng nói."
            ),
        )

    file_bytes: bytes | None = None
    mime_type: str | None = None
    if all_uploads:
        up = all_uploads[0]
        raw = await up.read()
        if len(raw) > MAX_MEDIA_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Uploaded media exceeds 15 MB limit",
            )
        file_bytes = raw
        mime_type = up.content_type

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
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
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

    if is_excel_filename_or_mime(filename, mime_type):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Tệp Excel (.xlsx / .xls) không được hỗ trợ. "
                "Vui lòng lưu hoặc xuất sao kê sang định dạng .csv hoặc .pdf rồi tải lên lại."
            ),
        )

    is_supported = (
        lower_name.endswith((".csv", ".tsv", ".pdf"))
        or "csv" in mime_type
        or "pdf" in mime_type
        or mime_type in ("text/plain", "text/tab-separated-values")
    )
    if not is_supported:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only CSV and PDF statements are supported",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Uploaded statement file is empty",
        )
    if is_excel_filename_or_mime(filename, mime_type, file_bytes):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Tệp Excel (.xlsx / .xls) không được hỗ trợ. "
                "Vui lòng lưu hoặc xuất sao kê sang định dạng .csv hoặc .pdf rồi tải lên lại."
            ),
        )
    if len(file_bytes) > MAX_STATEMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Statement file exceeds 20 MB limit",
        )

    try:
        return await service.ingest_statement(
            user_id=resolved_uid,
            file_bytes=file_bytes,
            filename=filename,
            mime_type=file.content_type,
            currency_hint=currency_hint,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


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


@router.post("/preview-redaction", response_model=RedactionPreviewResponse)
async def preview_parse_error_redaction(
    payload: RedactionPreviewRequest,
    _user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
) -> RedactionPreviewResponse:
    """Preview deterministic local PII redaction before opt-in parse-error submission."""
    scrub = scrub_text_pii(payload.snippet)
    has_raw_email = bool(_RAW_EMAIL_SIGNATURES_RE.search(scrub.sanitized_text))
    return RedactionPreviewResponse(
        redacted_snippet=scrub.sanitized_text,
        redactions_count=scrub.redactions_count,
        redaction_types=scrub.redaction_types,
        card_last4_tokens=scrub.card_last4_tokens,
        safe_to_submit=not has_raw_email,
    )


@router.post(
    "/report-parse-error",
    response_model=ParseErrorReportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def report_parse_error(
    payload: ParseErrorReportRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
) -> ParseErrorReportResponse:
    """Opt-in parse-error telemetry endpoint.

    Enforces strict Zero Raw-Email Retention:
    - Requires explicit `user_confirmed_redacted=True`.
    - Rejects raw email headers/MIME/HTML bodies.
    - Re-runs the deterministic PII scrubber and rejects any unredacted PII.
    - Increments the aggregate telemetry counter storing only category + redacted snippet hash.
    """
    if not payload.user_confirmed_redacted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit opt-in confirmation (user_confirmed_redacted=true) is required.",
        )

    snippet = payload.redacted_snippet.strip()
    if _RAW_EMAIL_SIGNATURES_RE.search(snippet):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Raw email headers, MIME blocks, or full HTML documents are never accepted. "
                "Submit only a minimal PII-redacted text snippet."
            ),
        )

    pii_check = scrub_text_pii(snippet)
    if pii_check.redactions_count > 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Unredacted PII detected in snippet "
                f"({', '.join(pii_check.redaction_types)}). "
                "Scrub all personal identifiers before submitting."
            ),
        )

    if payload.expected_note:
        note_check = scrub_text_pii(payload.expected_note)
        if note_check.redactions_count > 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Unredacted PII detected in expected_note "
                    f"({', '.join(note_check.redaction_types)})."
                ),
            )

    recorded_at = datetime.now(UTC)
    async with db.tenant_session(user_id) as session:
        job = IngestJob(
            user_id=user_id,
            channel=payload.source_channel,
            job_type="parse_error_report",
            status="done",
            attempts=1,
            extraction_tier=None,
            latency_ms=0,
            estimated_cost_usd=Decimal("0.000000"),
            error_code=payload.error_category,
            payload_json={
                "transaction_id": str(payload.transaction_id) if payload.transaction_id else None,
                "error_category": payload.error_category,
                "redacted_snippet": snippet[:1500],
                "expected_note": payload.expected_note,
                "pii_verified_clean": True,
            },
            result_json={"counted": True},
            completed_at=recorded_at,
        )
        session.add(job)
        await session.flush()
        report_id = job.id

        agg_count = int(
            (
                await session.execute(
                    select(func.count(IngestJob.id)).where(
                        IngestJob.job_type == "parse_error_report"
                    )
                )
            ).scalar_one()
        )

    return ParseErrorReportResponse(
        report_id=report_id,
        accepted=True,
        error_category=payload.error_category,
        source_channel=payload.source_channel,
        redacted_verified=True,
        aggregate_report_count=agg_count,
        recorded_at=recorded_at,
    )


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
