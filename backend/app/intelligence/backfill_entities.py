"""2-Phase Idempotent Backfill for Copilot v2 Canonical Brands & pgvector Entity Memory.

Phase 1 ($0):
- Scans distinct `(merchant_raw_sanitized, currency_original, tx_type)` per user.
- Preserves any `source = 'user_taught'` rows untouched.
- Applies `brand_lexicon.lookup_canonical_brand(...)` and batch-updates
  `transactions.canonical_brand`.

Phase 2 (Batched Tier 1 Flash + Batched `gemini-embedding-001`):
- Packs remaining unresolved unique descriptors into PrivacyGate-scrubbed batches (20/call)
  to infer `canonical_brand` + multilingual aliases (~<$0.01 per 300 unique merchants).
- Batch-embeds all missing/stale `merchant_entity_memory` entries (64/call) under PostgreSQL RLS.

Usage:
    python -m app.intelligence.backfill_entities --user-id all --dry-run
    python -m app.intelligence.backfill_entities --user-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import Category, MerchantEntityMemory, Transaction, User
from app.intelligence.brand_lexicon import lookup_canonical_brand
from app.intelligence.entity_resolver import (
    MerchantEntityResolver,
    build_entity_embedding_text,
    normalize_entity_key,
)
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.types import BYOKConfig, ModelTier
from app.privacy.gate import PrivacyGate

logger = logging.getLogger(__name__)

_BACKFILL_SYSTEM_PROMPT = """\
You normalize personal-finance transaction merchant descriptors for Vietnamese residents living in
Japan.
For each item, infer:
1. `canonical_brand`: Clean, concise, language-neutral canonical brand or merchant name (e.g.
   "Matsuya",
   "7-Eleven", "PayPay", "TEPCO", "Suica", "Gyomu Super", "Matsuya Ginza"), or null if it is an
   opaque
   local store/person with no recognizable brand.
   CRITICAL: Keep distinct businesses strictly separate (e.g. "松屋銀座" -> "Matsuya Ginza", NEVER
   "Matsuya";
   "イオンカード" -> "AEON Card", NEVER "AEON").
2. `aliases`: 1 to 4 concise multilingual aliases (JP/EN/Romaji/VN) users might search by.
3. `short_note`: Brief 3-10 word description of what the merchant is (e.g. "Japanese beef bowl
   chain").

Return ONLY strict JSON matching `BatchedBrandNormalizationResponse`."""


class BrandNormalizationItem(BaseModel):
    item_id: str = Field(min_length=1, max_length=32)
    canonical_brand: str | None = Field(default=None, max_length=120)
    aliases: list[str] = Field(default_factory=list, max_length=6)
    short_note: str | None = Field(default=None, max_length=160)


class BatchedBrandNormalizationResponse(BaseModel):
    items: list[BrandNormalizationItem] = Field(default_factory=list)


class BackfillSummary(BaseModel):
    user_id: str
    dry_run: bool
    unique_descriptors_scanned: int = 0
    phase1_lexicon_matched: int = 0
    phase2_llm_matched: int = 0
    transactions_updated: int = 0
    p2p_outflows_normalized: int = 0
    entity_memories_upserted: int = 0
    skipped_user_taught: int = 0
    llm_calls: int = 0
    embedding_batches: int = 0
    estimated_cost_usd: Decimal = Field(default=Decimal("0.000000"))


class MerchantEntityBackfiller:
    """2-Phase idempotent backfill orchestrator strictly enforcing RLS and `user_taught` truth."""

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        gateway: LLMGateway | None = None,
        privacy_gate: PrivacyGate | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db = db or get_db_manager()
        self._gateway = gateway or get_llm_gateway()
        self._privacy = privacy_gate or PrivacyGate()
        self._resolver = MerchantEntityResolver(
            db=self._db, gateway=self._gateway, settings=self._settings
        )

    async def backfill_user(
        self,
        *,
        user_id: uuid.UUID,
        dry_run: bool = False,
        skip_llm: bool = False,
        llm_batch_size: int = 20,
        embed_batch_size: int = 64,
        byok: BYOKConfig | None = None,
    ) -> BackfillSummary:
        """Run Phase 1 ($0 Lexicon) + Phase 2 (Batched Flash + Embed) for a single user."""
        summary = BackfillSummary(user_id=str(user_id), dry_run=dry_run)

        async with self._db.tenant_session(user_id) as session:
            categories = {
                c.id: c for c in (await session.execute(select(Category))).scalars().all()
            }
            existing_mems = {
                m.merchant_key.lower(): m
                for m in (
                    await session.execute(
                        select(MerchantEntityMemory).where(MerchantEntityMemory.user_id == user_id)
                    )
                )
                .scalars()
                .all()
            }

            rows = (
                await session.execute(
                    select(
                        Transaction.merchant_raw_sanitized,
                        Transaction.currency_original,
                        Transaction.tx_type,
                        Transaction.category_id,
                    )
                    .where(Transaction.status != "merged_duplicate")
                    .distinct()
                )
            ).all()

            # Collapse by merchant_raw_sanitized (keeping representative currency/tx_type/category)
            by_raw: dict[str, dict[str, Any]] = {}
            for r in rows:
                m_raw = str(r.merchant_raw_sanitized or "").strip()
                if not m_raw:
                    continue
                if m_raw not in by_raw:
                    by_raw[m_raw] = {
                        "merchant_raw": m_raw,
                        "merchant_key": normalize_entity_key(m_raw),
                        "currency": str(r.currency_original or "JPY").upper(),
                        "tx_type": str(r.tx_type or "expense"),
                        "category_id": r.category_id,
                        "category_slug": categories[r.category_id].slug
                        if r.category_id in categories
                        else None,
                    }

            summary.unique_descriptors_scanned = len(by_raw)

            # Phase 1 ($0): Lexicon + respect existing `user_taught` memory
            resolved_plan: dict[str, dict[str, Any]] = {}
            llm_candidates: list[dict[str, Any]] = []

            for m_raw, meta in by_raw.items():
                m_key = meta["merchant_key"]
                existing = existing_mems.get(m_key)
                if existing is not None and existing.source == "user_taught":
                    summary.skipped_user_taught += 1
                    # Still ensure historical transactions get user_taught canonical_brand if
                    # missing
                    if existing.canonical_brand:
                        resolved_plan[m_raw] = {
                            "canonical_brand": existing.canonical_brand,
                            "aliases": list(existing.aliases_json or []),
                            "short_note": existing.semantic_note,
                            "source": "user_taught",
                            "skip_memory_upsert": True,
                            **meta,
                        }
                    continue

                lex_hit = lookup_canonical_brand(
                    m_raw, currency=meta["currency"], tx_type=meta["tx_type"]
                )
                if lex_hit is not None:
                    summary.phase1_lexicon_matched += 1
                    resolved_plan[m_raw] = {
                        "canonical_brand": lex_hit.canonical_brand,
                        "aliases": list(lex_hit.aliases),
                        "short_note": None,
                        "source": "brand_lexicon",
                        "skip_memory_upsert": False,
                        **meta,
                    }
                elif existing is not None and existing.source in ("backfill", "llm_ingestion"):
                    # Already backfilled previously -> idempotent reuse
                    resolved_plan[m_raw] = {
                        "canonical_brand": existing.canonical_brand,
                        "aliases": list(existing.aliases_json or []),
                        "short_note": existing.semantic_note,
                        "source": existing.source,
                        "skip_memory_upsert": True,
                        **meta,
                    }
                else:
                    llm_candidates.append(meta)

            # Phase 2a: Batched Tier 1 Flash for unresolved descriptors
            if llm_candidates and not skip_llm:
                chunks = [
                    llm_candidates[i : i + max(1, llm_batch_size)]
                    for i in range(0, len(llm_candidates), max(1, llm_batch_size))
                ]
                for chunk in chunks:
                    payload = []
                    id_to_meta: dict[str, dict[str, Any]] = {}
                    for idx, meta in enumerate(chunk, start=1):
                        iid = f"m{idx}"
                        id_to_meta[iid] = meta
                        scrubbed = self._privacy.process_text(
                            meta["merchant_raw"], context_label="backfill_merchant"
                        ).sanitized_body_text
                        payload.append(
                            {
                                "item_id": iid,
                                "merchant_raw": scrubbed,
                                "currency": meta["currency"],
                                "tx_type": meta["tx_type"],
                                "category_slug": meta["category_slug"] or "",
                            }
                        )
                    messages = [
                        {"role": "system", "content": _BACKFILL_SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ]
                    try:
                        parsed, llm_res = await self._gateway.complete_structured(
                            messages=messages,
                            response_model=BatchedBrandNormalizationResponse,
                            tier=ModelTier.TIER_1_MULTIMODAL,
                            temperature=0.0,
                            byok=byok,
                            span_name="copilot_v2_entity_backfill",
                            metadata={"batch_size": len(chunk)},
                        )
                        summary.llm_calls += 1
                        summary.estimated_cost_usd += llm_res.usage.estimated_cost_usd
                        pred_by_id = {p.item_id: p for p in parsed.items}
                    except Exception as exc:
                        logger.warning(
                            "Backfill LLM batch failed (%s); falling back to raw embed", exc
                        )
                        pred_by_id = {}

                    for iid, meta in id_to_meta.items():
                        pred = pred_by_id.get(iid)
                        c_brand = (
                            pred.canonical_brand.strip()[:120]
                            if pred and pred.canonical_brand
                            else None
                        )
                        if c_brand:
                            summary.phase2_llm_matched += 1
                        resolved_plan[meta["merchant_raw"]] = {
                            "canonical_brand": c_brand,
                            "aliases": list(pred.aliases) if pred else [],
                            "short_note": pred.short_note if pred else None,
                            "source": "backfill",
                            "skip_memory_upsert": False,
                            **meta,
                        }
            elif llm_candidates:
                # skip_llm=True -> still index raw merchants into pgvector memory for semantic
                # recall!
                for meta in llm_candidates:
                    resolved_plan[meta["merchant_raw"]] = {
                        "canonical_brand": None,
                        "aliases": [],
                        "short_note": None,
                        "source": "backfill",
                        "skip_memory_upsert": False,
                        **meta,
                    }

            if dry_run:
                summary.transactions_updated = sum(
                    1 for v in resolved_plan.values() if v.get("canonical_brand")
                )
                summary.entity_memories_upserted = sum(
                    1 for v in resolved_plan.values() if not v.get("skip_memory_upsert")
                )
                return summary

            # Persist 1: Update `transactions.canonical_brand` in batch (never clobber excluded)
            for m_raw, item in resolved_plan.items():
                c_brand = item.get("canonical_brand")
                if not c_brand:
                    continue
                existing = existing_mems.get(item["merchant_key"])
                excl_low = {
                    str(b).lower()
                    for b in ((existing.excluded_brands_json if existing else None) or [])
                }
                if c_brand.lower() in excl_low:
                    continue
                res = await session.execute(
                    update(Transaction)
                    .where(
                        Transaction.user_id == user_id,
                        Transaction.merchant_raw_sanitized == m_raw,
                        Transaction.canonical_brand.is_(None),
                    )
                    .values(canonical_brand=c_brand)
                )
                summary.transactions_updated += int(getattr(res, "rowcount", 0) or 0)

            # Persist 2: Batch embed & upsert `merchant_entity_memory` (with 429 retry backoff)
            to_upsert = [v for v in resolved_plan.values() if not v.get("skip_memory_upsert")]
            for b_start in range(0, len(to_upsert), max(1, embed_batch_size)):
                batch = to_upsert[b_start : b_start + max(1, embed_batch_size)]
                texts = [
                    build_entity_embedding_text(
                        merchant_raw=item["merchant_raw"],
                        canonical_brand=item.get("canonical_brand"),
                        aliases=item.get("aliases"),
                        semantic_note=item.get("short_note"),
                        category_slug=item.get("category_slug"),
                    )
                    for item in batch
                ]
                emb_res = None
                for emb_attempt in range(4):
                    try:
                        emb_res = await self._gateway.embed(texts, dimensions=768, byok=byok)
                        break
                    except Exception as emb_exc:
                        msg = str(emb_exc).lower()
                        if (
                            "429" in msg or "ratelimit" in msg or "resource_exhausted" in msg
                        ) and emb_attempt < 3:
                            import re as _re

                            m_delay = _re.search(r"retry\s+(?:in|after)\s+(\d+(?:\.\d+)?)\s*s", msg)
                            wait_s = min(65.0, float(m_delay.group(1)) + 2.0) if m_delay else 30.0
                            logger.warning(
                                "Embed rate-limited (attempt %d/4); sleeping %.1fs",
                                emb_attempt + 1,
                                wait_s,
                            )
                            await asyncio.sleep(wait_s)
                            continue
                        raise
                assert emb_res is not None
                summary.embedding_batches += 1
                summary.estimated_cost_usd += emb_res.estimated_cost_usd

                for item, vec in zip(batch, emb_res.embeddings, strict=True):
                    await self._resolver.upsert_entity_memory(
                        session,
                        user_id=user_id,
                        merchant_raw=item["merchant_raw"],
                        canonical_brand=item.get("canonical_brand"),
                        aliases=item.get("aliases"),
                        semantic_note=item.get("short_note"),
                        category_id=item.get("category_id"),
                        category_slug=item.get("category_slug"),
                        tx_type_hint=item.get("tx_type"),
                        source=item["source"],
                        confidence=0.91 if item["source"] == "brand_lexicon" else 0.85,
                        embedding=vec,
                    )
                    summary.entity_memories_upserted += 1

            await session.flush()

        summary.p2p_outflows_normalized = await self.backfill_p2p_outflows(
            user_id=user_id, dry_run=dry_run
        )
        return summary

    async def backfill_p2p_outflows(
        self,
        *,
        user_id: uuid.UUID,
        dry_run: bool = False,
    ) -> int:
        """Idempotently normalize historical PayPay/MoMo `Money Sent` rows to `transfer /
        p2p_settlement`.
        """
        updated = 0
        async with self._db.tenant_session(user_id) as session:
            p2p_cat = (
                await session.execute(select(Category).where(Category.slug == "p2p_settlement"))
            ).scalar_one_or_none()
            if p2p_cat is None:
                return 0

            txs = list(
                (
                    await session.execute(
                        select(Transaction).where(
                            Transaction.user_id == user_id,
                            Transaction.status != "merged_duplicate",
                            Transaction.tx_type == "expense",
                        )
                    )
                )
                .scalars()
                .all()
            )
            for tx in txs:
                meta = dict(tx.metadata_json or {})
                if meta.get("user_edited") or meta.get("clarification_locked"):
                    continue
                rec_type = str(meta.get("record_type") or "").strip().lower()
                rail = str(meta.get("payment_rail") or "").strip().lower()
                is_p2p_sent = (
                    rec_type in ("money sent", "送った", "送る", "送金")
                    or (rail == "p2p" and str(meta.get("p2p_direction") or "").lower() != "inflow")
                    or "money sent" in (tx.merchant_raw_sanitized or "").lower()
                )
                if not is_p2p_sent:
                    continue
                updated += 1
                if not dry_run:
                    tx.tx_type = "transfer"
                    tx.category_id = p2p_cat.id
                    meta["p2p_settlement"] = True
                    meta["p2p_direction"] = "outflow"
                    meta["semantic_role"] = "p2p_settlement"
                    tx.metadata_json = meta
            if not dry_run and updated:
                await session.flush()
        return updated


async def _run_cli(args: argparse.Namespace) -> None:
    db = get_db_manager()
    backfiller = MerchantEntityBackfiller(db=db)
    user_ids: list[uuid.UUID] = []
    if args.user_id.lower() == "all":
        async with db.admin_session() as admin:
            user_ids = list((await admin.execute(select(User.id))).scalars().all())
    else:
        user_ids = [uuid.UUID(args.user_id)]

    for uid in user_ids:
        res = await backfiller.backfill_user(
            user_id=uid,
            dry_run=args.dry_run,
            skip_llm=args.skip_llm,
        )
        print(res.model_dump_json(indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill AnFlow canonical brands & pgvector entity memory"
    )
    parser.add_argument("--user-id", required=True, help="Target user UUID or 'all'")
    parser.add_argument("--dry-run", action="store_true", help="Compute plan without writing DB")
    parser.add_argument(
        "--skip-llm", action="store_true", help="Run Phase 1 ($0 lexicon) + raw embed only"
    )
    asyncio.run(_run_cli(parser.parse_args()))


if __name__ == "__main__":
    main()
