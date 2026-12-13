"""End-to-end Ingestion Pipeline: Privacy Gate -> Extraction -> Pillar 2 -> Pillar 3 -> Ledger."""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import IngestJob, Transaction, User
from app.ingestion.dom_fingerprint import extract_sender_domain
from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractedTransactionItem,
    ExtractionTelemetry,
    IngestResult,
    PersistedTransactionSummary,
    SourceChannel,
    TxType,
)
from app.ingestion.template_lifecycle import TemplateLifecycleManager
from app.ingestion.template_synthesizer import TemplateSynthesizer
from app.intelligence.memory import ActiveLearningCategorizer
from app.intelligence.resolution import EntityResolutionEngine, ResolutionCandidate
from app.ledger.fx_service import FxService
from app.ledger.service import LedgerService
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.privacy.gate import PrivacyGate
from app.privacy.models import PrivacyAction


class IngestionService:
    """Coordinates Tier 0 Privacy Gate -> Pillar 1 -> Pillar 2 -> Pillar 3 -> RLS Ledger.

    Guarantees Zero Raw-Email Retention: raw email payloads live only transiently in memory
    during request handling and are never stored in any table or log.
    """

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        gateway: LLMGateway | None = None,
        privacy_gate: PrivacyGate | None = None,
        fx_service: FxService | None = None,
        resolution_engine: EntityResolutionEngine | None = None,
        categorizer: ActiveLearningCategorizer | None = None,
        ledger_service: LedgerService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._gateway = gateway or get_llm_gateway()
        self._privacy_gate = privacy_gate or PrivacyGate()
        self._fx = fx_service or FxService(settings=self._settings)
        self._ledger = ledger_service or LedgerService(fx_service=self._fx)
        self._resolution = resolution_engine or EntityResolutionEngine(
            fx_service=self._fx,
            gateway=self._gateway,
            settings=self._settings,
        )
        self._categorizer = categorizer or ActiveLearningCategorizer(
            gateway=self._gateway,
            settings=self._settings,
        )
        self._extractor = MultimodalExtractor(self._gateway, self._privacy_gate)
        self._synthesizer = TemplateSynthesizer(self._gateway)
        self._lifecycle = TemplateLifecycleManager(
            extractor=self._extractor,
            synthesizer=self._synthesizer,
            settings=self._settings,
        )

    async def ingest_email(
        self,
        *,
        user_id: uuid.UUID,
        sender: str,
        subject: str,
        body_text: str = "",
        body_html: str | None = None,
        message_id: str | None = None,
        received_at: datetime | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> IngestResult:
        """Process an inbound email through Tier 0 Privacy Gate + Pillars 1, 2, and 3."""
        start = time.perf_counter()
        gate_res = self._privacy_gate.process_email(
            sender=sender,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
        )

        # Case 1: Gmail Forwarding Verification email intercepted (drop raw payload immediately)
        if (
            gate_res.action == PrivacyAction.GMAIL_VERIFY
            and gate_res.gmail_verification is not None
        ):
            latency_ms = int((time.perf_counter() - start) * 1000)
            info = gate_res.gmail_verification
            async with self._db.tenant_session(user_id) as session:
                user_row = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one_or_none()
                if user_row is not None:
                    user_row.gmail_forward_status = "pending_verification"
                    user_row.gmail_verify_url = info.confirmation_url
                    user_row.gmail_verify_code = info.confirmation_code
                    user_row.gmail_verify_expires_at = datetime.now(UTC) + timedelta(
                        hours=self._settings.gmail_verify_ttl_hours
                    )

                job = IngestJob(
                    user_id=user_id,
                    channel="email",
                    status="done",
                    attempts=1,
                    extraction_tier="gmail_verify",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                    completed_at=datetime.now(UTC),
                )
                session.add(job)
                await session.flush()
                job_id = job.id

            return IngestResult(
                job_id=job_id,
                channel="email",
                action="gmail_verify",
                telemetry=ExtractionTelemetry(
                    extraction_tier="gmail_verify",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                ),
                gmail_verification=info,
            )

        # Case 2: OTP / 2FA / Password Reset security alert -> drop immediately
        if gate_res.action == PrivacyAction.DROP_OTP:
            latency_ms = int((time.perf_counter() - start) * 1000)
            async with self._db.tenant_session(user_id) as session:
                job = IngestJob(
                    user_id=user_id,
                    channel="email",
                    status="done",
                    attempts=1,
                    extraction_tier="dropped_otp",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                    completed_at=datetime.now(UTC),
                )
                session.add(job)
                await session.flush()
                job_id = job.id

            return IngestResult(
                job_id=job_id,
                channel="email",
                action="dropped_otp",
                telemetry=ExtractionTelemetry(
                    extraction_tier="dropped_otp",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                ),
            )

        # Case 3: Financial email -> run Self-Healing Declarative Template Lifecycle
        sender_domain = extract_sender_domain(sender)
        async with self._db.admin_session() as tpl_session:
            batch, telemetry = await self._lifecycle.extract_email(
                template_session=tpl_session,
                sender_domain=sender_domain,
                sanitized_subject=gate_res.sanitized_subject,
                sanitized_body_text=gate_res.sanitized_body_text,
                framed_body_text=gate_res.framed_body_text,
                sanitized_body_html=gate_res.sanitized_body_html,
                received_at=received_at,
            )

        return await self._persist_batch(
            user_id=user_id,
            channel="email",
            batch=batch,
            telemetry=telemetry,
            pii_redactions=gate_res.pii_redactions,
            pii_types=gate_res.pii_types,
            injection_detected=gate_res.injection_detected,
            injection_patterns=gate_res.injection_patterns,
            extra_idempotency_seed=message_id,
            sender_domain=sender_domain,
            extra_metadata=extra_metadata,
        )

    async def ingest_multimodal(
        self,
        *,
        user_id: uuid.UUID,
        channel: SourceChannel,
        file_bytes: bytes | None = None,
        mime_type: str | None = None,
        raw_text: str | None = None,
        source_hint: str | None = None,
    ) -> IngestResult:
        """Process batch screenshots, paper receipts, 3s voice audio, or quick-text."""
        start = time.perf_counter()
        pii_redactions = 0
        pii_types: list[str] = []
        injection_detected = False
        injection_patterns: list[str] = []

        if channel == "batch_screenshot":
            if not file_bytes:
                raise ValueError("file_bytes required for batch_screenshot channel")
            batch, llm_res = await self._extractor.extract_from_batch_screenshot(
                image_bytes=file_bytes,
                mime_type=mime_type or "image/png",
                source_hint=source_hint,
            )
        elif channel == "receipt_photo":
            if not file_bytes:
                raise ValueError("file_bytes required for receipt_photo channel")
            batch, llm_res = await self._extractor.extract_from_receipt_photo(
                image_bytes=file_bytes,
                mime_type=mime_type or "image/jpeg",
            )
        elif channel == "voice":
            if not file_bytes:
                raise ValueError("file_bytes required for voice channel")
            batch, llm_res = await self._extractor.extract_from_voice_audio(
                audio_bytes=file_bytes,
                mime_type=mime_type or "audio/wav",
                transcript_hint=raw_text,
            )
        elif channel == "quick_text":
            if not raw_text or not raw_text.strip():
                raise ValueError("text is required for quick_text channel")
            gate_res = self._privacy_gate.process_text(raw_text, context_label="quick_text")
            pii_redactions = gate_res.pii_redactions
            pii_types = gate_res.pii_types
            injection_detected = gate_res.injection_detected
            injection_patterns = gate_res.injection_patterns
            batch, llm_res = await self._extractor.extract_from_quick_text(raw_text=raw_text)
        else:
            raise ValueError(f"Unsupported multimodal channel: {channel}")

        latency_ms = int((time.perf_counter() - start) * 1000)
        telemetry = ExtractionTelemetry(
            extraction_tier="llm",
            latency_ms=latency_ms,
            estimated_cost_usd=llm_res.usage.estimated_cost_usd,
            llm_model=llm_res.model,
            trace_id=llm_res.trace_id,
        )
        return await self._persist_batch(
            user_id=user_id,
            channel=channel,
            batch=batch,
            telemetry=telemetry,
            pii_redactions=pii_redactions,
            pii_types=pii_types,
            injection_detected=injection_detected,
            injection_patterns=injection_patterns,
            extra_metadata={"source_hint": source_hint} if source_hint else None,
        )

    async def ingest_statement(
        self,
        *,
        user_id: uuid.UUID,
        file_bytes: bytes,
        filename: str,
        mime_type: str | None = None,
        currency_hint: str | None = None,
    ) -> IngestResult:
        """Process a CSV or PDF bank statement with chunking, Pillar 2 dedup & Pillar 3 memory."""
        start = time.perf_counter()
        batch, cost, tier = await self._extractor.extract_from_statement(
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            currency_hint=currency_hint,
        )
        latency_ms = int((time.perf_counter() - start) * 1000)
        telemetry = ExtractionTelemetry(
            extraction_tier="template" if tier == "template" else "llm",
            latency_ms=latency_ms,
            estimated_cost_usd=cost,
        )
        return await self._persist_batch(
            user_id=user_id,
            channel="csv_pdf",
            batch=batch,
            telemetry=telemetry,
            extra_metadata={"statement_filename": filename[:120]},
        )

    async def _persist_batch(
        self,
        *,
        user_id: uuid.UUID,
        channel: SourceChannel,
        batch: ExtractedTransactionBatch,
        telemetry: ExtractionTelemetry,
        pii_redactions: int = 0,
        pii_types: list[str] | None = None,
        injection_detected: bool = False,
        injection_patterns: list[str] | None = None,
        extra_idempotency_seed: str | None = None,
        sender_domain: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> IngestResult:
        created_summaries: list[PersistedTransactionSummary] = []
        skipped_duplicates = 0

        async with self._db.tenant_session(user_id) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            base_currency = user_row.base_currency if user_row is not None else "JPY"

            for idx, item in enumerate(batch.items):
                idem_key = _compute_idempotency_key(
                    channel=channel,
                    item=item,
                    index=idx,
                    extra_seed=extra_idempotency_seed,
                )
                existing = (
                    await session.execute(
                        select(Transaction.id).where(Transaction.idempotency_key == idem_key)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    skipped_duplicates += 1
                    continue

                # Defensive final PII scrub on merchant string
                merchant_sanitized = self._privacy_gate.process_text(
                    item.merchant, context_label="merchant_persist"
                ).sanitized_body_text[:255]
                merchant_norm = (item.merchant_normalized or merchant_sanitized)[:255]

                # Match user account from card last-4 / institution hint / sender domain
                matched_account = await self._ledger.match_account_from_hint(
                    session,
                    account_hint=item.account_hint,
                    currency=item.currency,
                    sender_domain=sender_domain,
                )
                account_id = matched_account.id if matched_account is not None else None

                # Exact Decimal FX conversion via FxService (DB -> inverse -> cross -> fallback)
                amount_base, fx_quote = await self._fx.convert_amount(
                    session,
                    amount=item.amount,
                    from_currency=item.currency,
                    to_currency=base_currency,
                    as_of_date=item.occurred_at.date(),
                )

                # Build sanitized metadata carried into Pillar 2 Entity Resolution
                tx_meta: dict[str, Any] = {
                    "extraction_tier": telemetry.extraction_tier,
                    "template_id": str(telemetry.template_id) if telemetry.template_id else None,
                    "template_version": telemetry.template_version,
                    "account_hint": item.account_hint,
                    "external_ref": item.external_ref,
                    "injection_detected": injection_detected,
                    "fx_source": fx_quote.source,
                    "fx_rate_date": fx_quote.rate_date.isoformat(),
                }
                if sender_domain:
                    tx_meta["sender_domain"] = sender_domain
                if item.note:
                    tx_meta["note"] = item.note
                if extra_metadata:
                    tx_meta.update(extra_metadata)

                # --------------------------------------------------------------
                # Pillar 2: Cross-Account Entity Resolution & Multi-Currency Dedup
                # --------------------------------------------------------------
                res_outcome = await self._resolution.resolve(
                    session,
                    candidate=ResolutionCandidate(
                        user_id=user_id,
                        tx_type=item.tx_type,
                        amount_original=item.amount,
                        currency_original=item.currency,
                        occurred_at=item.occurred_at,
                        merchant_raw_sanitized=merchant_sanitized,
                        merchant_normalized=merchant_norm,
                        source_channel=channel,
                        account_id=account_id,
                        metadata_json=tx_meta,
                    ),
                )

                effective_tx_type: TxType = res_outcome.override_tx_type or item.tx_type
                tx_meta["resolution_action"] = res_outcome.action
                tx_meta["resolution_reason"] = res_outcome.reason
                if res_outcome.extra_metadata:
                    tx_meta.update(res_outcome.extra_metadata)

                # --------------------------------------------------------------
                # Pillar 3: 3-Tier Personalized Active-Learning Categorizer
                # --------------------------------------------------------------
                category_id: uuid.UUID | None = None
                category_slug: str | None = None
                categorization_tier: str | None = None
                final_confidence = item.confidence
                final_status: str = "needs_review"

                if res_outcome.action == "merged_duplicate":
                    # Do NOT spend LLM tokens categorizing a merged duplicate row
                    final_status = "merged_duplicate"
                    final_confidence = res_outcome.confidence
                    categorization_tier = "merged_duplicate_skipped"
                    if res_outcome.primary_tx_id is not None:
                        prim_cat = (
                            await session.execute(
                                select(Transaction.category_id).where(
                                    Transaction.id == res_outcome.primary_tx_id
                                )
                            )
                        ).scalar_one_or_none()
                        category_id = prim_cat
                else:
                    cls_res = await self._categorizer.classify(
                        session,
                        user_id=user_id,
                        merchant_raw=merchant_sanitized,
                        merchant_normalized=merchant_norm,
                        amount=item.amount,
                        currency=item.currency,
                        tx_type=effective_tx_type,
                        source_channel=channel,
                        extraction_tier=telemetry.extraction_tier,
                        extraction_category_hint=item.category_hint,
                        extraction_confidence=item.confidence,
                        override_category_slug=res_outcome.override_category_slug,
                    )
                    category_id = cls_res.category_id
                    category_slug = cls_res.category_slug
                    categorization_tier = cls_res.tier
                    if cls_res.override_tx_type is not None:
                        effective_tx_type = cls_res.override_tx_type
                    final_confidence = min(item.confidence, cls_res.confidence)
                    final_status = (
                        res_outcome.override_status
                        if res_outcome.override_status is not None
                        else cls_res.status
                    )
                    tx_meta["categorization_tier"] = cls_res.tier
                    tx_meta["categorization_reasoning"] = cls_res.reasoning
                    if cls_res.memory_similarity is not None:
                        tx_meta["memory_similarity"] = cls_res.memory_similarity
                    if cls_res.matched_rule_id is not None:
                        tx_meta["matched_rule_id"] = str(cls_res.matched_rule_id)

                tx = Transaction(
                    user_id=user_id,
                    account_id=account_id,
                    tx_type=effective_tx_type,
                    amount_original=item.amount,
                    currency_original=item.currency,
                    fx_rate_to_base=fx_quote.rate,
                    amount_base=amount_base,
                    occurred_at=item.occurred_at,
                    merchant_raw_sanitized=merchant_sanitized,
                    merchant_normalized=merchant_norm,
                    category_id=category_id,
                    transfer_group_id=res_outcome.transfer_group_id,
                    primary_tx_id=res_outcome.primary_tx_id,
                    source_channel=channel,
                    confidence_score=final_confidence,
                    status=final_status,
                    idempotency_key=idem_key,
                    metadata_json=tx_meta,
                )
                session.add(tx)
                await session.flush()
                created_summaries.append(
                    PersistedTransactionSummary(
                        id=tx.id,
                        tx_type=cast(TxType, tx.tx_type),
                        amount_original=tx.amount_original,
                        currency_original=tx.currency_original,
                        amount_base=tx.amount_base,
                        fx_rate_to_base=tx.fx_rate_to_base,
                        occurred_at=tx.occurred_at,
                        merchant_raw_sanitized=tx.merchant_raw_sanitized,
                        source_channel=channel,
                        confidence_score=tx.confidence_score,
                        status=tx.status,
                        category_slug=category_slug,
                        categorization_tier=categorization_tier,
                        resolution_action=res_outcome.action,
                        primary_tx_id=tx.primary_tx_id,
                        transfer_group_id=tx.transfer_group_id,
                        account_id=tx.account_id,
                    )
                )

            job = IngestJob(
                user_id=user_id,
                channel=channel,
                job_type="ingest",
                status="done",
                attempts=1,
                extraction_tier=telemetry.extraction_tier,
                latency_ms=telemetry.latency_ms,
                estimated_cost_usd=telemetry.estimated_cost_usd,
                result_json={
                    "transactions_created": len(created_summaries),
                    "transactions_skipped_duplicate": skipped_duplicates,
                },
                completed_at=datetime.now(UTC),
            )
            session.add(job)
            await session.flush()
            job_id = job.id

        action = "ingested" if (created_summaries or skipped_duplicates) else "no_transactions"
        return IngestResult(
            job_id=job_id,
            channel=channel,
            action=action,
            telemetry=telemetry,
            pii_redactions=pii_redactions,
            pii_types=list(pii_types or []),
            injection_detected=injection_detected,
            injection_patterns=list(injection_patterns or []),
            transactions_created=len(created_summaries),
            transactions_skipped_duplicate=skipped_duplicates,
            transactions=created_summaries,
        )


def _compute_idempotency_key(
    *,
    channel: SourceChannel,
    item: ExtractedTransactionItem,
    index: int,
    extra_seed: str | None = None,
) -> str:
    if item.external_ref:
        raw = f"{channel}:ref:{item.external_ref}"
    elif extra_seed:
        raw = f"{channel}:msg:{extra_seed}:{index}:{item.amount}:{item.currency}"
    else:
        raw = (
            f"{channel}:{item.occurred_at.strftime('%Y-%m-%dT%H:%M')}:"
            f"{item.amount}:{item.currency}:{item.merchant.lower()}:{index}"
        )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]
