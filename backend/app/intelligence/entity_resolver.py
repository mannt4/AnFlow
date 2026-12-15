"""Copilot v2 Hybrid Cross-Lingual Entity Resolver & Unified Merchant Entity Memory.

Combines 4 deterministic + semantic signals strictly inside PostgreSQL RLS:
1. User-taught `merchant_entity_memory` (`source = 'user_taught'`) & `user_rules` (highest
   authority).
2. `$0` Multilingual `brand_lexicon` canonical brand & alias expansion (VN/Romaji/EN <-> JP/Zengin).
3. Full-ledger SQL-grouped distinct descriptor & account scan (zero 500-row truncation cap).
4. Multilingual `pgvector` cosine similarity search (`gemini-embedding-001`, 768-dim).
5. Strict Negative-Alias filtering (`excluded_brands_json`) so user exclusions like
   `松屋銀座 != Matsuya` are never re-merged by lexical or vector retrieval.
"""

from __future__ import annotations

import math
import re
import unicodedata
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Account, Category, MerchantEntityMemory, Transaction, UserRule
from app.ingestion.zengin import normalize_zengin_descriptor
from app.intelligence.brand_lexicon import (
    _CARD_BILLING_GUARD_RE,
    expand_brand_aliases,
    get_brand_aliases,
    get_child_brands,
    lookup_canonical_brand,
)
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import BYOKConfig

EntityMemorySource = Literal["user_taught", "brand_lexicon", "llm_ingestion", "backfill"]
MatchReason = Literal[
    "user_taught",
    "user_rule",
    "canonical_brand",
    "brand_lexicon",
    "lexical",
    "account_match",
    "pgvector_semantic",
]

_SOURCE_PRIORITY: dict[str, int] = {
    "user_taught": 100,
    "brand_lexicon": 60,
    "llm_ingestion": 40,
    "backfill": 30,
}

# Category concept synonyms (VN/EN/JP) to assist concept-level entity/category resolution
_CATEGORY_CONCEPT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "convenience_store": (
        "konbini",
        "cua hang tien loi",
        "convenience store",
        "コンビニ",
        "combini",
    ),
    "groceries": ("sieu thi", "di cho", "supermarket", "groceries", "grocery", "スーパー"),
    "food_dining": (
        "an uong",
        "nha hang",
        "quan an",
        "dining",
        "restaurant",
        "food",
        "外食",
        "飲食",
    ),
    "utilities": (
        "dien nuoc",
        "tien nuoc",
        "tien dien",
        "tien gas",
        "vien thong",
        "utilities",
        "水道",
        "電気",
        "ガス",
    ),
    "transport": ("tau dien", "di chuyen", "tau xe", "transit", "train", "bus", "交通", "電車"),
    "housing_rent": ("tien nha", "nha o", "rent", "家賃"),
    "subscriptions": ("goi dang ky", "dinh ky", "subscription", "サブスク"),
    "ewallet_topup": ("nap vi", "bo vao vi", "top up", "top-up", "topup", "charge", "チャージ"),
    "card_repayment": (
        "tra no the",
        "thanh toan the",
        "tra the tin dung",
        "card repayment",
        "カード引落",
    ),
    "salary": ("luong", "tien luong", "salary", "payroll", "給与", "給料"),
    "refund_cashback": ("hoan tien", "refund", "cashback", "返金", "キャッシュバック"),
}


class MatchedRawMerchant(BaseModel):
    """One raw ledger descriptor matched during entity resolution."""

    merchant_raw: str
    merchant_normalized: str | None = None
    canonical_brand: str | None = None
    display_label: str | None = None
    tx_count: int = 0
    observed_tx_types: list[str] = Field(default_factory=list)
    observed_categories: list[str] = Field(default_factory=list)
    observed_accounts: list[str] = Field(default_factory=list)
    match_reason: MatchReason
    similarity: float | None = None


class ResolvedEntityCluster(BaseModel):
    """Logical entity group aggregating one or more raw statement descriptors."""

    cluster_label: str
    canonical_brand: str | None = None
    total_tx_count: int = 0
    observed_tx_types: list[str] = Field(default_factory=list)
    observed_categories: list[str] = Field(default_factory=list)
    matched_raw_merchants: list[MatchedRawMerchant] = Field(default_factory=list)


class EntityResolutionResult(BaseModel):
    """Structured output returned by `resolve_entities` to the ReAct agent."""

    query: str
    expanded_variants: list[str] = Field(default_factory=list)
    resolved_canonical_brands: list[str] = Field(default_factory=list)
    matched_category_slugs: list[str] = Field(default_factory=list)
    matched_accounts: list[dict[str, Any]] = Field(default_factory=list)
    clusters: list[ResolvedEntityCluster] = Field(default_factory=list)
    all_matched_raw_merchants: list[str] = Field(default_factory=list)
    excluded_by_user_rule: list[str] = Field(default_factory=list)
    total_matched_tx_count: int = 0
    diagnostic_hint: str | None = None


def fold_vi_ascii(text: str) -> str:
    """Fold Unicode text (NFKC + strip diacritics + đ->d) for accent-insensitive VN/EN matching."""
    nfkc = unicodedata.normalize("NFKC", text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", nfkc)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip().lower()


def normalize_entity_key(merchant: str) -> str:
    """Canonical key for `merchant_entity_memory` (NFKC + Zengin Katakana + collapsed spaces)."""
    nfkc = unicodedata.normalize("NFKC", (merchant or "").strip())
    z = normalize_zengin_descriptor(nfkc)
    # Prefer normalized_for_matching if non-empty, else NFKC string
    base = z.normalized_for_matching.strip() or nfkc
    return re.sub(r"\s+", " ", base).strip().lower()[:255]


def build_entity_embedding_text(
    *,
    merchant_raw: str,
    canonical_brand: str | None = None,
    display_label: str | None = None,
    aliases: list[str] | None = None,
    semantic_note: str | None = None,
    category_slug: str | None = None,
) -> str:
    """Build compact multilingual text for 768-dim `gemini-embedding-001` indexing."""
    parts: list[str] = [unicodedata.normalize("NFKC", merchant_raw).strip()]
    if canonical_brand and canonical_brand.strip():
        parts.append(canonical_brand.strip())
    if display_label and display_label.strip():
        parts.append(display_label.strip())
    if aliases:
        clean_aliases = [str(a).strip() for a in aliases if str(a).strip()][:8]
        if clean_aliases:
            parts.append(", ".join(clean_aliases))
    if semantic_note and semantic_note.strip():
        parts.append(semantic_note.strip()[:160])
    if category_slug and category_slug.strip():
        parts.append(f"category:{category_slug.strip()}")
    return " | ".join(dict.fromkeys(p for p in parts if p))[:500]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _merge_unique_ci(existing: list[str], additions: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for item in [*existing, *additions]:
        clean = str(item or "").strip()
        if not clean:
            continue
        low = clean.lower()
        if low not in seen:
            seen[low] = clean
    return list(seen.values())


def _token_safe_match(needle: str, haystack: str) -> bool:
    """Match needle inside haystack with word-boundary safety for short ASCII tokens."""
    n = needle.strip().lower()
    h = haystack.lower()
    if not n or not h:
        return False
    if len(n) <= 2 and n.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", h))
    if n.isascii() and n.isalnum() and len(n) <= 4:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", h))
    return n in h


class MerchantEntityResolver:
    """Hybrid Write-Time + Query-Time Cross-Lingual Entity Resolver under PostgreSQL RLS."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        gateway: LLMGateway | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._gateway = gateway or get_llm_gateway()

    async def upsert_entity_memory(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        merchant_raw: str,
        canonical_brand: str | None = None,
        display_label: str | None = None,
        aliases: list[str] | None = None,
        add_excluded_brands: list[str] | None = None,
        remove_excluded_brands: list[str] | None = None,
        semantic_note: str | None = None,
        category_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        tx_type_hint: str | None = None,
        source: EntityMemorySource = "llm_ingestion",
        confidence: float = 0.90,
        embedding: list[float] | None = None,
        byok: BYOKConfig | None = None,
    ) -> MerchantEntityMemory:
        """Upsert one `merchant_entity_memory` row respecting `user_taught` priority."""
        m_key = normalize_entity_key(merchant_raw)
        if not m_key:
            raise ValueError("merchant_raw cannot be empty")

        existing = (
            await session.execute(
                select(MerchantEntityMemory).where(
                    MerchantEntityMemory.user_id == user_id,
                    MerchantEntityMemory.merchant_key == m_key,
                )
            )
        ).scalar_one_or_none()

        now_utc = datetime.now(UTC)
        clean_aliases = _merge_unique_ci([], [*(aliases or []), merchant_raw.strip()])
        clean_excl_add = [str(b).strip() for b in (add_excluded_brands or []) if str(b).strip()]
        clean_excl_rem = {
            str(b).strip().lower() for b in (remove_excluded_brands or []) if str(b).strip()
        }

        if existing is not None:
            existing_prio = _SOURCE_PRIORITY.get(existing.source, 0)
            new_prio = _SOURCE_PRIORITY.get(source, 0)
            can_override = new_prio >= existing_prio

            merged_aliases = _merge_unique_ci(list(existing.aliases_json or []), clean_aliases)
            merged_excl = _merge_unique_ci(
                list(existing.excluded_brands_json or []), clean_excl_add
            )
            if clean_excl_rem:
                merged_excl = [b for b in merged_excl if b.lower() not in clean_excl_rem]
            excl_low = {b.lower() for b in merged_excl}

            if can_override:
                if canonical_brand is not None:
                    existing.canonical_brand = canonical_brand.strip()[:120] or None
                if display_label is not None:
                    existing.display_label = display_label.strip()[:160] or None
                if semantic_note is not None:
                    existing.semantic_note = semantic_note.strip()[:500] or None
                if category_id is not None:
                    existing.category_id = category_id
                if tx_type_hint in ("expense", "income", "transfer", "refund", "adjustment"):
                    existing.tx_type_hint = tx_type_hint
                existing.source = source
                existing.confidence = max(0.0, min(1.0, float(confidence)))
            else:
                # Never overwrite `user_taught` fields; only backfill missing brand/aliases
                if not existing.canonical_brand and canonical_brand:
                    cand = canonical_brand.strip()[:120]
                    if cand.lower() not in excl_low:
                        existing.canonical_brand = cand

            # If current canonical_brand was explicitly excluded, clear it immediately!
            if existing.canonical_brand and existing.canonical_brand.lower() in excl_low:
                existing.canonical_brand = None

            existing.aliases_json = merged_aliases
            existing.excluded_brands_json = merged_excl
            existing.updated_at = now_utc

            if embedding is not None:
                existing.embedding = embedding
            else:
                emb_text = build_entity_embedding_text(
                    merchant_raw=merchant_raw,
                    canonical_brand=existing.canonical_brand,
                    display_label=existing.display_label,
                    aliases=merged_aliases,
                    semantic_note=existing.semantic_note,
                    category_slug=category_slug,
                )
                emb_res = await self._gateway.embed([emb_text], dimensions=768, byok=byok)
                existing.embedding = emb_res.embeddings[0]

            await session.flush()
            return existing

        # Insert fresh row
        merged_excl = _merge_unique_ci([], clean_excl_add)
        excl_low = {b.lower() for b in merged_excl}
        eff_brand = (
            canonical_brand.strip()[:120] if canonical_brand and canonical_brand.strip() else None
        )
        if eff_brand and eff_brand.lower() in excl_low:
            eff_brand = None

        if embedding is None:
            emb_text = build_entity_embedding_text(
                merchant_raw=merchant_raw,
                canonical_brand=eff_brand,
                display_label=display_label,
                aliases=clean_aliases,
                semantic_note=semantic_note,
                category_slug=category_slug,
            )
            emb_res = await self._gateway.embed([emb_text], dimensions=768, byok=byok)
            vec = emb_res.embeddings[0]
        else:
            vec = embedding

        row = MerchantEntityMemory(
            id=uuid.uuid4(),
            user_id=user_id,
            merchant_key=m_key,
            canonical_brand=eff_brand,
            display_label=display_label.strip()[:160]
            if display_label and display_label.strip()
            else None,
            aliases_json=clean_aliases,
            excluded_brands_json=merged_excl,
            semantic_note=semantic_note.strip()[:500]
            if semantic_note and semantic_note.strip()
            else None,
            category_id=category_id,
            tx_type_hint=tx_type_hint
            if tx_type_hint in ("expense", "income", "transfer", "refund", "adjustment")
            else None,
            embedding=vec,
            source=source,
            confidence=max(0.0, min(1.0, float(confidence))),
            updated_at=now_utc,
        )
        session.add(row)
        await session.flush()
        return row

    async def resolve_entities(
        self,
        *,
        user_id: uuid.UUID,
        query: str,
        query_variants: list[str] | None = None,
        category_hint: str | None = None,
        tx_types: list[str] | None = None,
        include_trip_accounts: bool = True,
    ) -> EntityResolutionResult:
        """Resolve a multilingual query into exact raw ledger descriptors & entity clusters."""
        raw_query = (query or "").strip()
        if not raw_query:
            return EntityResolutionResult(
                query="",
                diagnostic_hint="Empty query provided to resolve_entities.",
            )

        raw_variants = [v.strip() for v in (query_variants or []) if v and v.strip()]
        search_terms = list(dict.fromkeys([raw_query, *raw_variants]))
        folded_terms = [fold_vi_ascii(t) for t in search_terms if fold_vi_ascii(t)]

        # Signal 2 (Pre-DB, $0): Canonical brand & multilingual lexicon expansion
        primary_brand, primary_aliases = expand_brand_aliases(raw_query)
        target_brands: list[str] = []
        expanded_patterns: list[str] = []
        if primary_brand:
            target_brands.append(primary_brand)
            expanded_patterns.extend(primary_aliases)
        else:
            for var in raw_variants:
                b_name, b_aliases = expand_brand_aliases(var)
                if b_name and b_name not in target_brands:
                    target_brands.append(b_name)
                    expanded_patterns.extend(b_aliases)

        # ADR-002 v2.1: Inclusive downward expansion from parent brand -> child sub-brands
        # (e.g. "Amazon" includes "Amazon Prime"; never expands child -> parent or card traps!)
        for b in list(target_brands):
            for child_b in get_child_brands(b):
                if child_b not in target_brands:
                    target_brands.append(child_b)
                    expanded_patterns.extend(get_brand_aliases(child_b))

        all_patterns = list(dict.fromkeys([*search_terms, *expanded_patterns]))
        target_brands_low = {b.lower() for b in target_brands}

        # Category concept hints (VN/EN/JP)
        matched_cat_slugs: list[str] = []
        if category_hint and category_hint.strip():
            matched_cat_slugs.append(category_hint.strip().lower())
        for slug, synonyms in _CATEGORY_CONCEPT_SYNONYMS.items():
            if slug not in matched_cat_slugs and any(
                syn in ft or ft in syn for ft in folded_terms for syn in synonyms if len(ft) >= 3
            ):
                matched_cat_slugs.append(slug)

        allowed_tx_types = (
            {t.strip().lower() for t in tx_types if t and t.strip()} if tx_types else None
        )

        # Query DB strictly under readonly RLS session (full-ledger SQL GROUP BY — NO 500 cap!)
        async with self._db.readonly_tenant_session(user_id) as session:
            categories = list((await session.execute(select(Category))).scalars().all())
            cat_by_id = {c.id: c for c in categories}
            accounts = list(
                (await session.execute(select(Account).order_by(Account.created_at.asc())))
                .scalars()
                .all()
            )
            acct_by_id = {a.id: a for a in accounts}
            entity_memories = list(
                (
                    await session.execute(
                        select(MerchantEntityMemory).where(MerchantEntityMemory.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            )
            user_rules = list(
                (
                    await session.execute(
                        select(UserRule)
                        .where(UserRule.user_id == user_id)
                        .order_by(UserRule.priority.asc())
                    )
                )
                .scalars()
                .all()
            )

            # Distinct ledger descriptors aggregated in PostgreSQL across ALL history
            stmt = (
                select(
                    Transaction.merchant_raw_sanitized,
                    Transaction.merchant_normalized,
                    Transaction.canonical_brand,
                    Transaction.tx_type,
                    Transaction.currency_original,
                    Transaction.category_id,
                    Transaction.account_id,
                    func.count(Transaction.id).label("tx_count"),
                )
                .where(Transaction.status != "merged_duplicate")
                .group_by(
                    Transaction.merchant_raw_sanitized,
                    Transaction.merchant_normalized,
                    Transaction.canonical_brand,
                    Transaction.tx_type,
                    Transaction.currency_original,
                    Transaction.category_id,
                    Transaction.account_id,
                )
            )
            grouped_rows = (await session.execute(stmt)).all()

        # Index entity memory by normalized merchant_key
        mem_by_key: dict[str, MerchantEntityMemory] = {
            m.merchant_key.lower(): m for m in entity_memories
        }

        # Match accounts mentioned in query (e.g. "PayPay", "TPBank", "MUFG")
        matched_accounts: list[dict[str, Any]] = []
        matched_acct_ids: set[uuid.UUID] = set()
        for acct in accounts:
            if (
                not include_trip_accounts
                and getattr(acct, "usage_mode", "daily") == "occasional_trip"
            ):
                continue
            acct_blob = fold_vi_ascii(f"{acct.name} {acct.institution or ''}")
            if any(
                _token_safe_match(fold_vi_ascii(p), acct_blob)
                or (len(acct_blob) >= 3 and acct_blob in fold_vi_ascii(p))
                for p in all_patterns
            ):
                matched_acct_ids.add(acct.id)
                matched_accounts.append(
                    {
                        "id": str(acct.id),
                        "name": acct.name,
                        "institution": acct.institution,
                        "account_type": acct.account_type,
                        "currency": acct.currency.upper(),
                        "usage_mode": getattr(acct, "usage_mode", "daily"),
                    }
                )

        # Signal 1: Direct matches inside `merchant_entity_memory` (user_taught & aliases)
        mem_direct_hits: dict[str, tuple[MatchReason, MerchantEntityMemory]] = {}
        for mem in entity_memories:
            # Never let a different known brand (e.g. "Matsuya Ginza") hijack an already-resolved
            # canonical target brand (e.g. "Matsuya") via substring overlap!
            if (
                target_brands_low
                and mem.source != "user_taught"
                and mem.canonical_brand
                and mem.canonical_brand.lower() not in target_brands_low
            ):
                continue

            fields = [
                mem.merchant_key,
                mem.canonical_brand or "",
                mem.display_label or "",
                mem.semantic_note or "",
                *[str(a) for a in (mem.aliases_json or [])],
            ]
            folded_blob = " | ".join(fold_vi_ascii(f) for f in fields if f)
            raw_blob = " | ".join(unicodedata.normalize("NFKC", f).lower() for f in fields if f)
            hit_direct = False
            if mem.canonical_brand and mem.canonical_brand.lower() in target_brands_low:
                hit_direct = True
            else:
                for p in all_patterns:
                    p_nfkc = unicodedata.normalize("NFKC", p).strip().lower()
                    p_fold = fold_vi_ascii(p)
                    if (p_nfkc and _token_safe_match(p_nfkc, raw_blob)) or (
                        p_fold and _token_safe_match(p_fold, folded_blob)
                    ):
                        hit_direct = True
                        break
            if hit_direct:
                reason: MatchReason = (
                    "user_taught" if mem.source == "user_taught" else "canonical_brand"
                )
                mem_direct_hits[mem.merchant_key.lower()] = (reason, mem)
                if (
                    mem.canonical_brand
                    and mem.canonical_brand not in target_brands
                    and (mem.source == "user_taught" or not target_brands_low)
                ):
                    target_brands.append(mem.canonical_brand)
                    target_brands_low.add(mem.canonical_brand.lower())

        # Signal 4: Multilingual pgvector cosine search on `merchant_entity_memory` (if populated)
        pgvector_hits: dict[str, float] = {}
        if entity_memories:
            try:
                emb_res = await self._gateway.embed([raw_query], dimensions=768)
                q_vec = emb_res.embeddings[0]
                for mem in entity_memories:
                    if mem.embedding is None:
                        continue
                    sim = _cosine_similarity(q_vec, [float(x) for x in mem.embedding])
                    if sim >= 0.72:
                        pgvector_hits[mem.merchant_key.lower()] = round(sim, 4)
            except Exception:
                # Never fail deterministic retrieval if embedding provider has transient outage
                pgvector_hits = {}

        # Query-level card intent check (avoid merging AEON Card repayment when asking AEON grocery)
        query_mentions_card = bool(_CARD_BILLING_GUARD_RE.search(raw_query))
        query_mentions_ginza_or_dept = bool(
            re.search(
                r"(?:ginza|asakusa|銀座|浅草|department|trung tâm thương mại)",
                raw_query,
                re.IGNORECASE,
            )
        )

        def _scan_grouped_rows(
            filter_tx_types: set[str] | None,
        ) -> tuple[list[MatchedRawMerchant], list[str]]:
            # Fold distinct ledger rows by `merchant_raw_sanitized`
            raw_stats: dict[str, dict[str, Any]] = {}
            for row in grouped_rows:
                m_raw = str(row.merchant_raw_sanitized)
                m_norm = row.merchant_normalized
                acct = acct_by_id.get(row.account_id) if row.account_id else None
                if (
                    not include_trip_accounts
                    and acct is not None
                    and getattr(acct, "usage_mode", "daily") == "occasional_trip"
                ):
                    continue
                if filter_tx_types and str(row.tx_type).lower() not in filter_tx_types:
                    continue

                entry = raw_stats.setdefault(
                    m_raw,
                    {
                        "merchant_raw": m_raw,
                        "merchant_normalized": m_norm,
                        "canonical_brand": row.canonical_brand,
                        "currency": str(row.currency_original or "JPY").upper(),
                        "tx_count": 0,
                        "tx_types": set(),
                        "categories": set(),
                        "accounts": set(),
                        "account_ids": set(),
                    },
                )
                entry["tx_count"] += int(row.tx_count or 0)
                entry["tx_types"].add(str(row.tx_type))
                if row.canonical_brand and not entry["canonical_brand"]:
                    entry["canonical_brand"] = row.canonical_brand
                if row.category_id and row.category_id in cat_by_id:
                    entry["categories"].add(cat_by_id[row.category_id].slug)
                if acct is not None:
                    entry["accounts"].add(acct.name)
                    entry["account_ids"].add(acct.id)

            found: list[MatchedRawMerchant] = []
            excluded: list[str] = []

            for m_raw, info in raw_stats.items():
                m_key = normalize_entity_key(m_raw)
                mem = mem_by_key.get(m_key)

                # Determine effective canonical brand (user_taught memory > DB column > $0 brand
                # lexicon)
                eff_brand: str | None = None
                display_label: str | None = None
                if mem is not None:
                    display_label = mem.display_label
                    if mem.source == "user_taught" and mem.canonical_brand:
                        eff_brand = mem.canonical_brand
                if not eff_brand and info["canonical_brand"]:
                    eff_brand = str(info["canonical_brand"])
                if not eff_brand:
                    dominant_tt = (
                        next(iter(info["tx_types"])) if len(info["tx_types"]) == 1 else None
                    )
                    lex_hit = lookup_canonical_brand(
                        m_raw, currency=info["currency"], tx_type=dominant_tt
                    )
                    if lex_hit is not None:
                        eff_brand = lex_hit.canonical_brand

                # STRICT Negative-Alias Filter (user explicitly excluded this merchant from target
                # brand)
                excl_brands_low = {
                    str(b).strip().lower()
                    for b in ((mem.excluded_brands_json if mem else None) or [])
                    if str(b).strip()
                }
                if excl_brands_low and (
                    bool(excl_brands_low & target_brands_low)
                    or fold_vi_ascii(raw_query) in {fold_vi_ascii(b) for b in excl_brands_low}
                ):
                    excluded.append(m_raw)
                    continue

                # Negative-Trap Specificity Guards:
                # 1) Never match Matsuya Ginza / Asakusa when target is Matsuya dining (and vice
                # versa!)
                if "matsuya" in target_brands_low and not query_mentions_ginza_or_dept:
                    if eff_brand and eff_brand.lower() in ("matsuya ginza", "matsuya asakusa"):
                        continue
                    if re.search(
                        r"松屋銀座|松屋浅草|matsuya\s*(?:ginza|asakusa)", m_raw, re.IGNORECASE
                    ):
                        continue
                if "matsuya ginza" in target_brands_low:
                    if eff_brand and eff_brand.lower() == "matsuya":
                        continue
                    if not re.search(r"松屋銀座|matsuya\s*ginza", m_raw, re.IGNORECASE):
                        continue
                # 2) Never match AEON Card repayment when user asks about AEON grocery (unless card
                # asked)
                if (
                    "aeon" in target_brands_low
                    and not query_mentions_card
                    and (
                        (eff_brand and eff_brand.lower() == "aeon card")
                        or _CARD_BILLING_GUARD_RE.search(m_raw)
                    )
                ):
                    continue
                # 3) Never match PayPay Card repayment when asking about PayPay wallet unless card
                # asked
                if (
                    "paypay" in target_brands_low
                    and not query_mentions_card
                    and eff_brand
                    and eff_brand.lower() == "paypay card"
                ):
                    continue

                match_reason: MatchReason | None = None
                sim_score: float | None = None

                # Check Signal 1: Direct user_taught / entity memory match
                if m_key in mem_direct_hits:
                    match_reason = mem_direct_hits[m_key][0]
                # Check Signal 1b: user_rules targeting this merchant whose category/pattern matches
                if match_reason is None and user_rules:
                    for rule in user_rules:
                        cond = rule.match_condition_json or {}
                        pat_text = str(
                            cond.get("merchant_contains") or cond.get("merchant_exact") or ""
                        )
                        if pat_text and pat_text.lower() in m_raw.lower():
                            r_cat = (
                                cat_by_id.get(rule.target_category_id)
                                if rule.target_category_id
                                else None
                            )
                            if r_cat and r_cat.slug in matched_cat_slugs:
                                match_reason = "user_rule"
                                break
                # Check Signal 2: Canonical brand match (DB or live $0 lexicon)
                if match_reason is None and eff_brand and eff_brand.lower() in target_brands_low:
                    match_reason = "canonical_brand" if info["canonical_brand"] else "brand_lexicon"
                # Check Signal 3: Normalized lexical match across raw + normalized + Zengin
                if match_reason is None:
                    z = normalize_zengin_descriptor(m_raw)
                    raw_hay = " ".join(
                        [
                            unicodedata.normalize("NFKC", m_raw).lower(),
                            unicodedata.normalize(
                                "NFKC", info["merchant_normalized"] or ""
                            ).lower(),
                            z.normalized_for_matching.lower(),
                        ]
                    )
                    fold_hay = fold_vi_ascii(raw_hay)
                    for p in all_patterns:
                        p_nfkc = unicodedata.normalize("NFKC", p).strip().lower()
                        p_fold = fold_vi_ascii(p)
                        if (p_nfkc and _token_safe_match(p_nfkc, raw_hay)) or (
                            p_fold and _token_safe_match(p_fold, fold_hay)
                        ):
                            # Guard: do not match another distinct canonical brand via loose lexical
                            # hit
                            if (
                                target_brands_low
                                and eff_brand
                                and eff_brand.lower() not in target_brands_low
                                and not (p_nfkc in m_raw.lower() and p == raw_query)
                            ):
                                continue
                            match_reason = "lexical"
                            break
                # Check Signal 4: pgvector multilingual semantic similarity
                # Don't let vector match override a strictly conflicting known canonical brand
                if (
                    match_reason is None
                    and m_key in pgvector_hits
                    and not (
                        target_brands_low
                        and eff_brand
                        and eff_brand.lower() not in target_brands_low
                    )
                ):
                    match_reason = "pgvector_semantic"
                    sim_score = pgvector_hits[m_key]

                if match_reason is not None:
                    found.append(
                        MatchedRawMerchant(
                            merchant_raw=m_raw,
                            merchant_normalized=info["merchant_normalized"],
                            canonical_brand=eff_brand,
                            display_label=display_label,
                            tx_count=info["tx_count"],
                            observed_tx_types=sorted(info["tx_types"]),
                            observed_categories=sorted(info["categories"]),
                            observed_accounts=sorted(info["accounts"]),
                            match_reason=match_reason,
                            similarity=sim_score,
                        )
                    )
            return found, excluded

        # Evaluate with caller's tx_types first; if 0 matches, auto-widen across ALL tx_types
        # so discovery never hides e.g. remittances ("chuyển tiền DCOM") stored as `expense`!
        matched_merchants, excluded_by_user_rule = _scan_grouped_rows(allowed_tx_types)
        widened_from_tx_types = False
        if not matched_merchants and allowed_tx_types:
            widened_found, widened_excl = _scan_grouped_rows(None)
            if widened_found:
                matched_merchants = widened_found
                excluded_by_user_rule = widened_excl
                widened_from_tx_types = True

        # Group matched raw merchants into clean clusters
        cluster_buckets: dict[str, list[MatchedRawMerchant]] = defaultdict(list)
        for mm in matched_merchants:
            c_key = mm.display_label or mm.canonical_brand or mm.merchant_raw
            cluster_buckets[c_key].append(mm)

        clusters: list[ResolvedEntityCluster] = []
        for c_label, items in cluster_buckets.items():
            items.sort(key=lambda x: x.tx_count, reverse=True)
            brands = [x.canonical_brand for x in items if x.canonical_brand]
            c_brand = brands[0] if brands else None
            obs_tt = sorted({tt for x in items for tt in x.observed_tx_types})
            obs_cats = sorted({cat for x in items for cat in x.observed_categories})
            clusters.append(
                ResolvedEntityCluster(
                    cluster_label=c_label,
                    canonical_brand=c_brand,
                    total_tx_count=sum(x.tx_count for x in items),
                    observed_tx_types=obs_tt,
                    observed_categories=obs_cats,
                    matched_raw_merchants=items,
                )
            )
        clusters.sort(key=lambda c: c.total_tx_count, reverse=True)

        all_raw = [mm.merchant_raw for c in clusters for mm in c.matched_raw_merchants]
        total_cnt = sum(c.total_tx_count for c in clusters)
        resolved_brands = list(
            dict.fromkeys(
                [*(c.canonical_brand for c in clusters if c.canonical_brand), *target_brands]
            )
        )

        # Construct helpful diagnostic hint for the ReAct loop
        hint_parts: list[str] = []
        if not clusters and not matched_accounts and not matched_cat_slugs:
            hint_parts.append(
                "No ledger merchants matched this query. Consider expanding Japanese "
                "Kanji/Katakana/Zengin "
                "variants, checking category_slugs, or verifying whether the user needs to teach "
                "this merchant."
            )
        else:
            all_obs_tt = sorted({tt for c in clusters for tt in c.observed_tx_types})
            if widened_from_tx_types and allowed_tx_types:
                hint_parts.append(
                    f"No rows matched under tx_types={sorted(allowed_tx_types)}, so discovery "
                    "widened "
                    f"across ALL tx_types and found rows with observed_tx_types={all_obs_tt}. "
                    "Pass those EXACT observed_tx_types into query_ledger!"
                )
            elif "transfer" in all_obs_tt:
                hint_parts.append(
                    "Observed tx_type='transfer' rows (e.g. ewallet_topup / card_repayment); "
                    "pass tx_types=['transfer'] and dedup_transfer_pairs=true in query_ledger when "
                    "summing top-ups/transfers."
                )
            if excluded_by_user_rule:
                hint_parts.append(
                    f"Excluded {len(excluded_by_user_rule)} merchant(s) per user negative-alias "
                    "rule."
                )

        return EntityResolutionResult(
            query=raw_query,
            expanded_variants=all_patterns[:20],
            resolved_canonical_brands=resolved_brands,
            matched_category_slugs=matched_cat_slugs,
            matched_accounts=matched_accounts,
            clusters=clusters[:10],
            all_matched_raw_merchants=all_raw,
            excluded_by_user_rule=excluded_by_user_rule,
            total_matched_tx_count=total_cnt,
            diagnostic_hint=" ".join(hint_parts) if hint_parts else None,
        )
