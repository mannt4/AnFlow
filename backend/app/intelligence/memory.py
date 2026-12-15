"""Pillar 3: Personalized Active-Learning Categorizer & HITL Feedback Loop.

3-Tier Cost-Ordered Classifier:
1. Tier 0a — Explicit User Rules (`$0` LLM, `$0` embedding): deterministic JSON rule matching.
2. Tier 0b — `pgvector` Multilingual Cosine Similarity Memory (`$0` LLM): retrieves top-k
   user-confirmed embeddings (`gemini-embedding-001`, 768-dim) under PostgreSQL RLS.
3. Tier 1 — LLM Fallback with Confidence Calibration: invoked only for unfamiliar merchants;
   calibrated confidence `< 0.80` routes transactions cleanly to `status = 'needs_review'`.

Active-Learning Feedback Loop:
- 1-tap confirm/edit in HITL immediately upserts `category_memory` vector & increments confirms.
- When `>= 2` consistent confirmations/corrections occur for a merchant -> category, automatically
  suggests promoting to a deterministic `user_rule` (or creates it immediately on 1-tap opt-in).
"""

from __future__ import annotations

import asyncio
import math
import re
import unicodedata
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import Category, CategoryMemory, Transaction, UserRule
from app.ingestion.schemas import SourceChannel, TxType
from app.intelligence.brand_lexicon import lookup_brand_lexicon
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import ModelTier

CategorizationTier = Literal[
    "user_rule",
    "pgvector_memory",
    "extraction_hint",
    "universal_chain",
    "transfer_default",
    "adjustment_default",
    "llm_fallback",
]

# Curated universal JP/VN major chains used ONLY as $0 fallback for template/CSV extracts
# AFTER user_rules (Tier 0a) and user pgvector memory (Tier 0b) have been checked.
# Personal, local, or unfamiliar merchants NEVER appear here and go to Tier 1 LLM + HITL.
_UNIVERSAL_CHAIN_SLUGS: tuple[tuple[str, str], ...] = (
    ("seven-eleven", "convenience_store"),
    ("7-eleven", "convenience_store"),
    ("lawson", "convenience_store"),
    ("familymart", "convenience_store"),
    ("starbucks", "food_dining"),
    ("uniqlo", "shopping"),
    ("bic camera", "shopping"),
    ("amazon", "shopping"),
    ("shopee", "shopping"),
    ("mobile suica", "transport"),
    ("mobile pasmo", "transport"),
    ("jr east", "transport"),
    ("netflix", "subscriptions"),
    ("spotify", "subscriptions"),
)


class LLMCategoryPrediction(BaseModel):
    """Structured Tier 1 LLM categorization response."""

    category_slug: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(default="", max_length=300)


class SanitizedCategorizationContext(BaseModel):
    """Sanitized contextual clues passed into Pillar 3 LLM (ZERO raw PII)."""

    payment_rail: str | None = None
    record_type: str | None = None
    via_aggregator: str | None = None
    account_hint: str | None = None
    note_excerpt: str | None = None


class BatchedCategoryPredictionItem(BaseModel):
    """Single merchant-group prediction inside a batched Tier 1 Pillar 3 JSON response."""

    group_id: str = Field(min_length=1, max_length=64)
    category_slug: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(default="", max_length=300)


class BatchedCategoryPredictionResponse(BaseModel):
    """Batched Tier 1 LLM categorization response covering 15-20 unique merchants in 1 call."""

    predictions: list[BatchedCategoryPredictionItem] = Field(default_factory=list)


class BatchClassifyRequest(BaseModel):
    """Per-transaction input descriptor for O(1) batched Pillar 3 classification."""

    item_index: int
    merchant_raw: str
    merchant_normalized: str | None = None
    amount: Decimal
    currency: str
    tx_type: TxType
    source_channel: SourceChannel
    extraction_tier: str = "llm"
    extraction_category_hint: str | None = None
    category_hint_source: str | None = None
    extraction_confidence: float = 0.90
    override_category_slug: str | None = None
    context: SanitizedCategorizationContext | None = None


class ClassificationResult(BaseModel):
    """Outcome of running the 3-tier cost-ordered Pillar 3 categorizer."""

    category_id: uuid.UUID | None = None
    category_slug: str = "other_expense"
    override_tx_type: TxType | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    status: Literal["auto_confirmed", "needs_review"]
    tier: CategorizationTier
    llm_cost_usd: Decimal = Field(default=Decimal("0.000000"))
    used_llm: bool = False
    matched_rule_id: uuid.UUID | None = None
    matched_memory_id: uuid.UUID | None = None
    memory_similarity: float | None = None
    reasoning: str = ""


class RuleSuggestion(BaseModel):
    """Auto-generated deterministic `user_rule` suggestion after >=2 consistent HITL confirms."""

    should_suggest: bool = False
    confirm_count: int = 0
    merchant_pattern: str = ""
    target_category_id: uuid.UUID | None = None
    target_category_slug: str | None = None
    target_tx_type: str | None = None
    match_condition_json: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class HITLFeedbackResult(BaseModel):
    """Result returned by 1-tap HITL confirmation / edit endpoint."""

    transaction_id: uuid.UUID
    status: str
    tx_type: str
    category_id: uuid.UUID | None
    category_slug: str | None
    transfer_group_id: uuid.UUID | None = None
    memory_id: uuid.UUID | None = None
    memory_confirm_count: int = 0
    rule_suggestion: RuleSuggestion | None = None
    created_rule_id: uuid.UUID | None = None


def normalize_merchant_key(merchant: str) -> str:
    """Normalize merchant string for consistent memory & rule keys."""
    cleaned = re.sub(r"\s+", " ", (merchant or "").strip())
    return cleaned[:255]


def _format_pgvector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


def _rule_matches(
    condition: dict[str, Any],
    *,
    merchant_raw: str,
    merchant_normalized: str | None,
    amount: Decimal,
    currency: str,
    tx_type: str,
    source_channel: str,
) -> bool:
    """Deterministically evaluate a `user_rules.match_condition_json` predicate."""
    if not condition:
        return False

    haystacks = [
        merchant_raw.lower(),
        unicodedata.normalize("NFKC", merchant_raw).lower(),
        re.sub(r"\s+", " ", unicodedata.normalize("NFKC", merchant_raw)).strip().lower(),
    ]
    if merchant_normalized:
        haystacks.append(merchant_normalized.lower())
        haystacks.append(unicodedata.normalize("NFKC", merchant_normalized).lower())
        haystacks.append(
            re.sub(r"\s+", " ", unicodedata.normalize("NFKC", merchant_normalized)).strip().lower()
        )

    if "merchant_exact" in condition:
        target = re.sub(
            r"\s+", " ", unicodedata.normalize("NFKC", str(condition["merchant_exact"]))
        ).strip().lower()
        if not any(h.strip() == target for h in haystacks):
            return False

    if "merchant_contains" in condition:
        needle = re.sub(
            r"\s+", " ", unicodedata.normalize("NFKC", str(condition["merchant_contains"]))
        ).strip().lower()
        if not needle or not any(needle in h for h in haystacks):
            return False

    if "merchant_regex" in condition:
        pattern = str(condition["merchant_regex"])
        try:
            if not any(re.search(pattern, h, flags=re.IGNORECASE) for h in haystacks):
                return False
        except re.error:
            return False

    if "currency" in condition and str(condition["currency"]).upper() != currency.upper():
        return False

    if "tx_type" in condition and str(condition["tx_type"]).lower() != tx_type.lower():
        return False

    if (
        "source_channel" in condition
        and str(condition["source_channel"]).lower() != source_channel.lower()
    ):
        return False

    if "min_amount" in condition:
        try:
            if amount < Decimal(str(condition["min_amount"])):
                return False
        except InvalidOperation:
            return False

    if "max_amount" in condition:
        try:
            if amount > Decimal(str(condition["max_amount"])):
                return False
        except InvalidOperation:
            return False

    if "amount_approx" in condition:
        try:
            expected = Decimal(str(condition["amount_approx"]))
            tol = Decimal(str(condition.get("amount_tolerance_pct", "0.05")))
            if expected <= Decimal("0"):
                return False
            if abs(amount - expected) / expected > tol:
                return False
        except InvalidOperation:
            return False

    return True


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _hint_source_is_trusted(extraction_tier: str, category_hint_source: str | None) -> bool:
    if category_hint_source in ("pillar1_llm", "tabular_rule", "deterministic_rule"):
        return True
    if category_hint_source == "heuristic":
        return False
    return extraction_tier == "llm"


class ActiveLearningCategorizer:
    """3-Tier Cost-Ordered Categorizer + HITL Active-Learning Feedback Updater."""

    def __init__(
        self,
        *,
        gateway: LLMGateway | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._gateway = gateway or get_llm_gateway()
        self._settings = settings or get_settings()

    async def classify(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        merchant_raw: str,
        merchant_normalized: str | None,
        amount: Decimal,
        currency: str,
        tx_type: TxType,
        source_channel: SourceChannel,
        extraction_tier: str = "llm",
        extraction_category_hint: str | None = None,
        category_hint_source: str | None = None,
        extraction_confidence: float = 0.90,
        override_category_slug: str | None = None,
        context: SanitizedCategorizationContext | None = None,
    ) -> ClassificationResult:
        """Classify a transaction across Tier 0a (Rules) -> Tier 0b (pgvector) -> Tier 1 (LLM)."""
        threshold = self._settings.hitl_confidence_threshold

        # Load RLS-visible categories (system defaults + user custom)
        cat_rows = list((await session.execute(select(Category))).scalars().all())
        cat_by_slug = {c.slug: c for c in cat_rows}
        cat_by_id = {c.id: c for c in cat_rows}

        # Special deterministic system types (adjustments & explicit resolved transfers)
        if tx_type == "adjustment":
            adj = cat_by_slug.get("balance_adjustment")
            return ClassificationResult(
                category_id=adj.id if adj else None,
                category_slug="balance_adjustment",
                confidence=1.0,
                status="auto_confirmed",
                tier="adjustment_default",
                reasoning="guilt_free_reconciliation_adjustment",
            )

        # ------------------------------------------------------------------
        # Tier 0a: Explicit User Rules ($0 LLM, $0 embedding — highest priority)
        # ------------------------------------------------------------------
        rules = list(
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
        for rule in rules:
            if _rule_matches(
                rule.match_condition_json or {},
                merchant_raw=merchant_raw,
                merchant_normalized=merchant_normalized,
                amount=amount,
                currency=currency,
                tx_type=tx_type,
                source_channel=source_channel,
            ):
                matched_cat = (
                    cat_by_id.get(rule.target_category_id) if rule.target_category_id else None
                )
                override_type: TxType | None = None
                if rule.target_tx_type in ("expense", "income", "transfer", "refund", "adjustment"):
                    override_type = rule.target_tx_type  # type: ignore[assignment]
                return ClassificationResult(
                    category_id=matched_cat.id if matched_cat else None,
                    category_slug=matched_cat.slug if matched_cat else "other_expense",
                    override_tx_type=override_type,
                    confidence=0.99,
                    status="auto_confirmed",
                    tier="user_rule",
                    matched_rule_id=rule.id,
                    reasoning=f"matched_user_rule:{rule.id}",
                )

        if override_category_slug and override_category_slug in cat_by_slug:
            cat = cat_by_slug[override_category_slug]
            return ClassificationResult(
                category_id=cat.id,
                category_slug=cat.slug,
                confidence=0.95,
                status="auto_confirmed",
                tier="transfer_default",
                reasoning="entity_resolution_override",
            )

        # ------------------------------------------------------------------
        # Tier 0b: pgvector Multilingual Cosine Similarity Memory ($0 LLM)
        # ------------------------------------------------------------------
        merchant_query = normalize_merchant_key(merchant_normalized or merchant_raw)
        memory_match = await self._search_pgvector_memory(
            session=session,
            user_id=user_id,
            merchant_text=merchant_query,
            cat_by_id=cat_by_id,
        )
        if memory_match is not None:
            return memory_match

        # Transfer default if Pillar 2 marked tx_type='transfer' without explicit slug
        if tx_type == "transfer":
            tr_cat = cat_by_slug.get("internal_transfer")
            return ClassificationResult(
                category_id=tr_cat.id if tr_cat else None,
                category_slug="internal_transfer",
                confidence=0.92,
                status="auto_confirmed",
                tier="transfer_default",
                reasoning="default_internal_transfer_category",
            )

        # Reuse confident specific category hint ONLY from trusted sources (never weak heuristic)
        if (
            _hint_source_is_trusted(extraction_tier, category_hint_source)
            and extraction_category_hint
            and extraction_category_hint != "other_expense"
            and extraction_category_hint in cat_by_slug
            and extraction_confidence >= threshold
        ):
            hint_cat = cat_by_slug[extraction_category_hint]
            return ClassificationResult(
                category_id=hint_cat.id,
                category_slug=hint_cat.slug,
                confidence=round(min(0.95, extraction_confidence), 4),
                status="auto_confirmed",
                tier="extraction_hint",
                reasoning=f"reused_{category_hint_source or 'pillar1_llm'}_category_hint",
            )

        # MultilingualBrandLexicon ($0, NFKC, word-boundary safe, GLOBAL | JP | VN)
        lex_hit = lookup_brand_lexicon(merchant_query, currency=currency, tx_type=tx_type)
        if lex_hit is not None and lex_hit.category_slug in cat_by_slug:
            lex_cat = cat_by_slug[lex_hit.category_slug]
            return ClassificationResult(
                category_id=lex_cat.id,
                category_slug=lex_cat.slug,
                confidence=lex_hit.confidence,
                status="auto_confirmed",
                tier="universal_chain",
                reasoning=f"brand_lexicon[{lex_hit.zone}]:{lex_hit.matched_pattern}",
            )

        # ------------------------------------------------------------------
        # Tier 1: LLM Fallback with Confidence Calibration & Context
        # ------------------------------------------------------------------
        return await self._classify_with_tier1_llm(
            merchant_text=merchant_query,
            amount=amount,
            currency=currency,
            tx_type=tx_type,
            cat_by_slug=cat_by_slug,
            threshold=threshold,
            context=context,
        )

    async def classify_batch(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        requests: list[BatchClassifyRequest],
        preloaded_categories: list[Category] | None = None,
        preloaded_rules: list[UserRule] | None = None,
        preloaded_memories: list[CategoryMemory] | None = None,
        llm_chunk_size: int = 18,
        max_concurrency: int = 3,
    ) -> dict[int, ClassificationResult]:
        """High-throughput O(1)-SQL batched Pillar 3 classifier (`< 5s` for 400 rows).

        Pipeline:
        1. Bulk-preload Categories, UserRules, and CategoryMemory (zero per-row SQL).
        2. Evaluate adjustments, overrides, and Tier 0a `user_rules` in memory ($0).
        3. Group unresolved rows by unique `(canonical_merchant, tx_type, rail, currency)`.
        4. Run 1 single batch `embed()` call for Tier 0b `pgvector_memory` ($0 LLM).
        5. Run trusted hints + `MultilingualBrandLexicon` ($0).
        6. Pack remaining unfamiliar unique merchants into batches of 15-20 per 1 JSON LLM call
           via `asyncio.Semaphore(3)`.
        """
        if not requests:
            return {}

        threshold = self._settings.hitl_confidence_threshold
        cat_rows = (
            preloaded_categories
            if preloaded_categories is not None
            else list((await session.execute(select(Category))).scalars().all())
        )
        cat_by_slug = {c.slug: c for c in cat_rows}
        cat_by_id = {c.id: c for c in cat_rows}

        rules = (
            preloaded_rules
            if preloaded_rules is not None
            else list(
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
        )

        results: dict[int, ClassificationResult] = {}
        unresolved: list[BatchClassifyRequest] = []

        # Pass 1: Adjustments, Tier 0a Explicit User Rules ($0), then resolution overrides
        for req in requests:
            if req.tx_type == "adjustment":
                adj = cat_by_slug.get("balance_adjustment")
                results[req.item_index] = ClassificationResult(
                    category_id=adj.id if adj else None,
                    category_slug="balance_adjustment",
                    confidence=1.0,
                    status="auto_confirmed",
                    tier="adjustment_default",
                    reasoning="guilt_free_reconciliation_adjustment",
                )
                continue

            rule_hit: ClassificationResult | None = None
            for rule in rules:
                if _rule_matches(
                    rule.match_condition_json or {},
                    merchant_raw=req.merchant_raw,
                    merchant_normalized=req.merchant_normalized,
                    amount=req.amount,
                    currency=req.currency,
                    tx_type=req.tx_type,
                    source_channel=req.source_channel,
                ):
                    matched_cat = (
                        cat_by_id.get(rule.target_category_id) if rule.target_category_id else None
                    )
                    override_type: TxType | None = None
                    if rule.target_tx_type in (
                        "expense",
                        "income",
                        "transfer",
                        "refund",
                        "adjustment",
                    ):
                        override_type = rule.target_tx_type  # type: ignore[assignment]
                    rule_hit = ClassificationResult(
                        category_id=matched_cat.id if matched_cat else None,
                        category_slug=matched_cat.slug if matched_cat else "other_expense",
                        override_tx_type=override_type,
                        confidence=0.99,
                        status="auto_confirmed",
                        tier="user_rule",
                        matched_rule_id=rule.id,
                        reasoning=f"matched_user_rule:{rule.id}",
                    )
                    break

            if rule_hit is not None:
                results[req.item_index] = rule_hit
                continue

            if req.override_category_slug and req.override_category_slug in cat_by_slug:
                cat = cat_by_slug[req.override_category_slug]
                results[req.item_index] = ClassificationResult(
                    category_id=cat.id,
                    category_slug=cat.slug,
                    confidence=0.95,
                    status="auto_confirmed",
                    tier="transfer_default",
                    reasoning="entity_resolution_override",
                )
                continue

            unresolved.append(req)

        if not unresolved:
            return results

        # Pass 2: Group remaining items by unique `(canonical_merchant, tx_type, rail, currency)`
        groups: dict[tuple[str, str, str, str], list[BatchClassifyRequest]] = defaultdict(list)
        for req in unresolved:
            m_key = normalize_merchant_key(req.merchant_normalized or req.merchant_raw)
            rail = (req.context.payment_rail if req.context else None) or ""
            g_key = (m_key.lower(), req.tx_type, rail.lower(), req.currency.upper())
            groups[g_key].append(req)

        # Pass 3: Tier 0b `pgvector_memory` with 1 SINGLE batch embedding call ($0 LLM!)
        memories = (
            preloaded_memories
            if preloaded_memories is not None
            else list(
                (
                    await session.execute(
                        select(CategoryMemory).where(CategoryMemory.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            )
        )
        unresolved_groups: dict[tuple[str, str, str, str], list[BatchClassifyRequest]] = {}
        if memories:
            unique_group_keys = list(groups.keys())
            query_texts = [
                normalize_merchant_key(
                    groups[gk][0].merchant_normalized or groups[gk][0].merchant_raw
                )
                for gk in unique_group_keys
            ]
            emb_res = await self._gateway.embed(query_texts, dimensions=768)
            mem_vecs: list[tuple[CategoryMemory, list[float]]] = [
                (m, [float(x) for x in m.embedding]) for m in memories
            ]
            for gk, q_vec in zip(unique_group_keys, emb_res.embeddings, strict=True):
                mem_hit = self._match_preloaded_memories(
                    q_vec=q_vec,
                    mem_vecs=mem_vecs,
                    cat_by_id=cat_by_id,
                )
                if mem_hit is not None:
                    for req in groups[gk]:
                        results[req.item_index] = mem_hit.model_copy()
                else:
                    unresolved_groups[gk] = groups[gk]
        else:
            unresolved_groups = dict(groups)

        # Pass 4: Transfer defaults, trusted extraction hints & MultilingualBrandLexicon ($0)
        llm_pending_groups: list[
            tuple[str, tuple[str, str, str, str], list[BatchClassifyRequest]]
        ] = []
        for gk, reqs in unresolved_groups.items():
            rep = reqs[0]
            m_query = normalize_merchant_key(rep.merchant_normalized or rep.merchant_raw)

            if rep.tx_type == "transfer":
                tr_cat = cat_by_slug.get("internal_transfer")
                tr_res = ClassificationResult(
                    category_id=tr_cat.id if tr_cat else None,
                    category_slug="internal_transfer",
                    confidence=0.92,
                    status="auto_confirmed",
                    tier="transfer_default",
                    reasoning="default_internal_transfer_category",
                )
                for r in reqs:
                    results[r.item_index] = tr_res.model_copy()
                continue

            if (
                _hint_source_is_trusted(rep.extraction_tier, rep.category_hint_source)
                and rep.extraction_category_hint
                and rep.extraction_category_hint != "other_expense"
                and rep.extraction_category_hint in cat_by_slug
                and rep.extraction_confidence >= threshold
            ):
                hint_cat = cat_by_slug[rep.extraction_category_hint]
                hint_res = ClassificationResult(
                    category_id=hint_cat.id,
                    category_slug=hint_cat.slug,
                    confidence=round(min(0.95, rep.extraction_confidence), 4),
                    status="auto_confirmed",
                    tier="extraction_hint",
                    reasoning=f"reused_{rep.category_hint_source or 'pillar1_llm'}_category_hint",
                )
                for r in reqs:
                    results[r.item_index] = hint_res.model_copy()
                continue

            lex_hit = lookup_brand_lexicon(m_query, currency=rep.currency, tx_type=rep.tx_type)
            if lex_hit is not None and lex_hit.category_slug in cat_by_slug:
                lex_cat = cat_by_slug[lex_hit.category_slug]
                lex_res = ClassificationResult(
                    category_id=lex_cat.id,
                    category_slug=lex_cat.slug,
                    confidence=lex_hit.confidence,
                    status="auto_confirmed",
                    tier="universal_chain",
                    reasoning=f"brand_lexicon[{lex_hit.zone}]:{lex_hit.matched_pattern}",
                )
                for r in reqs:
                    results[r.item_index] = lex_res.model_copy()
                continue

            gid = f"g{len(llm_pending_groups) + 1}"
            llm_pending_groups.append((gid, gk, reqs))

        if not llm_pending_groups:
            return results

        # Pass 5: Batched Tier 1 LLM Fallback (15-20 unique merchants per JSON call, Semaphore(3))
        eff_chunk = max(1, min(20, llm_chunk_size))
        chunks = [
            llm_pending_groups[i : i + eff_chunk]
            for i in range(0, len(llm_pending_groups), eff_chunk)
        ]
        sem = asyncio.Semaphore(max(1, max_concurrency))

        async def _run_chunk(
            chunk: list[tuple[str, tuple[str, str, str, str], list[BatchClassifyRequest]]],
        ) -> dict[str, ClassificationResult]:
            async with sem:
                return await self._classify_groups_with_tier1_llm(
                    chunk=chunk,
                    cat_by_slug=cat_by_slug,
                    threshold=threshold,
                )

        chunk_outputs = await asyncio.gather(*(_run_chunk(ch) for ch in chunks))
        merged_preds: dict[str, ClassificationResult] = {}
        for out in chunk_outputs:
            merged_preds.update(out)

        for gid, _gk, reqs in llm_pending_groups:
            rep = reqs[0]
            pred_res = merged_preds.get(gid)
            if pred_res is None:
                fallback_slug = "other_income" if rep.tx_type == "income" else "other_expense"
                fb_cat = cat_by_slug.get(fallback_slug)
                pred_res = ClassificationResult(
                    category_id=fb_cat.id if fb_cat else None,
                    category_slug=fb_cat.slug if fb_cat else fallback_slug,
                    confidence=0.50,
                    status="needs_review",
                    tier="llm_fallback",
                    used_llm=True,
                    reasoning="batch_llm_missing_group_fallback",
                )
            for idx_in_grp, r in enumerate(reqs):
                copy_res = pred_res.model_copy()
                if idx_in_grp > 0:
                    # Attribute LLM cost once per unique group (don't multiply across duplicates)
                    copy_res.llm_cost_usd = Decimal("0.000000")
                results[r.item_index] = copy_res

        return results

    @staticmethod
    def _match_preloaded_memories(
        *,
        q_vec: list[float],
        mem_vecs: list[tuple[CategoryMemory, list[float]]],
        cat_by_id: dict[uuid.UUID, Category],
    ) -> ClassificationResult | None:
        scored = [
            (mem, _cosine_similarity(q_vec, m_vec))
            for mem, m_vec in mem_vecs
        ]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        top_five = scored[:5]
        if not top_five:
            return None
        top_mem, top_sim = top_five[0]
        if top_sim < 0.72:
            return None

        score_by_cat: dict[uuid.UUID, float] = defaultdict(float)
        total_weight = 0.0
        for mem, sim in top_five:
            if sim < 0.72:
                continue
            weight = sim * (1.0 + 0.15 * min(int(mem.confirm_count or 1), 5))
            score_by_cat[mem.category_id] += weight
            total_weight += weight

        if total_weight <= 0.0:
            return None

        best_cat_id, best_weight = max(score_by_cat.items(), key=lambda kv: kv[1])
        consensus_ratio = best_weight / total_weight
        if top_sim >= 0.85 or (top_sim >= 0.72 and consensus_ratio >= 0.75):
            cat = cat_by_id.get(best_cat_id)
            if cat is None:
                return None
            calibrated_conf = min(
                0.98,
                round(
                    0.81
                    + max(0.0, top_sim - 0.72) * 0.55
                    + min(0.05, 0.015 * int(top_mem.confirm_count or 1)),
                    4,
                ),
            )
            return ClassificationResult(
                category_id=cat.id,
                category_slug=cat.slug,
                confidence=calibrated_conf,
                status="auto_confirmed",
                tier="pgvector_memory",
                matched_memory_id=top_mem.id,
                memory_similarity=round(top_sim, 4),
                reasoning=(
                    f"pgvector_hit (merchant={top_mem.merchant_text!r}, "
                    f"sim={top_sim:.3f}, consensus={consensus_ratio:.2f})"
                ),
            )
        return None

    async def _search_pgvector_memory(
        self,
        *,
        session: AsyncSession,
        user_id: uuid.UUID,
        merchant_text: str,
        cat_by_id: dict[uuid.UUID, Category],
    ) -> ClassificationResult | None:
        # Fast existence check so empty users don't even compute an embedding
        has_memory = (
            await session.execute(
                select(CategoryMemory.id).where(CategoryMemory.user_id == user_id).limit(1)
            )
        ).scalar_one_or_none()
        if has_memory is None:
            return None

        emb_res = await self._gateway.embed([merchant_text], dimensions=768)
        if not emb_res.embeddings:
            return None
        qvec_literal = _format_pgvector_literal(emb_res.embeddings[0])

        rows = (
            await session.execute(
                text(
                    "SELECT id, merchant_text, category_id, confirm_count, "
                    "(1.0 - (embedding <=> CAST(:qvec AS vector))) AS similarity "
                    "FROM category_memory "
                    "WHERE user_id = :uid "
                    "ORDER BY embedding <=> CAST(:qvec AS vector) ASC "
                    "LIMIT 5"
                ),
                {"qvec": qvec_literal, "uid": str(user_id)},
            )
        ).fetchall()

        if not rows:
            return None

        top_id, top_merchant, top_cat_id, top_confirms, top_sim_raw = rows[0]
        top_sim = float(top_sim_raw or 0.0)
        if top_sim < 0.72:
            return None

        # Compute weighted label consensus across similar neighbors (similarity >= 0.72)
        score_by_cat: dict[uuid.UUID, float] = defaultdict(float)
        total_weight = 0.0
        for _rid, _mtext, cid, confirms, sim_raw in rows:
            sim = float(sim_raw or 0.0)
            if sim < 0.72:
                continue
            weight = sim * (1.0 + 0.15 * min(int(confirms or 1), 5))
            score_by_cat[cid] += weight
            total_weight += weight

        if total_weight <= 0.0:
            return None

        best_cat_id, best_weight = max(score_by_cat.items(), key=lambda kv: kv[1])
        consensus_ratio = best_weight / total_weight

        # Auto-confirm on strong similarity (>= 0.85) or good similarity (>= 0.72) + high consensus
        if top_sim >= 0.85 or (top_sim >= 0.72 and consensus_ratio >= 0.75):
            cat = cat_by_id.get(best_cat_id)
            if cat is None:
                return None
            calibrated_conf = min(
                0.98,
                round(
                    0.81
                    + max(0.0, top_sim - 0.72) * 0.55
                    + min(0.05, 0.015 * int(top_confirms or 1)),
                    4,
                ),
            )
            return ClassificationResult(
                category_id=cat.id,
                category_slug=cat.slug,
                confidence=calibrated_conf,
                status="auto_confirmed",
                tier="pgvector_memory",
                matched_memory_id=top_id,
                memory_similarity=round(top_sim, 4),
                reasoning=(
                    f"pgvector_hit (merchant={top_merchant!r}, "
                    f"sim={top_sim:.3f}, consensus={consensus_ratio:.2f})"
                ),
            )

        return None

    async def _classify_with_tier1_llm(
        self,
        *,
        merchant_text: str,
        amount: Decimal,
        currency: str,
        tx_type: TxType,
        cat_by_slug: dict[str, Category],
        threshold: float,
        context: SanitizedCategorizationContext | None = None,
    ) -> ClassificationResult:
        allowed_slugs = sorted(
            slug
            for slug, cat in cat_by_slug.items()
            if (tx_type == "income" and cat.kind == "income")
            or (tx_type in ("expense", "refund") and cat.kind == "expense")
            or cat.kind == tx_type
        )
        if not allowed_slugs:
            allowed_slugs = sorted(cat_by_slug.keys())

        ctx_lines: list[str] = []
        if context is not None:
            if context.payment_rail:
                ctx_lines.append(f"Payment rail: {context.payment_rail}")
            if context.record_type:
                ctx_lines.append(f"Record type: {context.record_type}")
            if context.via_aggregator:
                ctx_lines.append(f"Via aggregator: {context.via_aggregator}")
            if context.account_hint:
                ctx_lines.append(f"Account hint: {context.account_hint}")
            if context.note_excerpt:
                ctx_lines.append(f"Note: {context.note_excerpt[:160]}")
        ctx_block = ("\n" + "\n".join(ctx_lines)) if ctx_lines else ""

        messages = [
            {
                "role": "system",
                "content": (
                    "You are AnFlow's financial transaction categorizer. Choose the single best "
                    "`category_slug` from the allowed list and return a well-calibrated "
                    "`confidence` in [0.0, 1.0]. If the merchant is ambiguous, personal (e.g., an "
                    "individual's name), or unfamiliar, set confidence strictly below 0.75 so the "
                    "user can confirm in 1 tap. Return JSON matching LLMCategoryPrediction."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Merchant: {merchant_text}\n"
                    f"Amount: {amount} {currency}\n"
                    f"Type: {tx_type}{ctx_block}\n"
                    f"Allowed categories: {', '.join(allowed_slugs)}"
                ),
            },
        ]

        pred, llm_res = await self._gateway.complete_structured(
            messages=messages,
            response_model=LLMCategoryPrediction,
            tier=ModelTier.TIER_1_MULTIMODAL,
            span_name="categorize_transaction",
            metadata={
                "task": "categorize_transaction",
                "currency": currency,
                "tx_type": tx_type,
            },
        )

        # Confidence calibration
        slug = pred.category_slug.strip().lower()
        calibrated = max(0.0, min(1.0, float(pred.confidence)))
        if slug not in cat_by_slug:
            slug = "other_income" if tx_type == "income" else "other_expense"
            calibrated = min(calibrated, 0.50)
        elif slug in ("other_expense", "other_income"):
            calibrated = min(calibrated, 0.65)

        cat = cat_by_slug.get(slug)
        tx_status: Literal["auto_confirmed", "needs_review"] = (
            "auto_confirmed" if calibrated >= threshold and cat is not None else "needs_review"
        )
        return ClassificationResult(
            category_id=cat.id if cat else None,
            category_slug=cat.slug if cat else slug,
            confidence=round(calibrated, 4),
            status=tx_status,
            tier="llm_fallback",
            llm_cost_usd=llm_res.usage.estimated_cost_usd,
            used_llm=True,
            reasoning=pred.reasoning or "tier1_llm_categorizer",
        )

    async def _classify_groups_with_tier1_llm(
        self,
        *,
        chunk: list[tuple[str, tuple[str, str, str, str], list[BatchClassifyRequest]]],
        cat_by_slug: dict[str, Category],
        threshold: float,
    ) -> dict[str, ClassificationResult]:
        """Classify 15-20 unique unfamiliar merchant groups in ONE structured JSON LLM call."""
        allowed_slugs = sorted(cat_by_slug.keys())
        lines: list[str] = []
        rep_by_gid: dict[str, BatchClassifyRequest] = {}
        for gid, _gk, reqs in chunk:
            rep = reqs[0]
            rep_by_gid[gid] = rep
            m_text = normalize_merchant_key(rep.merchant_normalized or rep.merchant_raw)
            ctx = rep.context
            ctx_parts: list[str] = []
            if ctx is not None:
                if ctx.payment_rail:
                    ctx_parts.append(f"rail={ctx.payment_rail}")
                if ctx.record_type:
                    ctx_parts.append(f"record_type={ctx.record_type}")
                if ctx.via_aggregator:
                    ctx_parts.append(f"via={ctx.via_aggregator}")
                if ctx.account_hint:
                    ctx_parts.append(f"acct={ctx.account_hint}")
                if ctx.note_excerpt:
                    ctx_parts.append(f"note={ctx.note_excerpt[:80]}")
            ctx_str = f" | {', '.join(ctx_parts)}" if ctx_parts else ""
            lines.append(
                f"- group_id={gid} | merchant={m_text!r} | type={rep.tx_type} | "
                f"amount={rep.amount} {rep.currency} | count={len(reqs)}{ctx_str}"
            )

        messages = [
            {
                "role": "system",
                "content": (
                    "You are AnFlow's batched financial transaction categorizer for users in Japan "
                    "and Vietnam. For EACH `group_id` listed below, pick the single best "
                    "`category_slug` from `Allowed categories` and a well-calibrated `confidence` "
                    "in [0.0, 1.0]. For ambiguous, unfamiliar, or individual person names, set "
                    "`confidence < 0.75` so the user can confirm in 1 tap. "
                    "Return ONLY valid JSON matching `BatchedCategoryPredictionResponse`."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Allowed categories: {', '.join(allowed_slugs)}\n\n"
                    "Merchant groups to classify:\n" + "\n".join(lines)
                ),
            },
        ]

        batch_pred, llm_res = await self._gateway.complete_structured(
            messages=messages,
            response_model=BatchedCategoryPredictionResponse,
            tier=ModelTier.TIER_1_MULTIMODAL,
            span_name="categorize_transactions_batch",
            metadata={
                "task": "categorize_transactions_batch",
                "group_count": len(chunk),
            },
        )

        per_group_cost = (
            (llm_res.usage.estimated_cost_usd / Decimal(max(1, len(chunk)))).quantize(
                Decimal("0.000001")
            )
            if llm_res.usage.estimated_cost_usd > Decimal("0")
            else Decimal("0.000000")
        )
        out: dict[str, ClassificationResult] = {}
        for pred in batch_pred.predictions:
            rep_opt = rep_by_gid.get(pred.group_id)
            if rep_opt is None:
                continue
            slug = pred.category_slug.strip().lower()
            calibrated = max(0.0, min(1.0, float(pred.confidence)))
            if slug not in cat_by_slug:
                slug = "other_income" if rep_opt.tx_type == "income" else "other_expense"
                calibrated = min(calibrated, 0.50)
            elif slug in ("other_expense", "other_income"):
                calibrated = min(calibrated, 0.65)
            cat = cat_by_slug.get(slug)
            tx_status: Literal["auto_confirmed", "needs_review"] = (
                "auto_confirmed" if calibrated >= threshold and cat is not None else "needs_review"
            )
            out[pred.group_id] = ClassificationResult(
                category_id=cat.id if cat else None,
                category_slug=cat.slug if cat else slug,
                confidence=round(calibrated, 4),
                status=tx_status,
                tier="llm_fallback",
                llm_cost_usd=per_group_cost,
                used_llm=True,
                reasoning=pred.reasoning or "tier1_batched_llm_categorizer",
            )
        return out

    async def apply_hitl_feedback(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        transaction_id: uuid.UUID,
        category_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        tx_type: TxType | None = None,
        merchant_normalized: str | None = None,
        link_transfer_tx_id: uuid.UUID | None = None,
        create_rule: bool = False,
    ) -> HITLFeedbackResult:
        """Apply 1-tap HITL confirmation/correction, update `category_memory`, and suggest rules."""
        tx = (
            await session.execute(select(Transaction).where(Transaction.id == transaction_id))
        ).scalar_one_or_none()
        if tx is None:
            raise ValueError(f"Transaction not found: {transaction_id}")

        # Resolve target category by id or slug
        target_cat: Category | None = None
        if category_id is not None:
            target_cat = (
                await session.execute(select(Category).where(Category.id == category_id))
            ).scalar_one_or_none()
            if target_cat is None:
                raise ValueError(f"Category not found: {category_id}")
        elif category_slug is not None:
            target_cat = (
                await session.execute(select(Category).where(Category.slug == category_slug))
            ).scalar_one_or_none()
            if target_cat is None:
                raise ValueError(f"Category slug not found: {category_slug}")
        elif tx.category_id is not None:
            target_cat = (
                await session.execute(select(Category).where(Category.id == tx.category_id))
            ).scalar_one_or_none()

        prior_cat_id = tx.category_id
        if target_cat is not None:
            tx.category_id = target_cat.id
        if tx_type is not None:
            tx.tx_type = tx_type
        if merchant_normalized:
            tx.merchant_normalized = normalize_merchant_key(merchant_normalized)

        # Optional 1-tap transfer linking in HITL
        transfer_group_id = tx.transfer_group_id
        if link_transfer_tx_id is not None:
            partner = (
                await session.execute(
                    select(Transaction).where(Transaction.id == link_transfer_tx_id)
                )
            ).scalar_one_or_none()
            if partner is None:
                raise ValueError(f"Partner transaction not found: {link_transfer_tx_id}")
            transfer_group_id = partner.transfer_group_id or tx.transfer_group_id or uuid.uuid4()
            tx.transfer_group_id = transfer_group_id
            tx.tx_type = "transfer"
            partner.transfer_group_id = transfer_group_id
            partner.tx_type = "transfer"
            partner.status = "auto_confirmed"
            if target_cat is None:
                tr_cat = (
                    await session.execute(
                        select(Category).where(
                            Category.slug == "internal_transfer",
                            Category.user_id.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                if tr_cat is not None:
                    target_cat = tr_cat
                    tx.category_id = tr_cat.id
                    partner.category_id = tr_cat.id

        tx.status = "auto_confirmed"
        tx.confidence_score = 1.0
        meta = dict(tx.metadata_json or {})
        meta["hitl_reviewed_at"] = datetime.now(UTC).isoformat()
        meta["hitl_corrected"] = target_cat is not None and prior_cat_id != target_cat.id
        meta["hitl_confirmed"] = True
        tx.metadata_json = meta
        await session.flush()

        # Immediately upsert pgvector `category_memory`
        memory_id: uuid.UUID | None = None
        confirm_count = 0
        rule_suggestion: RuleSuggestion | None = None
        created_rule_id: uuid.UUID | None = None

        if target_cat is not None:
            merchant_key = normalize_merchant_key(
                tx.merchant_normalized or tx.merchant_raw_sanitized
            )
            emb_res = await self._gateway.embed([merchant_key], dimensions=768)
            vec = emb_res.embeddings[0]

            existing_mem = (
                await session.execute(
                    select(CategoryMemory).where(
                        CategoryMemory.user_id == user_id,
                        func.lower(CategoryMemory.merchant_text) == merchant_key.lower(),
                    )
                )
            ).scalar_one_or_none()

            if existing_mem is not None:
                if existing_mem.category_id == target_cat.id:
                    existing_mem.confirm_count += 1
                else:
                    existing_mem.category_id = target_cat.id
                    existing_mem.confirm_count = 1
                existing_mem.embedding = vec
                existing_mem.updated_at = datetime.now(UTC)
                await session.flush()
                memory_id = existing_mem.id
                confirm_count = existing_mem.confirm_count
            else:
                new_mem = CategoryMemory(
                    user_id=user_id,
                    merchant_text=merchant_key,
                    embedding=vec,
                    category_id=target_cat.id,
                    confirm_count=1,
                )
                session.add(new_mem)
                await session.flush()
                memory_id = new_mem.id
                confirm_count = 1

            # Check whether >= 2 consistent confirmations/corrections warrant a `user_rule`
            rule_suggestion = await self._build_rule_suggestion(
                session=session,
                user_id=user_id,
                merchant_key=merchant_key,
                target_cat=target_cat,
                tx_type=tx.tx_type,
                confirm_count=confirm_count,
            )

            if create_rule:
                created_rule_id = await self._create_or_get_rule(
                    session=session,
                    user_id=user_id,
                    merchant_key=merchant_key,
                    target_category_id=target_cat.id,
                    target_tx_type=tx.tx_type,
                )

        return HITLFeedbackResult(
            transaction_id=tx.id,
            status=tx.status,
            tx_type=tx.tx_type,
            category_id=tx.category_id,
            category_slug=target_cat.slug if target_cat else None,
            transfer_group_id=transfer_group_id,
            memory_id=memory_id,
            memory_confirm_count=confirm_count,
            rule_suggestion=rule_suggestion,
            created_rule_id=created_rule_id,
        )

    async def _build_rule_suggestion(
        self,
        *,
        session: AsyncSession,
        user_id: uuid.UUID,
        merchant_key: str,
        target_cat: Category,
        tx_type: str,
        confirm_count: int,
    ) -> RuleSuggestion:
        if confirm_count < 2:
            return RuleSuggestion(
                should_suggest=False,
                confirm_count=confirm_count,
                merchant_pattern=merchant_key,
                target_category_id=target_cat.id,
                target_category_slug=target_cat.slug,
                target_tx_type=tx_type,
            )

        # Check if an equivalent UserRule already exists
        existing_rules = list(
            (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
            .scalars()
            .all()
        )
        for rule in existing_rules:
            cond = rule.match_condition_json or {}
            pat = str(cond.get("merchant_contains") or cond.get("merchant_exact") or "").lower()
            if pat == merchant_key.lower() and rule.target_category_id == target_cat.id:
                return RuleSuggestion(
                    should_suggest=False,
                    confirm_count=confirm_count,
                    merchant_pattern=merchant_key,
                    target_category_id=target_cat.id,
                    target_category_slug=target_cat.slug,
                    target_tx_type=tx_type,
                    reason="equivalent_rule_already_exists",
                )

        return RuleSuggestion(
            should_suggest=True,
            confirm_count=confirm_count,
            merchant_pattern=merchant_key,
            target_category_id=target_cat.id,
            target_category_slug=target_cat.slug,
            target_tx_type=tx_type,
            match_condition_json={"merchant_contains": merchant_key},
            reason=(
                f"You confirmed '{merchant_key}' as '{target_cat.name_en}' {confirm_count} times. "
                "Create a $0 explicit rule to auto-categorize it instantly?"
            ),
        )

    async def _create_or_get_rule(
        self,
        *,
        session: AsyncSession,
        user_id: uuid.UUID,
        merchant_key: str,
        target_category_id: uuid.UUID,
        target_tx_type: str | None,
    ) -> uuid.UUID:
        existing_rules = list(
            (await session.execute(select(UserRule).where(UserRule.user_id == user_id)))
            .scalars()
            .all()
        )
        for rule in existing_rules:
            cond = rule.match_condition_json or {}
            pat = str(cond.get("merchant_contains") or "").lower()
            if pat == merchant_key.lower() and rule.target_category_id == target_category_id:
                return rule.id

        new_rule = UserRule(
            user_id=user_id,
            match_condition_json={"merchant_contains": merchant_key},
            target_category_id=target_category_id,
            target_tx_type=target_tx_type,
            priority=50,
        )
        session.add(new_rule)
        await session.flush()
        return new_rule.id

    async def seed_category_memory_batch(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        entries: list[tuple[str, uuid.UUID]],
        max_entries: int = 40,
    ) -> int:
        """Seed `pgvector` category_memory from imported historical transactions (Day-1 memory)."""
        deduped: list[tuple[str, uuid.UUID]] = []
        seen_keys: set[str] = set()
        for raw_merchant, cat_id in entries:
            m_key = normalize_merchant_key(raw_merchant)
            low = m_key.lower()
            if not m_key or low in seen_keys:
                continue
            seen_keys.add(low)
            deduped.append((m_key, cat_id))
            if len(deduped) >= max_entries:
                break

        if not deduped:
            return 0

        existing_rows = list(
            (
                await session.execute(
                    select(CategoryMemory).where(CategoryMemory.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )
        existing_by_lower = {m.merchant_text.lower(): m for m in existing_rows}
        to_insert = [(m, cid) for m, cid in deduped if m.lower() not in existing_by_lower]
        if not to_insert:
            return 0

        emb_res = await self._gateway.embed([m for m, _ in to_insert], dimensions=768)
        if len(emb_res.embeddings) != len(to_insert):
            return 0

        seeded = 0
        for (m_key, cat_id), vec in zip(to_insert, emb_res.embeddings, strict=True):
            session.add(
                CategoryMemory(
                    user_id=user_id,
                    merchant_text=m_key,
                    embedding=vec,
                    category_id=cat_id,
                    confirm_count=1,
                )
            )
            seeded += 1
        await session.flush()
        return seeded
