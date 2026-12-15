"""Unified Universal Document Intake Router (ADR-001 Stage 0).

Single source of truth for classifying & extracting every supported AnFlow statement format:
- Tabular (`CSV`, `TSV`, `XLSX`, `XLS`, delimited paste) -> `$0` Tabular Engine + Decimal Verifier
- PDF (Normal + In-RAM Password Unlock) -> `PdfStatementEngine` (Probe + Visual PII + Auto-Heal)
- Free-form Copy-Paste (`TXT`) -> Tier 0 Scrubbed Text Chunks + Decimal Verifier
- Single Receipt / Transfer Image (`JPG/PNG/WebP/HEIC/GIF`) -> Classified separately as `image`
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.multimodal import (
    MultimodalExtractor,
    _has_meaningful_statement_text,
    looks_like_delimited_table,
)
from app.ingestion.pdf_engine import PdfStatementEngine, ProgressCallback
from app.ingestion.schemas import (
    DocumentExtractionResult,
    ExtractedTransactionBatch,
    ReconciliationReport,
)
from app.ingestion.tabular import (
    decode_tabular_bytes,
    has_corrupted_binary_payload,
    is_excel_filename_or_mime,
    parse_tabular_statement,
)
from app.ingestion.verifier import verify_statement_extraction
from app.llm.gateway import LLMGateway
from app.llm.types import BYOKConfig
from app.privacy.gate import PrivacyGate

AttachmentKind = Literal["image", "statement", "unsupported"]

IMAGE_EXTENSIONS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif")
STATEMENT_EXTENSIONS: tuple[str, ...] = (".csv", ".tsv", ".xlsx", ".xls", ".pdf", ".txt")


def classify_attachment_kind(
    filename: str,
    content_type: str | None = None,
    file_bytes: bytes | None = None,
) -> AttachmentKind:
    """Classify an uploaded file uniformly across chat, ingest, and onboarding APIs."""
    fname = (filename or "").lower()
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime.startswith("image/") or fname.endswith(IMAGE_EXTENSIONS):
        return "image"
    if is_excel_filename_or_mime(filename, mime, file_bytes):
        return "statement"
    if (
        fname.endswith(STATEMENT_EXTENSIONS)
        or "csv" in mime
        or "pdf" in mime
        or mime in ("text/plain", "text/tab-separated-values")
    ):
        return "statement"
    if file_bytes and file_bytes.lstrip().startswith(b"%PDF"):
        return "statement"
    return "unsupported"


def is_pdf_payload(
    filename: str,
    mime_type: str | None = None,
    file_bytes: bytes | None = None,
) -> bool:
    low = (filename or "").lower()
    mime = (mime_type or "").split(";")[0].strip().lower()
    return (
        low.endswith(".pdf")
        or mime == "application/pdf"
        or bool(file_bytes and file_bytes.lstrip().startswith(b"%PDF"))
    )


class UniversalIntakeRouter:
    """Orchestrates Stage 0 + Stage 1 + Stage 2 verification into `DocumentExtractionResult`."""

    def __init__(
        self,
        gateway: LLMGateway,
        privacy_gate: PrivacyGate | None = None,
    ) -> None:
        self._gateway = gateway
        self._privacy = privacy_gate or PrivacyGate()
        self._extractor = MultimodalExtractor(gateway, self._privacy)
        self._pdf_engine = PdfStatementEngine(gateway, self._privacy)

    async def extract_statement(
        self,
        *,
        file_bytes: bytes,
        filename: str,
        mime_type: str | None = None,
        currency_hint: str | None = None,
        pdf_password: str | None = None,
        byok: BYOKConfig | None = None,
        db_session: AsyncSession | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> DocumentExtractionResult:
        """Route any statement file (CSV/TSV/XLSX/XLS/PDF/TXT) into verified Document IR."""
        t0 = time.perf_counter()
        low_name = (filename or "").lower()
        clean_mime = (mime_type or "").split(";")[0].strip().lower()

        # 1. PDF Branch (Normal + In-RAM Password-Protected)
        if is_pdf_payload(filename, mime_type, file_bytes):
            return await self._pdf_engine.extract(
                file_bytes=file_bytes,
                filename=filename,
                currency_hint=currency_hint,
                pdf_password=pdf_password,
                byok=byok,
                db_session=db_session,
                on_progress=on_progress,
            )

        # 2. Corrupted binary guard (allows UTF-16 CSV & valid 3-tier Excel)
        if has_corrupted_binary_payload(file_bytes, filename=filename, mime_type=mime_type):
            return DocumentExtractionResult(
                batch=ExtractedTransactionBatch(
                    items=[],
                    source_channel="csv_pdf",
                    extraction_notes="corrupted_tabular_binary",
                    is_financial_document=False,
                ),
                reconciliation=ReconciliationReport(
                    mode="structural_sanity",
                    gate="red",
                    notes=["corrupted_tabular_binary"],
                ),
                privacy_mode="local_scrubbed_only",
                total_cost_usd=Decimal("0.000000"),
                extraction_tier="template",
                latency_breakdown_ms={"total_ms": int((time.perf_counter() - t0) * 1000)},
            )

        # 3. Free-form copied/pasted plain text (non-delimited)
        is_plain_text = (
            low_name.endswith(".txt") or clean_mime == "text/plain"
        ) and not is_excel_filename_or_mime(filename, mime_type, file_bytes)
        if is_plain_text:
            decoded = decode_tabular_bytes(file_bytes)
            if not looks_like_delimited_table(decoded) and _has_meaningful_statement_text(decoded):
                batch, cost, tier = await self._extractor.extract_from_statement_text(
                    raw_text=decoded,
                    filename=filename,
                    currency_hint=currency_hint,
                    byok=byok,
                )
                rec = verify_statement_extraction(
                    items=batch.items,
                    is_financial_document=batch.is_financial_document,
                )
                return DocumentExtractionResult(
                    batch=batch,
                    reconciliation=rec,
                    privacy_mode="local_scrubbed_only",
                    page_provenance=[{"page_number": 1, "final_route": "pasted_text_scrubbed"}],
                    total_cost_usd=cost,
                    extraction_tier="llm" if tier == "llm" else "template",
                    latency_breakdown_ms={"total_ms": int((time.perf_counter() - t0) * 1000)},
                )

        # 4. Unified Tabular Engine (CSV / TSV / XLSX / XLS / Delimited Paste)
        tab_res = await parse_tabular_statement(
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            currency_hint=currency_hint,
            gateway=self._gateway,
            privacy_gate=self._privacy,
            byok=byok,
            db_session=db_session,
        )
        if tab_res.batch.items or tab_res.skipped_points_rows > 0:
            if on_progress is not None:
                await on_progress(
                    {
                        "event": "progress",
                        "stage": "extracting",
                        "percent": 50,
                        "message": f"Đã đọc {len(tab_res.batch.items)} dòng giao dịch...",
                        "meta": {"rows_extracted": len(tab_res.batch.items)},
                    }
                )
            rec = verify_statement_extraction(
                items=tab_res.batch.items,
                is_financial_document=tab_res.batch.is_financial_document,
            )
            if on_progress is not None:
                await on_progress(
                    {
                        "event": "progress",
                        "stage": "verifying",
                        "percent": 65,
                        "message": "Đã đối soát số dư xong...",
                        "meta": {"gate": rec.gate, "rows_checked": len(tab_res.batch.items)},
                    }
                )
            is_xls = is_excel_filename_or_mime(filename, mime_type, file_bytes)
            route_label = "excel_tabular" if is_xls else "csv_tabular"
            schema_prof = tab_res.schema.profile_name if tab_res.schema else "unknown"
            return DocumentExtractionResult(
                batch=tab_res.batch,
                reconciliation=rec,
                privacy_mode="local_scrubbed_only",
                page_provenance=[
                    {
                        "page_number": 1,
                        "final_route": route_label,
                        "schema_profile": schema_prof,
                    }
                ],
                total_cost_usd=tab_res.estimated_cost_usd,
                extraction_tier=tab_res.extraction_tier,
                skipped_points_rows=tab_res.skipped_points_rows,
                latency_breakdown_ms={"total_ms": int((time.perf_counter() - t0) * 1000)},
            )

        # Fallback for plain text if tabular parser yielded 0 rows
        if is_plain_text:
            decoded = decode_tabular_bytes(file_bytes)
            if _has_meaningful_statement_text(decoded):
                batch, cost, tier = await self._extractor.extract_from_statement_text(
                    raw_text=decoded,
                    filename=filename,
                    currency_hint=currency_hint,
                    byok=byok,
                )
                rec = verify_statement_extraction(
                    items=batch.items,
                    is_financial_document=batch.is_financial_document,
                )
                return DocumentExtractionResult(
                    batch=batch,
                    reconciliation=rec,
                    privacy_mode="local_scrubbed_only",
                    page_provenance=[{"page_number": 1, "final_route": "pasted_text_fallback"}],
                    total_cost_usd=cost,
                    extraction_tier="llm" if tier == "llm" else "template",
                    latency_breakdown_ms={"total_ms": int((time.perf_counter() - t0) * 1000)},
                )

        return DocumentExtractionResult(
            batch=tab_res.batch,
            reconciliation=ReconciliationReport(
                mode="structural_sanity",
                gate="red",
                notes=[tab_res.batch.extraction_notes or "no_tabular_rows_detected"],
            ),
            privacy_mode="local_scrubbed_only",
            total_cost_usd=tab_res.estimated_cost_usd,
            extraction_tier=tab_res.extraction_tier,
            skipped_points_rows=tab_res.skipped_points_rows,
            latency_breakdown_ms={"total_ms": int((time.perf_counter() - t0) * 1000)},
        )
