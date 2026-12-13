"""Pillar 3 tests: 3-Tier Active-Learning Categorizer, pgvector Memory & HITL API.

Proves:
1. Unfamiliar merchant misses Tier 0a & 0b -> calls Tier 1 LLM -> confidence < 0.80 routes
   to `status = 'needs_review'` (HITL inbox).
2. 1-tap HITL confirm/edit updates `category_memory` vector immediately -> subsequent identical
   AND similar merchants shift from Tier 1 LLM to Tier 0b `pgvector_memory` auto-confirm at $0 LLM!
3. After >= 2 consistent HITL confirmations, API auto-suggests promoting to an explicit `user_rule`
   -> subsequent matching transactions hit Tier 0a `user_rule` at $0 LLM AND $0 embedding cost!
4. Conditional rules (`merchant_contains` + `amount_approx +/-5%`) match precisely.
5. 1-tap HITL transfer linking pairs two transactions via shared `transfer_group_id`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.auth import create_access_token
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.db.models import Category, Transaction, User, UserRule
from app.intelligence.memory import ActiveLearningCategorizer
from app.llm.gateway import LLMGateway
from app.llm.mock_provider import MockLLMProvider


@pytest.mark.asyncio
async def test_active_learning_shifts_from_llm_fallback_to_pgvector_and_rule_at_zero_llm_cost(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    mock_provider: MockLLMProvider,
    two_test_users: tuple[User, User],
) -> None:
    """Prove HITL feedback shifts future similar transactions from LLM -> pgvector -> rule ($0)."""
    user_a, _ = two_test_users
    token, _ = create_access_token(user_id=user_a.id, email=user_a.email, settings=test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    categorizer = ActiveLearningCategorizer(gateway=llm_gateway, settings=test_settings)

    # ------------------------------------------------------------------
    # Step 1: First encounter with unfamiliar merchant "KOBAYASHI CLINIC"
    #         -> Tier 0a miss -> Tier 0b miss -> Tier 1 LLM fallback -> confidence < 0.80 -> HITL
    # ------------------------------------------------------------------
    calls_start = mock_provider.call_count
    async with db_manager.tenant_session(user_a.id) as session:
        cls1 = await categorizer.classify(
            session,
            user_id=user_a.id,
            merchant_raw="KOBAYASHI CLINIC",
            merchant_normalized="KOBAYASHI CLINIC",
            amount=Decimal("6400.0000"),
            currency="JPY",
            tx_type="expense",
            source_channel="email",
            extraction_tier="llm",
            extraction_category_hint="other_expense",
            extraction_confidence=0.90,
        )
        assert cls1.tier == "llm_fallback"
        assert cls1.used_llm is True
        assert cls1.confidence < 0.80
        assert cls1.status == "needs_review"
        assert mock_provider.call_count == calls_start + 1

        tx1 = Transaction(
            user_id=user_a.id,
            tx_type="expense",
            amount_original=Decimal("6400.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("6400.0000"),
            occurred_at=datetime(2026, 3, 10, 10, 0, tzinfo=UTC),
            merchant_raw_sanitized="KOBAYASHI CLINIC",
            merchant_normalized="KOBAYASHI CLINIC",
            category_id=cls1.category_id,
            source_channel="email",
            confidence_score=cls1.confidence,
            status=cls1.status,
        )
        session.add(tx1)
        await session.flush()
        tx1_id = tx1.id

    # Verify it appears in GET /api/v1/hitl/pending
    pending_resp = await api_client.get("/api/v1/hitl/pending", headers=headers)
    assert pending_resp.status_code == 200
    pending_ids = [item["id"] for item in pending_resp.json()]
    assert str(tx1_id) in pending_ids

    # ------------------------------------------------------------------
    # Step 2: User 1-tap confirms as `health_medical` via HITL API
    #         -> immediately writes `category_memory` pgvector embedding!
    # ------------------------------------------------------------------
    confirm1 = await api_client.post(
        f"/api/v1/hitl/{tx1_id}/confirm",
        headers=headers,
        json={"category_slug": "health_medical"},
    )
    assert confirm1.status_code == 200
    c1_data = confirm1.json()
    assert c1_data["status"] == "auto_confirmed"
    assert c1_data["category_slug"] == "health_medical"
    assert c1_data["memory_confirm_count"] == 1
    assert c1_data["rule_suggestion"]["should_suggest"] is False

    # ------------------------------------------------------------------
    # Step 3: Subsequent identical & similar merchants hit `pgvector_memory`
    #         at ZERO LLM calls and auto-confirm (`>= 0.80`)!
    # ------------------------------------------------------------------
    calls_before_vec = mock_provider.call_count
    async with db_manager.tenant_session(user_a.id) as session:
        cls_exact = await categorizer.classify(
            session,
            user_id=user_a.id,
            merchant_raw="KOBAYASHI CLINIC",
            merchant_normalized="KOBAYASHI CLINIC",
            amount=Decimal("4200.0000"),
            currency="JPY",
            tx_type="expense",
            source_channel="email",
            extraction_tier="llm",
            extraction_category_hint="other_expense",
        )
        assert cls_exact.tier == "pgvector_memory"
        assert cls_exact.used_llm is False
        assert cls_exact.llm_cost_usd == Decimal("0.000000")
        assert cls_exact.category_slug == "health_medical"
        assert cls_exact.status == "auto_confirmed"
        assert cls_exact.confidence >= 0.80

        cls_similar = await categorizer.classify(
            session,
            user_id=user_a.id,
            merchant_raw="KOBAYASHI CLINIC SHIBUYA",
            merchant_normalized="KOBAYASHI CLINIC SHIBUYA",
            amount=Decimal("5100.0000"),
            currency="JPY",
            tx_type="expense",
            source_channel="email",
            extraction_tier="llm",
            extraction_category_hint="other_expense",
        )
        assert cls_similar.tier == "pgvector_memory"
        assert cls_similar.used_llm is False
        assert cls_similar.llm_cost_usd == Decimal("0.000000")
        assert cls_similar.category_slug == "health_medical"
        assert cls_similar.status == "auto_confirmed"
        assert mock_provider.call_count == calls_before_vec  # ZERO LLM calls!

        # Seed a second pending transaction for the same merchant to trigger >=2 rule suggestion
        tx2 = Transaction(
            user_id=user_a.id,
            tx_type="expense",
            amount_original=Decimal("4200.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("4200.0000"),
            occurred_at=datetime(2026, 3, 20, 10, 0, tzinfo=UTC),
            merchant_raw_sanitized="KOBAYASHI CLINIC",
            merchant_normalized="KOBAYASHI CLINIC",
            source_channel="email",
            confidence_score=0.70,
            status="needs_review",
        )
        session.add(tx2)
        await session.flush()
        tx2_id = tx2.id

    # ------------------------------------------------------------------
    # Step 4: 2nd consistent HITL confirmation -> auto-suggests `user_rule`!
    # ------------------------------------------------------------------
    confirm2 = await api_client.post(
        f"/api/v1/hitl/{tx2_id}/confirm",
        headers=headers,
        json={"category_slug": "health_medical", "create_rule": True},
    )
    assert confirm2.status_code == 200
    c2_data = confirm2.json()
    assert c2_data["memory_confirm_count"] == 2
    assert c2_data["rule_suggestion"]["should_suggest"] is True
    assert c2_data["rule_suggestion"]["target_category_slug"] == "health_medical"
    assert c2_data["created_rule_id"] is not None

    # ------------------------------------------------------------------
    # Step 5: Next transaction hits Tier 0a `user_rule` at $0 LLM cost!
    # ------------------------------------------------------------------
    calls_before_rule = mock_provider.call_count
    async with db_manager.tenant_session(user_a.id) as session:
        cls_rule = await categorizer.classify(
            session,
            user_id=user_a.id,
            merchant_raw="KOBAYASHI CLINIC TOKYO ANNEX",
            merchant_normalized="KOBAYASHI CLINIC TOKYO ANNEX",
            amount=Decimal("3800.0000"),
            currency="JPY",
            tx_type="expense",
            source_channel="email",
            extraction_tier="template",
        )
        assert cls_rule.tier == "user_rule"
        assert cls_rule.used_llm is False
        assert cls_rule.llm_cost_usd == Decimal("0.000000")
        assert cls_rule.category_slug == "health_medical"
        assert cls_rule.status == "auto_confirmed"
        assert cls_rule.confidence == 0.99
        assert mock_provider.call_count == calls_before_rule


@pytest.mark.asyncio
async def test_conditional_amount_approx_user_rule_and_hitl_transfer_linking(
    api_client: AsyncClient,
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
    two_test_users: tuple[User, User],
) -> None:
    """Test conditional rent rule (merchant + amount ~ 8,000,000 VND) and HITL transfer linking."""
    _, user_b = two_test_users
    token, _ = create_access_token(user_id=user_b.id, email=user_b.email, settings=test_settings)
    headers = {"Authorization": f"Bearer {token}"}
    categorizer = ActiveLearningCategorizer(gateway=llm_gateway, settings=test_settings)

    # Create conditional rule via HITL Rules API
    rule_resp = await api_client.post(
        "/api/v1/hitl/rules",
        headers=headers,
        json={
            "match_condition_json": {
                "merchant_contains": "NGUYEN VAN A",
                "currency": "VND",
                "amount_approx": "8000000",
                "amount_tolerance_pct": "0.05",
            },
            "target_category_slug": "housing_rent",
            "priority": 10,
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    async with db_manager.tenant_session(user_b.id) as session:
        # 8,000,000 VND -> matches rent rule ($0)
        rent_cls = await categorizer.classify(
            session,
            user_id=user_b.id,
            merchant_raw="CHUYEN KHOAN NGUYEN VAN A",
            merchant_normalized="NGUYEN VAN A",
            amount=Decimal("8100000.0000"),
            currency="VND",
            tx_type="expense",
            source_channel="email",
        )
        assert rent_cls.tier == "user_rule"
        assert rent_cls.category_slug == "housing_rent"

        # 200,000 VND -> outside amount band -> does NOT falsely match rent rule!
        other_cls = await categorizer.classify(
            session,
            user_id=user_b.id,
            merchant_raw="CHUYEN KHOAN NGUYEN VAN A",
            merchant_normalized="NGUYEN VAN A",
            amount=Decimal("200000.0000"),
            currency="VND",
            tx_type="expense",
            source_channel="email",
        )
        assert other_cls.tier == "llm_fallback"
        assert other_cls.status == "needs_review"

        # Seed two pending legs for 1-tap HITL transfer linking
        tx_out = Transaction(
            user_id=user_b.id,
            tx_type="expense",
            amount_original=Decimal("5000000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("5000000.0000"),
            occurred_at=datetime(2026, 3, 18, 9, 0, tzinfo=UTC),
            merchant_raw_sanitized="SELF TRANSFER OUT",
            source_channel="email",
            confidence_score=0.65,
            status="needs_review",
        )
        tx_in = Transaction(
            user_id=user_b.id,
            tx_type="income",
            amount_original=Decimal("5000000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("5000000.0000"),
            occurred_at=datetime(2026, 3, 18, 9, 5, tzinfo=UTC),
            merchant_raw_sanitized="SELF TRANSFER IN",
            source_channel="email",
            confidence_score=0.65,
            status="needs_review",
        )
        session.add_all([tx_out, tx_in])
        await session.flush()
        out_id, in_id = tx_out.id, tx_in.id

    link_resp = await api_client.post(
        f"/api/v1/hitl/{out_id}/confirm",
        headers=headers,
        json={"link_transfer_tx_id": str(in_id)},
    )
    assert link_resp.status_code == 200
    link_data = link_resp.json()
    assert link_data["tx_type"] == "transfer"
    assert link_data["transfer_group_id"] is not None

    async with db_manager.readonly_tenant_session(user_b.id) as ro:
        linked_rows = (
            (await ro.execute(select(Transaction).where(Transaction.id.in_([out_id, in_id]))))
            .scalars()
            .all()
        )
        assert len(linked_rows) == 2
        assert all(t.tx_type == "transfer" for t in linked_rows)
        assert linked_rows[0].transfer_group_id == linked_rows[1].transfer_group_id

        # Verify rules listing & delete
        rules = (await ro.execute(select(UserRule))).scalars().all()
        assert len(rules) == 1
        cat_rows = (await ro.execute(select(Category))).scalars().all()
        assert any(c.slug == "housing_rent" for c in cat_rows)

    del_resp = await api_client.delete(f"/api/v1/hitl/rules/{rule_id}", headers=headers)
    assert del_resp.status_code == 204
