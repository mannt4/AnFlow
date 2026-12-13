"""PostgreSQL Row-Level Security (RLS), pgvector, and readonly_agent isolation tests.

Runs against real PostgreSQL 16 + pgvector (`anflow-postgres`) to verify hard database-engine
tenant isolation for both `anflow_app` and `readonly_agent` roles.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.database import DatabaseManager
from app.db.models import (
    Account,
    Category,
    CategoryMemory,
    IngestJob,
    RecurringObligation,
    Transaction,
    User,
    UserRule,
)


@pytest.mark.asyncio
async def test_pgvector_hnsw_index_and_multilingual_categories_seeded(
    db_manager: DatabaseManager,
) -> None:
    """Verify pgvector extension, HNSW vector index, and seeded EN/VI/JA system categories."""
    async with db_manager.admin_session() as session:
        ext = (
            await session.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'"))
        ).scalar_one_or_none()
        assert ext == "vector"

        idx = (
            await session.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename = 'category_memory' "
                    "AND indexname = 'ix_category_memory_embedding_hnsw'"
                )
            )
        ).scalar_one_or_none()
        assert idx == "ix_category_memory_embedding_hnsw"

        cats = (
            (await session.execute(select(Category).where(Category.user_id.is_(None))))
            .scalars()
            .all()
        )
        assert len(cats) >= 20
        slugs = {c.slug: c for c in cats}
        assert "food_dining" in slugs
        assert slugs["food_dining"].name_en == "Food & Dining"
        assert slugs["food_dining"].name_vi == "Ăn uống"
        assert slugs["food_dining"].name_ja == "食費・外食"
        assert "balance_adjustment" in slugs
        assert "family_support" in slugs


@pytest.mark.asyncio
async def test_rls_tenant_isolation_across_app_and_readonly_roles(
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """User A MUST NOT see User B's rows under either `anflow_app` or `readonly_agent`."""
    user_a, user_b = two_test_users

    # Look up a seeded system category
    async with db_manager.tenant_session(user_a.id) as session:
        food_cat = (
            await session.execute(select(Category).where(Category.slug == "food_dining"))
        ).scalar_one()

    # Seed User A data under User A's RLS session
    async with db_manager.tenant_session(user_a.id) as session:
        acct_a = Account(
            user_id=user_a.id,
            name="SMBC Main",
            institution="SMBC",
            currency="JPY",
            account_type="bank",
            current_balance=Decimal("250000.0000"),
        )
        custom_cat_a = Category(
            user_id=user_a.id,
            slug="ramen_club_a",
            name_en="Ramen Club",
            name_vi="CLB Ramen",
            name_ja="ラーメン部",
            icon="utensils",
            kind="expense",
        )
        session.add_all([acct_a, custom_cat_a])
        await session.flush()

        tx_a = Transaction(
            user_id=user_a.id,
            account_id=acct_a.id,
            tx_type="expense",
            amount_original=Decimal("1100.0000"),
            currency_original="JPY",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("1100.0000"),
            occurred_at=datetime(2026, 3, 15, 3, 0, tzinfo=UTC),
            merchant_raw_sanitized="ICHIRAN SHIBUYA",
            category_id=food_cat.id,
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
        )
        mem_a = CategoryMemory(
            user_id=user_a.id,
            merchant_text="ICHIRAN SHIBUYA",
            embedding=[0.1] + [0.0] * 767,
            category_id=food_cat.id,
            confirm_count=3,
        )
        rule_a = UserRule(
            user_id=user_a.id,
            match_condition_json={"merchant_contains": "ICHIRAN"},
            target_category_id=food_cat.id,
            priority=10,
        )
        ob_a = RecurringObligation(
            user_id=user_a.id,
            name="Tokyo Apartment Rent",
            merchant_pattern="SUUMO",
            amount=Decimal("85000.0000"),
            currency="JPY",
            cadence="monthly",
            next_due_date=date(2026, 4, 1),
            is_confirmed=True,
            detected_by="user",
        )
        job_a = IngestJob(
            user_id=user_a.id,
            channel="email",
            status="done",
            attempts=1,
            extraction_tier="template",
            latency_ms=8,
            estimated_cost_usd=Decimal("0"),
        )
        session.add_all([tx_a, mem_a, rule_a, ob_a, job_a])

    # Seed User B data under User B's RLS session
    async with db_manager.tenant_session(user_b.id) as session:
        acct_b = Account(
            user_id=user_b.id,
            name="Vietcombank Main",
            institution="VCB",
            currency="VND",
            account_type="bank",
            current_balance=Decimal("35000000.0000"),
        )
        custom_cat_b = Category(
            user_id=user_b.id,
            slug="secret_cat_b",
            name_en="Bob Private",
            name_vi="Riêng tư Bob",
            name_ja="ボブ専用",
            icon="lock",
            kind="expense",
        )
        session.add_all([acct_b, custom_cat_b])
        await session.flush()

        tx_b = Transaction(
            user_id=user_b.id,
            account_id=acct_b.id,
            tx_type="expense",
            amount_original=Decimal("5000000.0000"),
            currency_original="VND",
            fx_rate_to_base=Decimal("1.00000000"),
            amount_base=Decimal("5000000.0000"),
            occurred_at=datetime(2026, 3, 15, 5, 0, tzinfo=UTC),
            merchant_raw_sanitized="BOB SECRET TRANSFER",
            category_id=food_cat.id,
            source_channel="email",
            confidence_score=0.95,
            status="auto_confirmed",
        )
        mem_b = CategoryMemory(
            user_id=user_b.id,
            merchant_text="BOB SECRET TRANSFER",
            embedding=[0.0, 0.1] + [0.0] * 766,
            category_id=food_cat.id,
            confirm_count=2,
        )
        rule_b = UserRule(
            user_id=user_b.id,
            match_condition_json={"merchant_contains": "BOB_SECRET"},
            target_category_id=food_cat.id,
            priority=10,
        )
        ob_b = RecurringObligation(
            user_id=user_b.id,
            name="Saigon Condo Rent",
            merchant_pattern="LANDLORD_B",
            amount=Decimal("12000000.0000"),
            currency="VND",
            cadence="monthly",
            next_due_date=date(2026, 4, 5),
            is_confirmed=True,
            detected_by="user",
        )
        job_b = IngestJob(
            user_id=user_b.id,
            channel="email",
            status="done",
            attempts=1,
            extraction_tier="llm",
            latency_ms=420,
            estimated_cost_usd=Decimal("0.000250"),
        )
        session.add_all([tx_b, mem_b, rule_b, ob_b, job_b])

    # 1. Verify User A under `anflow_app` sees ONLY User A's rows (even WITHOUT WHERE user_id=...)
    async with db_manager.tenant_session(user_a.id) as session:
        users_seen = (await session.execute(select(User))).scalars().all()
        assert [u.id for u in users_seen] == [user_a.id]

        txs_seen = (await session.execute(select(Transaction))).scalars().all()
        assert len(txs_seen) == 1
        assert txs_seen[0].merchant_raw_sanitized == "ICHIRAN SHIBUYA"

        accts_seen = (await session.execute(select(Account))).scalars().all()
        assert [a.user_id for a in accts_seen] == [user_a.id]

        mems_seen = (await session.execute(select(CategoryMemory))).scalars().all()
        assert [m.user_id for m in mems_seen] == [user_a.id]

        rules_seen = (await session.execute(select(UserRule))).scalars().all()
        assert [r.user_id for r in rules_seen] == [user_a.id]

        obs_seen = (await session.execute(select(RecurringObligation))).scalars().all()
        assert [o.user_id for o in obs_seen] == [user_a.id]

        jobs_seen = (await session.execute(select(IngestJob))).scalars().all()
        assert [j.user_id for j in jobs_seen] == [user_a.id]

        cats_seen = (await session.execute(select(Category))).scalars().all()
        cat_slugs = {c.slug for c in cats_seen}
        assert "ramen_club_a" in cat_slugs
        assert "food_dining" in cat_slugs
        assert "secret_cat_b" not in cat_slugs

    # 2. Verify User A under `readonly_agent` with unfiltered `SELECT *` sees ONLY User A's rows
    async with db_manager.readonly_tenant_session(user_a.id) as ro_session:
        ro_txs = (
            await ro_session.execute(
                text("SELECT user_id, merchant_raw_sanitized FROM transactions")
            )
        ).fetchall()
        assert len(ro_txs) == 1
        assert ro_txs[0][0] == user_a.id
        assert ro_txs[0][1] == "ICHIRAN SHIBUYA"

        ro_users = (await ro_session.execute(text("SELECT id FROM users"))).fetchall()
        assert [r[0] for r in ro_users] == [user_a.id]

        # Attempt explicit cross-tenant predicate targeting User B -> must return 0 rows
        cross_rows = (
            await ro_session.execute(
                text("SELECT id FROM transactions WHERE user_id = :b_uid"),
                {"b_uid": str(user_b.id)},
            )
        ).fetchall()
        assert cross_rows == []

        # Verify pgvector cosine similarity under readonly_agent + RLS returns only User A's vector
        vec_rows = (
            await ro_session.execute(
                text(
                    "SELECT user_id, merchant_text FROM category_memory "
                    "ORDER BY embedding <=> CAST(:qvec AS vector) LIMIT 5"
                ),
                {"qvec": "[" + ",".join(["0.0", "0.1"] + ["0.0"] * 766) + "]"},
            )
        ).fetchall()
        assert len(vec_rows) == 1
        assert vec_rows[0][0] == user_a.id


@pytest.mark.asyncio
async def test_rls_blocks_cross_tenant_writes_and_fails_closed_when_unset(
    db_manager: DatabaseManager,
    two_test_users: tuple[User, User],
) -> None:
    """Prove fail-closed when GUC is unset, cross-tenant INSERT block, and readonly block."""
    user_a, user_b = two_test_users

    # Seed one row for User B
    async with db_manager.tenant_session(user_b.id) as session:
        session.add(
            Transaction(
                user_id=user_b.id,
                tx_type="expense",
                amount_original=Decimal("99000.0000"),
                currency_original="VND",
                fx_rate_to_base=Decimal("1.00000000"),
                amount_base=Decimal("99000.0000"),
                occurred_at=datetime(2026, 3, 15, 6, 0, tzinfo=UTC),
                merchant_raw_sanitized="GRAB VIETNAM",
                source_channel="email",
                confidence_score=0.95,
                status="auto_confirmed",
            )
        )

    # 1. Fail-closed: app_engine with NO `app.current_user_id` set returns 0 rows
    factory = async_sessionmaker(db_manager.app_engine, expire_on_commit=False)
    async with factory() as bare_session, bare_session.begin():
        rows = (await bare_session.execute(text("SELECT id FROM transactions"))).fetchall()
        assert rows == []

    # 2. Cross-tenant INSERT by User A targeting User B MUST fail with RLS violation
    with pytest.raises((DBAPIError, ProgrammingError)):
        async with db_manager.tenant_session(user_a.id) as session:
            session.add(
                Transaction(
                    user_id=user_b.id,  # Forbidden! Session is bound to user_a
                    tx_type="expense",
                    amount_original=Decimal("100.0000"),
                    currency_original="JPY",
                    fx_rate_to_base=Decimal("1.00000000"),
                    amount_base=Decimal("100.0000"),
                    occurred_at=datetime(2026, 3, 15, 7, 0, tzinfo=UTC),
                    merchant_raw_sanitized="ATTACKER INJECTED",
                    source_channel="email",
                    confidence_score=1.0,
                    status="auto_confirmed",
                )
            )
            await session.flush()

    # 3. Cross-tenant DELETE by User A cannot delete User B's rows
    async with db_manager.tenant_session(user_a.id) as session:
        await session.execute(delete(Transaction))

    async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
        still_there = (await ro_b.execute(text("SELECT count(*) FROM transactions"))).scalar_one()
        assert still_there == 1

    # 4. `readonly_agent` cannot INSERT/DELETE even on User B's own data
    with pytest.raises((DBAPIError, ProgrammingError)):
        async with db_manager.readonly_tenant_session(user_b.id) as ro_b:
            await ro_b.execute(text("DELETE FROM transactions"))

    # 5. User A cannot mutate seeded system categories (user_id IS NULL)
    async with db_manager.tenant_session(user_a.id) as session:
        updated_ids = (
            await session.execute(
                text(
                    "UPDATE categories SET name_en = 'HACKED' "
                    "WHERE slug = 'food_dining' RETURNING id"
                )
            )
        ).fetchall()
        assert updated_ids == []

    # 6. `resolve_user_id_by_alias` SECURITY DEFINER works under `anflow_app`
    resolved = await db_manager.resolve_user_id_by_ingest_alias(user_a.ingest_alias_token)
    assert resolved == user_a.id
    missing = await db_manager.resolve_user_id_by_ingest_alias(f"nonexistent_{uuid.uuid4().hex}")
    assert missing is None
