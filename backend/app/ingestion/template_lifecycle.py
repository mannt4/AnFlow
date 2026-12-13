"""Self-Healing Declarative Template Lifecycle State Machine.

State Machine:
  Unseen email -> LLM Extract + Synthesize `candidate` (v1)
  Matching email (validation window 1..N) -> Shadow parallel validation (Template vs LLM):
    - 100% field agreement -> increment `shadow_passes` -> `shadow` -> promote to `active`
    - Mismatch / failure -> `degraded` + re-synthesize `candidate` (v+1)
  Active template hit -> Declarative engine ONLY ($0 LLM cost, <20ms)
  Bank HTML drift on Active template -> `TemplateExecutionError` -> mark `degraded`,
    seamless fallback to Tier 2 LLM (zero user failure), synthesize `candidate` (v+1)
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import ParserTemplate
from app.ingestion.dom_fingerprint import compute_dom_structure_hash
from app.ingestion.multimodal import MultimodalExtractor
from app.ingestion.schemas import (
    ExtractedTransactionBatch,
    ExtractionTelemetry,
    TemplateSpec,
    TemplateStatus,
)
from app.ingestion.template_engine import TemplateExecutionError, execute_template
from app.ingestion.template_synthesizer import TemplateSynthesizer
from app.llm.types import ModelTier

logger = logging.getLogger(__name__)


def batches_agree(a: ExtractedTransactionBatch, b: ExtractedTransactionBatch) -> bool:
    """Strict 100% field-level agreement comparator used during Shadow Validation."""
    if len(a.items) != len(b.items) or not a.items:
        return False
    for item_a, item_b in zip(a.items, b.items, strict=True):
        if item_a.amount != item_b.amount:
            return False
        if item_a.currency != item_b.currency:
            return False
        if item_a.tx_type != item_b.tx_type:
            return False
        if _norm_merchant(item_a.merchant) != _norm_merchant(item_b.merchant):
            return False
        if item_a.occurred_at.date() != item_b.occurred_at.date():
            return False
    return True


def _norm_merchant(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


class TemplateLifecycleManager:
    """Orchestrates template lookup, active execution, shadow validation, and drift self-healing."""

    def __init__(
        self,
        *,
        extractor: MultimodalExtractor,
        synthesizer: TemplateSynthesizer,
        settings: Settings | None = None,
    ) -> None:
        self._extractor = extractor
        self._synthesizer = synthesizer
        self._settings = settings or get_settings()

    async def extract_email(
        self,
        *,
        template_session: AsyncSession,
        sender_domain: str,
        sanitized_subject: str,
        sanitized_body_text: str,
        framed_body_text: str,
        sanitized_body_html: str | None,
        received_at: datetime | None = None,
    ) -> tuple[ExtractedTransactionBatch, ExtractionTelemetry]:
        """Run full self-healing extraction lifecycle for a sanitized email."""
        start = time.perf_counter()
        dom_hash = compute_dom_structure_hash(sanitized_body_html or "", sanitized_body_text)

        candidates = await self._find_matching_templates(
            session=template_session,
            sender_domain=sender_domain,
            subject=sanitized_subject,
        )

        # 1. Check for an ACTIVE template first ($0 fast path)
        active_tpl = self._pick_best(candidates, status="active", dom_hash=dom_hash)
        if active_tpl is not None:
            try:
                spec = TemplateSpec.model_validate(active_tpl.spec_json)
                batch = execute_template(
                    spec,
                    subject=sanitized_subject,
                    body_html=sanitized_body_html,
                    body_text=sanitized_body_text,
                    received_at=received_at,
                )
                active_tpl.hit_count += 1
                active_tpl.updated_at = datetime.now(UTC)
                await template_session.flush()
                latency_ms = int((time.perf_counter() - start) * 1000)
                return batch, ExtractionTelemetry(
                    extraction_tier="template",
                    latency_ms=latency_ms,
                    estimated_cost_usd=Decimal("0.000000"),
                    template_id=active_tpl.id,
                    template_status="active",
                    template_version=active_tpl.version,
                    template_event="active_hit",
                )
            except (TemplateExecutionError, Exception) as drift_err:
                # Bank HTML or text/plain label drift detected! Immediately degrade active
                # template, fall back seamlessly to Tier 2 LLM, and synthesize v+1 candidate.
                logger.warning(
                    "Active template drift detected (domain=%s, template_id=%s, v=%d): %s",
                    sender_domain,
                    active_tpl.id,
                    active_tpl.version,
                    drift_err,
                )
                active_tpl.status = "degraded"
                active_tpl.fail_count += 1
                active_tpl.updated_at = datetime.now(UTC)
                await template_session.flush()

                llm_batch, llm_res = await self._extractor.extract_from_email_llm(
                    sender_domain=sender_domain,
                    sanitized_subject=sanitized_subject,
                    framed_body_text=framed_body_text,
                    sanitized_body_html=sanitized_body_html,
                    received_at=received_at,
                    tier=ModelTier.TIER_2_REASONING,
                )

                new_tpl = await self._synthesize_and_store(
                    session=template_session,
                    sender_domain=sender_domain,
                    subject=sanitized_subject,
                    body_html=sanitized_body_html,
                    body_text=sanitized_body_text,
                    dom_hash=dom_hash,
                    seed_batch=llm_batch,
                    received_at=received_at,
                )
                latency_ms = int((time.perf_counter() - start) * 1000)
                return llm_batch, ExtractionTelemetry(
                    extraction_tier="llm",
                    latency_ms=latency_ms,
                    estimated_cost_usd=llm_res.usage.estimated_cost_usd,
                    template_id=new_tpl.id if new_tpl else active_tpl.id,
                    template_status="candidate" if new_tpl else "degraded",
                    template_version=new_tpl.version if new_tpl else active_tpl.version,
                    template_event="drift_degraded_and_resynthesized",
                    llm_model=llm_res.model,
                    trace_id=llm_res.trace_id,
                )

        # 2. Check for a SHADOW or CANDIDATE template matching the current structure hash
        shadow_tpl = self._pick_best(
            candidates, status="shadow", dom_hash=dom_hash, require_dom=True
        )
        if shadow_tpl is None:
            shadow_tpl = self._pick_best(
                candidates, status="candidate", dom_hash=dom_hash, require_dom=True
            )

        if shadow_tpl is not None:
            return await self._run_shadow_validation(
                template_session=template_session,
                template_row=shadow_tpl,
                sender_domain=sender_domain,
                sanitized_subject=sanitized_subject,
                sanitized_body_text=sanitized_body_text,
                framed_body_text=framed_body_text,
                sanitized_body_html=sanitized_body_html,
                dom_hash=dom_hash,
                start_time=start,
                received_at=received_at,
            )

        # 3. Unseen format -> Tier 1 LLM extract + synthesize new candidate template
        llm_batch, llm_res = await self._extractor.extract_from_email_llm(
            sender_domain=sender_domain,
            sanitized_subject=sanitized_subject,
            framed_body_text=framed_body_text,
            sanitized_body_html=sanitized_body_html,
            received_at=received_at,
            tier=ModelTier.TIER_1_MULTIMODAL,
        )

        created_tpl = await self._synthesize_and_store(
            session=template_session,
            sender_domain=sender_domain,
            subject=sanitized_subject,
            body_html=sanitized_body_html,
            body_text=sanitized_body_text,
            dom_hash=dom_hash,
            seed_batch=llm_batch,
            received_at=received_at,
        )

        latency_ms = int((time.perf_counter() - start) * 1000)
        return llm_batch, ExtractionTelemetry(
            extraction_tier="llm",
            latency_ms=latency_ms,
            estimated_cost_usd=llm_res.usage.estimated_cost_usd,
            template_id=created_tpl.id if created_tpl else None,
            template_status="candidate" if created_tpl else None,
            template_version=created_tpl.version if created_tpl else None,
            template_event="synthesized_candidate" if created_tpl else "llm_only_no_template",
            llm_model=llm_res.model,
            trace_id=llm_res.trace_id,
        )

    async def _run_shadow_validation(
        self,
        *,
        template_session: AsyncSession,
        template_row: ParserTemplate,
        sender_domain: str,
        sanitized_subject: str,
        sanitized_body_text: str,
        framed_body_text: str,
        sanitized_body_html: str | None,
        dom_hash: str,
        start_time: float,
        received_at: datetime | None = None,
    ) -> tuple[ExtractedTransactionBatch, ExtractionTelemetry]:
        """Run declarative template and LLM in parallel; promote to `active` upon 100% agreement."""

        async def _exec_tpl_async() -> ExtractedTransactionBatch | None:
            try:
                spec = TemplateSpec.model_validate(template_row.spec_json)
                return execute_template(
                    spec,
                    subject=sanitized_subject,
                    body_html=sanitized_body_html,
                    body_text=sanitized_body_text,
                    received_at=received_at,
                )
            except Exception:
                return None

        tpl_batch, (llm_batch, llm_res) = await asyncio.gather(
            _exec_tpl_async(),
            self._extractor.extract_from_email_llm(
                sender_domain=sender_domain,
                sanitized_subject=sanitized_subject,
                framed_body_text=framed_body_text,
                sanitized_body_html=sanitized_body_html,
                received_at=received_at,
                tier=ModelTier.TIER_1_MULTIMODAL,
            ),
        )

        agreed = tpl_batch is not None and batches_agree(tpl_batch, llm_batch)
        if agreed:
            template_row.shadow_passes += 1
            new_status: TemplateStatus
            if template_row.shadow_passes >= self._settings.template_shadow_required_passes:
                new_status = "active"
                event = "promoted_to_active"
            else:
                new_status = "shadow"
                event = "shadow_pass"
            template_row.status = new_status
            template_row.updated_at = datetime.now(UTC)
            await template_session.flush()
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            return llm_batch, ExtractionTelemetry(
                extraction_tier="llm",
                latency_ms=latency_ms,
                estimated_cost_usd=llm_res.usage.estimated_cost_usd,
                template_id=template_row.id,
                template_status=new_status,
                template_version=template_row.version,
                template_event=event,
                shadow_agreed=True,
                llm_model=llm_res.model,
                trace_id=llm_res.trace_id,
            )

        # Shadow validation disagreed -> degrade & synthesize v+1
        template_row.status = "degraded"
        template_row.fail_count += 1
        template_row.updated_at = datetime.now(UTC)
        await template_session.flush()

        replacement = await self._synthesize_and_store(
            session=template_session,
            sender_domain=sender_domain,
            subject=sanitized_subject,
            body_html=sanitized_body_html,
            body_text=sanitized_body_text,
            dom_hash=dom_hash,
            seed_batch=llm_batch,
            received_at=received_at,
        )
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        return llm_batch, ExtractionTelemetry(
            extraction_tier="llm",
            latency_ms=latency_ms,
            estimated_cost_usd=llm_res.usage.estimated_cost_usd,
            template_id=replacement.id if replacement else template_row.id,
            template_status="candidate" if replacement else "degraded",
            template_version=replacement.version if replacement else template_row.version,
            template_event="shadow_mismatch_resynthesized",
            shadow_agreed=False,
            llm_model=llm_res.model,
            trace_id=llm_res.trace_id,
        )

    async def _find_matching_templates(
        self,
        *,
        session: AsyncSession,
        sender_domain: str,
        subject: str,
    ) -> list[ParserTemplate]:
        stmt = (
            select(ParserTemplate)
            .where(
                ParserTemplate.sender_domain == sender_domain,
                ParserTemplate.status.in_(("active", "shadow", "candidate")),
            )
            .order_by(ParserTemplate.version.desc())
        )
        rows = list((await session.execute(stmt)).scalars().all())
        matched: list[ParserTemplate] = []
        for row in rows:
            try:
                if re.search(row.subject_pattern, subject or "", flags=re.IGNORECASE):
                    matched.append(row)
            except re.error:
                continue
        return matched

    @staticmethod
    def _pick_best(
        candidates: list[ParserTemplate],
        *,
        status: str,
        dom_hash: str,
        require_dom: bool = False,
    ) -> ParserTemplate | None:
        by_status = [c for c in candidates if c.status == status]
        if not by_status:
            return None
        # Prefer exact DOM hash match first
        for tpl in by_status:
            if tpl.dom_structure_hash == dom_hash:
                return tpl
        if require_dom:
            return None
        # For active templates, allow attempting execution even if DOM hash changed
        # so real drift is explicitly detected, degraded, and re-synthesized!
        return by_status[0]

    async def _synthesize_and_store(
        self,
        *,
        session: AsyncSession,
        sender_domain: str,
        subject: str,
        body_html: str | None,
        body_text: str,
        dom_hash: str,
        seed_batch: ExtractedTransactionBatch,
        received_at: datetime | None = None,
    ) -> ParserTemplate | None:
        has_html = bool(body_html and body_html.strip())
        has_text = bool(body_text and body_text.strip())
        if (not has_html and not has_text) or not seed_batch.items:
            return None

        spec = await self._synthesizer.synthesize(
            sender_domain=sender_domain,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            dom_structure_hash=dom_hash,
            seed_batch=seed_batch,
            received_at=received_at,
        )
        if spec is None:
            return None

        max_ver_result = await session.execute(
            select(func.coalesce(func.max(ParserTemplate.version), 0)).where(
                ParserTemplate.sender_domain == sender_domain
            )
        )
        next_version = int(max_ver_result.scalar_one()) + 1

        new_tpl = ParserTemplate(
            sender_domain=sender_domain,
            subject_pattern=spec.subject_regex,
            dom_structure_hash=dom_hash,
            spec_json=spec.model_dump(mode="json"),
            status="candidate",
            shadow_passes=0,
            hit_count=0,
            fail_count=0,
            version=next_version,
        )
        session.add(new_tpl)
        await session.flush()
        return new_tpl
