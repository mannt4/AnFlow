"""End-to-end Ingestion Pipeline: Privacy Gate -> Extraction -> Pillar 2 -> Pillar 3 -> Ledger."""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, CategoryMemory, IngestJob, Transaction, User, UserRule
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
from app.intelligence.brand_lexicon import lookup_canonical_brand
from app.intelligence.memory import (
    ActiveLearningCategorizer,
    BatchClassifyRequest,
    SanitizedCategorizationContext,
)
from app.intelligence.resolution import (
    EntityResolutionEngine,
    ResolutionCandidate,
    ResolutionOutcome,
)
from app.ledger.fx_service import FxQuote, FxService, quantize_money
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

        # Case 2b: Promotional / Newsletter / Monthly Statement Summary -> drop at $0 before LLM
        if gate_res.action == PrivacyAction.DROP_NON_TX:
            latency_ms = int((time.perf_counter() - start) * 1000)
            async with self._db.tenant_session(user_id) as session:
                job = IngestJob(
                    user_id=user_id,
                    channel="email",
                    status="done",
                    attempts=1,
                    extraction_tier="template",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                    result_json={
                        "transactions_created": 0,
                        "dropped_reason": gate_res.reason,
                    },
                    completed_at=datetime.now(UTC),
                )
                session.add(job)
                await session.flush()
                job_id = job.id

            return IngestResult(
                job_id=job_id,
                channel="email",
                action="no_transactions",
                telemetry=ExtractionTelemetry(
                    extraction_tier="template",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                ),
                pii_redactions=gate_res.pii_redactions,
                pii_types=gate_res.pii_types,
                injection_detected=gate_res.injection_detected,
                injection_patterns=gate_res.injection_patterns,
                transactions_created=0,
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
        """Process single receipt photo, 3s voice audio, or quick-text capture."""
        if channel == "batch_screenshot":
            raise ValueError(
                "Ảnh chụp danh sách lịch sử không còn được hỗ trợ. Vui lòng xuất file sao kê "
                "CSV hoặc PDF từ ứng dụng ngân hàng/ví (PayPay, MUFG, SMBC, Rakuten...) rồi tải "
                "lên."
            )

        start = time.perf_counter()
        pii_redactions = 0
        pii_types: list[str] = []
        injection_detected = False
        injection_patterns: list[str] = []

        # Resolve user timezone & base currency for accurate temporal anchoring
        user_tz = "Asia/Tokyo"
        user_ccy = "JPY"
        async with self._db.readonly_tenant_session(user_id) as ro_session:
            u_row = (
                await ro_session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if u_row is not None:
                user_tz = u_row.timezone or "Asia/Tokyo"
                user_ccy = u_row.base_currency or "JPY"

        ref_now = datetime.now(UTC)

        total_cost = Decimal("0.000000")
        llm_model: str | None = None
        llm_trace_id: str | None = None

        if channel == "receipt_photo":
            if not file_bytes:
                raise ValueError("file_bytes required for receipt_photo channel")
            batch, llm_res = await self._extractor.extract_from_receipt_photo(
                image_bytes=file_bytes,
                mime_type=mime_type or "image/jpeg",
                source_hint=source_hint,
                reference_now=ref_now,
                user_timezone=user_tz,
                base_currency=user_ccy,
            )
            total_cost = llm_res.usage.estimated_cost_usd
            llm_model = llm_res.model
            llm_trace_id = llm_res.trace_id
        elif channel == "voice":
            if not file_bytes:
                raise ValueError("file_bytes required for voice channel")
            batch, llm_res = await self._extractor.extract_from_voice_audio(
                audio_bytes=file_bytes,
                mime_type=mime_type or "audio/wav",
                transcript_hint=raw_text,
                reference_now=ref_now,
                user_timezone=user_tz,
                base_currency=user_ccy,
            )
            total_cost = llm_res.usage.estimated_cost_usd
            llm_model = llm_res.model
            llm_trace_id = llm_res.trace_id
        elif channel == "quick_text":
            if not raw_text or not raw_text.strip():
                raise ValueError("text is required for quick_text channel")
            gate_res = self._privacy_gate.process_text(raw_text, context_label="quick_text")
            pii_redactions = gate_res.pii_redactions
            pii_types = gate_res.pii_types
            injection_detected = gate_res.injection_detected
            injection_patterns = gate_res.injection_patterns
            batch, llm_res = await self._extractor.extract_from_quick_text(
                raw_text=raw_text,
                reference_now=ref_now,
                user_timezone=user_tz,
                base_currency=user_ccy,
            )
            total_cost = llm_res.usage.estimated_cost_usd
            llm_model = llm_res.model
            llm_trace_id = llm_res.trace_id
        else:
            raise ValueError(f"Unsupported multimodal channel: {channel}")

        latency_ms = int((time.perf_counter() - start) * 1000)
        telemetry = ExtractionTelemetry(
            extraction_tier="llm",
            latency_ms=latency_ms,
            estimated_cost_usd=total_cost,
            llm_model=llm_model,
            trace_id=llm_trace_id,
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
        pdf_password: str | None = None,
    ) -> IngestResult:
        """Process CSV/TSV/XLSX/XLS/PDF statements with verification, Pillar 2 & Pillar 3."""
        start = time.perf_counter()
        async with self._db.tenant_session(user_id) as schema_sess:
            doc_res = await self._extractor.extract_statement_document(
                file_bytes=file_bytes,
                filename=filename,
                mime_type=mime_type,
                currency_hint=currency_hint,
                pdf_password=pdf_password,
                db_session=schema_sess,
            )
        if doc_res.requires_password:
            raise ValueError(
                "Invalid PDF password."
                if doc_res.password_error
                else "Password-protected PDF requires a password to unlock in RAM."
            )
        batch, cost, tier = doc_res.batch, doc_res.total_cost_usd, doc_res.extraction_tier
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
            extra_metadata={
                "statement_filename": filename[:120],
                "reconciliation_gate": doc_res.reconciliation.gate,
                "privacy_mode": doc_res.privacy_mode,
            },
        )

    async def ingest_staged_onboarding_items(
        self,
        *,
        user_id: uuid.UUID,
        items: list[ExtractedTransactionItem],
        channel: SourceChannel = "csv_pdf",
    ) -> IngestResult:
        """Persist server-staged onboarding transactions through FX, dedup, resolution & memory."""
        start = time.perf_counter()
        batch = ExtractedTransactionBatch(
            items=items,
            source_channel=channel,
            extraction_notes="onboarding_staged_import",
            is_financial_document=bool(items),
        )
        telemetry = ExtractionTelemetry(
            extraction_tier="template",
            latency_ms=int((time.perf_counter() - start) * 1000),
            estimated_cost_usd=Decimal("0.000000"),
        )
        result = await self._persist_batch(
            user_id=user_id,
            channel=channel,
            batch=batch,
            telemetry=telemetry,
            extra_metadata={"imported_from_onboarding": True},
        )

        # Seed Day-1 pgvector category memory from auto-confirmed historical items
        tx_ids = [
            s.id
            for s in result.transactions
            if s.status == "auto_confirmed"
            and s.category_slug
            and s.category_slug not in ("other_expense", "other_income", "balance_adjustment")
        ]
        if tx_ids:
            async with self._db.tenant_session(user_id) as session:
                tx_rows = list(
                    (await session.execute(select(Transaction).where(Transaction.id.in_(tx_ids))))
                    .scalars()
                    .all()
                )
                seed_entries = [
                    (tx.merchant_normalized or tx.merchant_raw_sanitized, tx.category_id)
                    for tx in tx_rows
                    if tx.category_id is not None
                ]
                if seed_entries:
                    await self._categorizer.seed_category_memory_batch(
                        session,
                        user_id=user_id,
                        entries=seed_entries,
                    )

        return result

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
        existing_session: AsyncSession | None = None,
    ) -> IngestResult:
        created_summaries: list[PersistedTransactionSummary] = []
        skipped_duplicates = 0

        async with _resolve_tenant_session(self._db, user_id, existing_session) as session:
            user_row = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            base_currency = user_row.base_currency if user_row is not None else "JPY"

            # 1. Precompute idempotency keys & filter duplicates in 1 bulk SQL query (O(1))
            base_key_counts: dict[str, int] = {}
            candidate_pairs: list[tuple[ExtractedTransactionItem, str]] = []
            for item in batch.items:
                base_seed = _build_idempotency_base_seed(
                    channel=channel,
                    item=item,
                    extra_seed=extra_idempotency_seed,
                )
                dup_occ = base_key_counts.get(base_seed, 0)
                base_key_counts[base_seed] = dup_occ + 1
                idem_key = _compute_idempotency_key(
                    channel=channel,
                    item=item,
                    extra_seed=extra_idempotency_seed,
                    intra_batch_dup_seq=dup_occ,
                )
                candidate_pairs.append((item, idem_key))

            existing_idem_keys: set[str] = set()
            if candidate_pairs:
                all_keys = [k for _, k in candidate_pairs]
                existing_idem_keys = {
                    k
                    for k in (
                        await session.execute(
                            select(Transaction.idempotency_key).where(
                                Transaction.idempotency_key.in_(all_keys)
                            )
                        )
                    )
                    .scalars()
                    .all()
                    if k is not None
                }

            pending_pairs: list[tuple[ExtractedTransactionItem, str]] = []
            for item, idem_key in candidate_pairs:
                if idem_key in existing_idem_keys:
                    skipped_duplicates += 1
                    continue
                pending_pairs.append((item, idem_key))

            if pending_pairs:
                # 2. O(1) Bulk Preload of Accounts, Categories, Rules, Memories & +/-72h Window
                preloaded_accounts = list((await session.execute(select(Account))).scalars().all())
                preloaded_categories = list(
                    (await session.execute(select(Category))).scalars().all()
                )
                cat_by_slug = {c.slug: c.id for c in preloaded_categories}
                cat_id_to_slug = {c.id: c.slug for c in preloaded_categories}
                preloaded_rules = list(
                    (
                        await session.execute(
                            select(UserRule)
                            .where(UserRule.user_id == user_id)
                            .order_by(UserRule.priority.asc(), UserRule.created_at.asc())
                        )
                    )
                    .scalars()
                    .all()
                )
                preloaded_memories = list(
                    (
                        await session.execute(
                            select(CategoryMemory).where(CategoryMemory.user_id == user_id)
                        )
                    )
                    .scalars()
                    .all()
                )

                min_win = min(it.occurred_at for it, _ in pending_pairs) - timedelta(hours=72)
                max_win = max(it.occurred_at for it, _ in pending_pairs) + timedelta(hours=72)
                working_existing_rows = list(
                    (
                        await session.execute(
                            select(Transaction)
                            .where(
                                Transaction.user_id == user_id,
                                Transaction.status != "merged_duplicate",
                                Transaction.occurred_at >= min_win,
                                Transaction.occurred_at <= max_win,
                            )
                            .order_by(Transaction.occurred_at.desc())
                        )
                    )
                    .scalars()
                    .all()
                )

                # Track e-wallet/transit institutions explicitly co-uploaded in this batch
                session_institutions = _collect_session_institutions(
                    pending_pairs=pending_pairs,
                    preloaded_accounts=preloaded_accounts,
                )
                user_transit_mode = (
                    str((user_row.settings_json or {}).get("transit_ic_mode") or "").lower()
                    if user_row is not None
                    else ""
                )
                has_itemized_transit_in_batch = any(
                    any(
                        tok in (it.account_hint or "").lower()
                        for tok in ("pasmo", "suica", "icoca")
                    )
                    for it, _ in pending_pairs
                )
                fx_cache: dict[tuple[str, str, date], FxQuote] = {}

                # 3. Pass 1 — Pillar 2 Entity Resolution & Transaction Staging in RAM
                staged_records: list[_StagedTxRecord] = []
                for idx, (item, idem_key) in enumerate(pending_pairs):
                    merchant_sanitized = self._privacy_gate.process_text(
                        item.merchant, context_label="merchant_persist"
                    ).sanitized_body_text[:255]
                    merchant_norm = (item.merchant_normalized or merchant_sanitized)[:255]

                    matched_account = self._ledger.match_account_from_accounts(
                        preloaded_accounts,
                        account_hint=item.account_hint,
                        currency=item.currency,
                        sender_domain=sender_domain,
                    )
                    account_id = matched_account.id if matched_account is not None else None

                    fx_key = (
                        item.currency.upper(),
                        base_currency.upper(),
                        item.occurred_at.date(),
                    )
                    fx_quote = fx_cache.get(fx_key)
                    if fx_quote is None:
                        fx_quote = await self._fx.get_rate(
                            session,
                            from_currency=item.currency,
                            to_currency=base_currency,
                            as_of_date=item.occurred_at.date(),
                        )
                        fx_cache[fx_key] = fx_quote
                    amount_base = quantize_money(item.amount * fx_quote.rate)

                    tx_meta: dict[str, Any] = {
                        "extraction_tier": telemetry.extraction_tier,
                        "template_id": str(telemetry.template_id)
                        if telemetry.template_id
                        else None,
                        "template_version": telemetry.template_version,
                        "account_hint": item.account_hint,
                        "external_ref": item.external_ref,
                        "injection_detected": injection_detected,
                        "fx_source": fx_quote.source,
                        "fx_rate_date": fx_quote.rate_date.isoformat(),
                    }
                    if fx_quote.fx_unverified:
                        tx_meta["fx_unverified"] = True
                    if item.category_hint_source:
                        tx_meta["category_hint_source"] = item.category_hint_source
                    if item.metadata:
                        tx_meta.update(item.metadata)
                    if sender_domain:
                        tx_meta["sender_domain"] = sender_domain
                    if item.note:
                        tx_meta["note"] = item.note
                    if extra_metadata:
                        tx_meta.update(extra_metadata)
                    if (
                        user_transit_mode == "topup_as_transport"
                        and not has_itemized_transit_in_batch
                        and "transit_ic_mode" not in tx_meta
                    ):
                        tx_meta["transit_ic_mode"] = "topup_as_transport"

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
                        preloaded_existing_rows=working_existing_rows,
                        preloaded_accounts=preloaded_accounts,
                        preloaded_cat_by_slug=cat_by_slug,
                        session_institutions=session_institutions,
                    )

                    effective_tx_type: TxType = res_outcome.override_tx_type or item.tx_type
                    tx_meta["resolution_action"] = res_outcome.action
                    tx_meta["resolution_reason"] = res_outcome.reason
                    if res_outcome.extra_metadata:
                        tx_meta.update(res_outcome.extra_metadata)

                    lex_canon = lookup_canonical_brand(
                        merchant_norm or merchant_sanitized,
                        currency=item.currency,
                        tx_type=effective_tx_type,
                    )
                    tx = Transaction(
                        id=uuid.uuid4(),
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
                        canonical_brand=lex_canon.canonical_brand if lex_canon else None,
                        category_id=None,
                        transfer_group_id=res_outcome.transfer_group_id,
                        primary_tx_id=res_outcome.primary_tx_id,
                        source_channel=channel,
                        confidence_score=item.confidence,
                        status=(
                            "merged_duplicate"
                            if res_outcome.action == "merged_duplicate"
                            else "needs_review"
                        ),
                        idempotency_key=idem_key,
                        metadata_json=tx_meta,
                    )
                    if res_outcome.action != "merged_duplicate":
                        working_existing_rows.append(tx)

                    staged_records.append(
                        _StagedTxRecord(
                            idx=idx,
                            item=item,
                            tx=tx,
                            tx_meta=tx_meta,
                            res_outcome=res_outcome,
                            fx_quote=fx_quote,
                            merchant_sanitized=merchant_sanitized,
                            merchant_norm=merchant_norm,
                        )
                    )

                # 4. Pass 2 — High-Throughput Batched Pillar 3 Categorization
                classify_requests: list[BatchClassifyRequest] = []
                for rec in staged_records:
                    if rec.res_outcome.action == "merged_duplicate":
                        continue
                    # Preserve category override if Pillar 2 mutated this row during a later pair,
                    # OR if onboarding clarification explicitly locked this transaction's category
                    override_slug = rec.res_outcome.override_category_slug
                    if (
                        override_slug is None
                        and rec.tx_meta.get("clarification_locked")
                        and rec.item.category_hint
                    ):
                        override_slug = rec.item.category_hint
                    if (
                        override_slug is None
                        and rec.tx.category_id is not None
                        and rec.tx.category_id in cat_id_to_slug
                    ):
                        override_slug = cat_id_to_slug[rec.tx.category_id]

                    ctx = SanitizedCategorizationContext(
                        payment_rail=(
                            str(
                                rec.tx_meta.get("payment_rail")
                                or rec.tx_meta.get("funding_rail")
                                or ""
                            )
                            or None
                        ),
                        record_type=str(rec.tx_meta.get("record_type") or "") or None,
                        via_aggregator=str(rec.tx_meta.get("via_aggregator") or "") or None,
                        account_hint=rec.item.account_hint,
                        note_excerpt=str(rec.item.note)[:120] if rec.item.note else None,
                    )
                    classify_requests.append(
                        BatchClassifyRequest(
                            item_index=rec.idx,
                            merchant_raw=rec.merchant_sanitized,
                            merchant_normalized=rec.merchant_norm,
                            amount=rec.item.amount,
                            currency=rec.item.currency,
                            tx_type=cast(TxType, rec.tx.tx_type),
                            source_channel=channel,
                            extraction_tier=telemetry.extraction_tier,
                            extraction_category_hint=rec.item.category_hint,
                            category_hint_source=rec.item.category_hint_source,
                            extraction_confidence=rec.item.confidence,
                            override_category_slug=override_slug,
                            context=ctx,
                        )
                    )

                cls_map = await self._categorizer.classify_batch(
                    session,
                    user_id=user_id,
                    requests=classify_requests,
                    preloaded_categories=preloaded_categories,
                    preloaded_rules=preloaded_rules,
                    preloaded_memories=preloaded_memories,
                )

                tx_by_id: dict[uuid.UUID, Transaction] = {t.id: t for t in working_existing_rows}
                for rec in staged_records:
                    tx_by_id[rec.tx.id] = rec.tx

                # Apply Pillar 3 results & deterministic review guardrails
                for rec in staged_records:
                    if rec.res_outcome.action == "merged_duplicate":
                        rec.tx.status = "merged_duplicate"
                        rec.tx.confidence_score = rec.res_outcome.confidence
                        rec.categorization_tier = "merged_duplicate_skipped"
                        continue

                    cls_res = cls_map.get(rec.idx)
                    if cls_res is not None:
                        rec.tx.category_id = cls_res.category_id
                        rec.category_slug = cls_res.category_slug
                        rec.categorization_tier = cls_res.tier
                        if cls_res.override_tx_type is not None:
                            rec.tx.tx_type = cls_res.override_tx_type
                        final_confidence = min(rec.item.confidence, cls_res.confidence)
                        final_status = (
                            rec.res_outcome.override_status
                            if rec.res_outcome.override_status is not None
                            else cls_res.status
                        )
                        rec.tx_meta["categorization_tier"] = cls_res.tier
                        rec.tx_meta["categorization_reasoning"] = cls_res.reasoning
                        if cls_res.memory_similarity is not None:
                            rec.tx_meta["memory_similarity"] = cls_res.memory_similarity
                        if cls_res.matched_rule_id is not None:
                            rec.tx_meta["matched_rule_id"] = str(cls_res.matched_rule_id)
                    else:
                        final_confidence = rec.item.confidence
                        final_status = "needs_review"

                    if rec.fx_quote.fx_unverified:
                        final_status = "needs_review"
                        final_confidence = min(final_confidence, 0.45)
                    if rec.tx_meta.get("amount_guardrail_triggered"):
                        final_status = "needs_review"
                        final_confidence = min(final_confidence, 0.35)
                    if rec.tx_meta.get("balance_chain_mismatch"):
                        final_status = "needs_review"
                        final_confidence = min(final_confidence, 0.45)

                    rec.tx.confidence_score = final_confidence
                    rec.tx.status = final_status
                    rec.tx.metadata_json = rec.tx_meta

                # Copy resolved category_id onto merged duplicates from their primary tx
                for rec in staged_records:
                    if (
                        rec.res_outcome.action == "merged_duplicate"
                        and rec.res_outcome.primary_tx_id is not None
                    ):
                        prim = tx_by_id.get(rec.res_outcome.primary_tx_id)
                        if prim is not None:
                            rec.tx.category_id = prim.category_id
                            if prim.category_id is not None:
                                rec.category_slug = cat_id_to_slug.get(prim.category_id)

                # 5. Pass 3 — Bulk Insert & Flush (primaries before merged children for self-FK)
                primary_txs = [rec.tx for rec in staged_records if rec.tx.primary_tx_id is None]
                child_txs = [rec.tx for rec in staged_records if rec.tx.primary_tx_id is not None]
                if primary_txs:
                    session.add_all(primary_txs)
                    await session.flush()
                if child_txs:
                    session.add_all(child_txs)
                    await session.flush()

                for rec in staged_records:
                    tx = rec.tx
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
                            category_slug=rec.category_slug,
                            categorization_tier=rec.categorization_tier,
                            resolution_action=rec.res_outcome.action,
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


@asynccontextmanager
async def _resolve_tenant_session(
    db: DatabaseManager,
    user_id: uuid.UUID,
    existing_session: AsyncSession | None,
) -> AsyncIterator[AsyncSession]:
    """Reuse an active RLS tenant session when provided, else open a fresh one."""
    if existing_session is not None:
        yield existing_session
    else:
        async with db.tenant_session(user_id) as session:
            yield session


@dataclass
class _StagedTxRecord:
    """In-memory staging container bridging Pillar 2 resolution and batched Pillar 3."""

    idx: int
    item: ExtractedTransactionItem
    tx: Transaction
    tx_meta: dict[str, Any]
    res_outcome: ResolutionOutcome
    fx_quote: FxQuote
    merchant_sanitized: str
    merchant_norm: str
    category_slug: str | None = None
    categorization_tier: str | None = None


def _collect_session_institutions(
    *,
    pending_pairs: list[tuple[ExtractedTransactionItem, str]],
    preloaded_accounts: list[Account],
) -> set[str]:
    """Collect tracked e-wallet / IC transit tokens present in user accounts or batch."""
    insts: set[str] = set()
    for acct in preloaded_accounts:
        if acct.account_type == "e_wallet":
            insts.add(acct.name.lower())
            if acct.institution:
                insts.add(acct.institution.lower())
    for item, _ in pending_pairs:
        hint = (item.account_hint or "").strip().lower()
        if not hint:
            continue
        insts.add(hint)
        if "paypay" in hint and "card" not in hint:
            insts.add("paypay")
        if "pasmo" in hint:
            insts.add("pasmo")
        if "suica" in hint:
            insts.add("suica")
        if "momo" in hint:
            insts.add("momo")
        if "zalopay" in hint:
            insts.add("zalopay")
    return insts


def _build_idempotency_base_seed(
    *,
    channel: SourceChannel,
    item: ExtractedTransactionItem,
    extra_seed: str | None = None,
) -> str:
    """Build chronology- and scroll-index-independent idempotency base seed."""
    meta = item.metadata or {}
    canon_merchant = (item.merchant_normalized or item.merchant).strip().lower()
    if item.external_ref:
        return f"{channel}:ref:{item.external_ref}"
    if extra_seed:
        return f"{channel}:msg:{extra_seed}:{item.amount}:{item.currency}:{canon_merchant}"
    if meta.get("row_balance_after"):
        date_part = (
            item.occurred_at.strftime("%Y-%m-%d")
            if meta.get("time_estimated")
            else item.occurred_at.strftime("%Y-%m-%dT%H:%M")
        )
        return (
            f"{channel}:{date_part}:{item.amount}:{item.currency}:"
            f"{canon_merchant}:bal:{meta['row_balance_after']}"
        )
    if meta.get("raw_ref_code"):
        return (
            f"{channel}:{item.occurred_at.strftime('%Y-%m-%d')}:"
            f"{item.amount}:{item.currency}:refcode:{meta['raw_ref_code']}"
        )
    if meta.get("time_estimated"):
        return (
            f"{channel}:{item.occurred_at.strftime('%Y-%m-%d')}:"
            f"{item.amount}:{item.currency}:{canon_merchant}"
        )
    return (
        f"{channel}:{item.occurred_at.strftime('%Y-%m-%dT%H:%M')}:"
        f"{item.amount}:{item.currency}:{canon_merchant}"
    )


def _compute_idempotency_key(
    *,
    channel: SourceChannel,
    item: ExtractedTransactionItem,
    index: int = 0,
    extra_seed: str | None = None,
    intra_batch_dup_seq: int = 0,
) -> str:
    """Compute idempotency key WITHOUT global scroll `:{index}` so overlapping views dedup cleanly.

    Identical purchases inside the same batch (e.g. 2 coffees without balances) receive distinct
    `intra_batch_dup_seq` (0, 1, ...) while overlapping re-uploads produce identical hashes.
    """
    _ = index  # Kept in signature for backwards compatibility; never mixed into hash!
    base = _build_idempotency_base_seed(channel=channel, item=item, extra_seed=extra_seed)
    raw = f"{base}:dup{intra_batch_dup_seq}" if intra_batch_dup_seq > 0 else base
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]
