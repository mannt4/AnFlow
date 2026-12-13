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

import re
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

    haystacks = [merchant_raw.lower()]
    if merchant_normalized:
        haystacks.append(merchant_normalized.lower())

    if "merchant_exact" in condition:
        target = str(condition["merchant_exact"]).strip().lower()
        if not any(h.strip() == target for h in haystacks):
            return False

    if "merchant_contains" in condition:
        needle = str(condition["merchant_contains"]).strip().lower()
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
        extraction_confidence: float = 0.90,
        override_category_slug: str | None = None,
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

        # Reuse confident specific category hint already produced by Pillar 1 LLM extraction
        # (avoids redundant 2nd LLM call when extraction LLM already classified a clear merchant)
        if (
            extraction_tier == "llm"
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
                reasoning="reused_pillar1_llm_category_hint",
            )

        # Universal JP/VN major chain lookup for $0 template/CSV extracts
        # (preserves $0 cost & <20ms latency on steady-state bank templates for known chains)
        if extraction_tier == "template":
            lowered_m = merchant_query.lower()
            for chain_token, slug in _UNIVERSAL_CHAIN_SLUGS:
                if chain_token in lowered_m and slug in cat_by_slug:
                    chain_cat = cat_by_slug[slug]
                    return ClassificationResult(
                        category_id=chain_cat.id,
                        category_slug=chain_cat.slug,
                        confidence=0.90,
                        status="auto_confirmed",
                        tier="universal_chain",
                        reasoning=f"universal_chain_match:{chain_token}",
                    )

        # ------------------------------------------------------------------
        # Tier 1: LLM Fallback with Confidence Calibration
        # ------------------------------------------------------------------
        return await self._classify_with_tier1_llm(
            merchant_text=merchant_query,
            amount=amount,
            currency=currency,
            tx_type=tx_type,
            cat_by_slug=cat_by_slug,
            threshold=threshold,
        )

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
                    f"Type: {tx_type}\n"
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
