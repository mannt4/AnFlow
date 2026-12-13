"""Initial AnFlow schema: core tables, pgvector HNSW index, seed categories, roles, and RLS.

Revision ID: 0001_initial_schema_rls
Revises:
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema_rls"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_CATEGORIES: list[tuple[str, str, str, str, str, str]] = [
    # (slug, name_en, name_vi, name_ja, icon, kind)
    ("food_dining", "Food & Dining", "Ăn uống", "食費・外食", "utensils", "expense"),
    (
        "groceries",
        "Groceries",
        "Đi chợ & Siêu thị",
        "食料品・スーパー",
        "shopping-basket",
        "expense",
    ),
    ("convenience_store", "Convenience Store", "Cửa hàng tiện lợi", "コンビニ", "store", "expense"),
    ("transport", "Transport & Transit", "Di chuyển & Tàu xe", "交通費", "train", "expense"),
    ("housing_rent", "Housing & Rent", "Nhà ở & Tiền thuê", "家賃・住居", "home", "expense"),
    (
        "utilities",
        "Utilities & Telecom",
        "Điện nước & Viễn thông",
        "光熱費・通信費",
        "zap",
        "expense",
    ),
    ("shopping", "Shopping", "Mua sắm", "買い物", "shopping-bag", "expense"),
    (
        "health_medical",
        "Health & Medical",
        "Sức khỏe & Y tế",
        "医療・健康",
        "heart-pulse",
        "expense",
    ),
    ("entertainment", "Entertainment", "Giải trí", "娯楽", "film", "expense"),
    ("subscriptions", "Subscriptions", "Gói đăng ký", "サブスクリプション", "repeat", "expense"),
    ("education", "Education", "Giáo dục", "教育・学習", "book-open", "expense"),
    ("family_support", "Family Support", "Gửi gia đình", "仕送り・家族", "users", "expense"),
    ("travel", "Travel", "Du lịch", "旅行", "plane", "expense"),
    ("fees_fx", "Bank & FX Fees", "Phí ngân hàng & FX", "手数料", "percent", "expense"),
    ("other_expense", "Uncategorized", "Khác", "その他", "circle-help", "expense"),
    ("salary", "Salary", "Lương", "給与", "briefcase", "income"),
    (
        "freelance_bonus",
        "Bonus & Side Income",
        "Thưởng & Thu nhập thêm",
        "賞与・副収入",
        "coins",
        "income",
    ),
    (
        "refund_cashback",
        "Refund & Cashback",
        "Hoàn tiền",
        "返金・ポイント還元",
        "rotate-ccw",
        "income",
    ),
    ("other_income", "Other Income", "Thu nhập khác", "その他収入", "plus-circle", "income"),
    (
        "internal_transfer",
        "Internal Transfer",
        "Chuyển khoản nội bộ",
        "口座間振替",
        "arrow-left-right",
        "transfer",
    ),
    (
        "card_repayment",
        "Credit Card Payment",
        "Thanh toán thẻ tín dụng",
        "カード引き落とし",
        "credit-card",
        "transfer",
    ),
    (
        "balance_adjustment",
        "Unlogged Cash / Drift",
        "Điều chỉnh số dư",
        "残高調整",
        "scale",
        "adjustment",
    ),
]

STRICT_USER_ID_TABLES: tuple[str, ...] = (
    "accounts",
    "transactions",
    "category_memory",
    "user_rules",
    "recurring_obligations",
    "ingest_jobs",
)


def upgrade() -> None:
    # 1. PostgreSQL extensions
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto;")

    # 2. Core tables (docs/ARCHITECTURE.md Section 5)
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("base_currency", sa.String(3), nullable=False, server_default=sa.text("'JPY'")),
        sa.Column(
            "timezone", sa.String(64), nullable=False, server_default=sa.text("'Asia/Tokyo'")
        ),
        sa.Column("ingest_alias_token", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "gmail_forward_status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'not_started'"),
        ),
        sa.Column("gmail_verify_url", sa.Text(), nullable=True),
        sa.Column("gmail_verify_code", sa.String(32), nullable=True),
        sa.Column("gmail_verify_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "settings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "gmail_forward_status IN ('not_started', 'pending_verification', 'verified')",
            name="ck_users_gmail_forward_status",
        ),
        sa.CheckConstraint("char_length(base_currency) = 3", name="ck_users_base_currency_len"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_ingest_alias_token", "users", ["ingest_alias_token"], unique=True)

    op.create_table(
        "accounts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("institution", sa.String(120), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("account_type", sa.String(32), nullable=False),
        sa.Column("last4_masked", sa.String(16), nullable=True),
        sa.Column(
            "current_balance", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "account_type IN ('bank', 'credit_card', 'e_wallet', 'cash')",
            name="ck_accounts_account_type",
        ),
        sa.CheckConstraint("char_length(currency) = 3", name="ck_accounts_currency_len"),
    )
    op.create_index("ix_accounts_user_id", "accounts", ["user_id"])

    op.create_table(
        "categories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name_en", sa.String(100), nullable=False),
        sa.Column("name_vi", sa.String(100), nullable=False),
        sa.Column("name_ja", sa.String(100), nullable=False),
        sa.Column("icon", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.CheckConstraint(
            "kind IN ('expense', 'income', 'transfer', 'adjustment')",
            name="ck_categories_kind",
        ),
    )
    op.create_index("ix_categories_user_id", "categories", ["user_id"])
    op.create_index(
        "uq_categories_system_slug",
        "categories",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("user_id IS NULL"),
    )
    op.create_index(
        "uq_categories_user_slug",
        "categories",
        ["user_id", "slug"],
        unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )

    op.create_table(
        "transactions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("tx_type", sa.String(24), nullable=False),
        sa.Column("amount_original", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency_original", sa.String(3), nullable=False),
        sa.Column(
            "fx_rate_to_base", sa.Numeric(18, 8), nullable=False, server_default=sa.text("1")
        ),
        sa.Column("amount_base", sa.Numeric(18, 4), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("merchant_raw_sanitized", sa.String(255), nullable=False),
        sa.Column("merchant_normalized", sa.String(255), nullable=True),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("transfer_group_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "primary_tx_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_channel", sa.String(32), nullable=False),
        sa.Column("confidence_score", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column(
            "status", sa.String(24), nullable=False, server_default=sa.text("'needs_review'")
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "tx_type IN ('expense', 'income', 'transfer', 'refund', 'adjustment')",
            name="ck_transactions_tx_type",
        ),
        sa.CheckConstraint(
            "source_channel IN ("
            "'email', 'batch_screenshot', 'receipt_photo', 'voice', "
            "'quick_text', 'csv_pdf', 'reconciliation')",
            name="ck_transactions_source_channel",
        ),
        sa.CheckConstraint(
            "status IN ('auto_confirmed', 'needs_review', 'merged_duplicate')",
            name="ck_transactions_status",
        ),
        sa.CheckConstraint(
            "char_length(currency_original) = 3", name="ck_transactions_currency_len"
        ),
    )
    op.create_index("ix_transactions_user_id", "transactions", ["user_id"])
    op.create_index("ix_transactions_transfer_group_id", "transactions", ["transfer_group_id"])
    op.create_index("ix_transactions_user_occurred_at", "transactions", ["user_id", "occurred_at"])
    op.create_index("ix_transactions_user_status", "transactions", ["user_id", "status"])
    op.create_index(
        "uq_transactions_user_idempotency",
        "transactions",
        ["user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "parser_templates",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("sender_domain", sa.String(255), nullable=False),
        sa.Column("subject_pattern", sa.String(500), nullable=False),
        sa.Column("dom_structure_hash", sa.String(64), nullable=False),
        sa.Column("spec_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'candidate'")),
        sa.Column("shadow_passes", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("hit_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fail_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN ('candidate', 'shadow', 'active', 'degraded')",
            name="ck_parser_templates_status",
        ),
    )
    op.create_index("ix_parser_templates_sender_domain", "parser_templates", ["sender_domain"])
    op.create_index(
        "ix_parser_templates_dom_structure_hash", "parser_templates", ["dom_structure_hash"]
    )
    op.create_index(
        "ix_parser_templates_domain_status", "parser_templates", ["sender_domain", "status"]
    )

    op.create_table(
        "category_memory",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("merchant_text", sa.String(255), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confirm_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_category_memory_user_id", "category_memory", ["user_id"])
    # HNSW cosine similarity index for 768-dim multilingual embeddings
    op.execute(
        "CREATE INDEX ix_category_memory_embedding_hnsw "
        "ON category_memory USING hnsw (embedding vector_cosine_ops);"
    )

    op.create_table(
        "user_rules",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("match_condition_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "target_category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("target_tx_type", sa.String(24), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_user_rules_user_id", "user_rules", ["user_id"])

    op.create_table(
        "recurring_obligations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("merchant_pattern", sa.String(255), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("cadence", sa.String(24), nullable=False),
        sa.Column("next_due_date", sa.Date(), nullable=False),
        sa.Column("is_confirmed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("detected_by", sa.String(16), nullable=False, server_default=sa.text("'user'")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "cadence IN ('monthly', 'yearly', 'weekly')", name="ck_recurring_obligations_cadence"
        ),
        sa.CheckConstraint(
            "detected_by IN ('user', 'agent')", name="ck_recurring_obligations_detected_by"
        ),
        sa.CheckConstraint(
            "char_length(currency) = 3", name="ck_recurring_obligations_currency_len"
        ),
    )
    op.create_index("ix_recurring_obligations_user_id", "recurring_obligations", ["user_id"])

    op.create_table(
        "fx_rates_daily",
        sa.Column("rate_date", sa.Date(), primary_key=True),
        sa.Column("base_currency", sa.String(3), primary_key=True),
        sa.Column("quote_currency", sa.String(3), primary_key=True),
        sa.Column("rate", sa.Numeric(18, 8), nullable=False),
        sa.CheckConstraint(
            "char_length(base_currency) = 3 AND char_length(quote_currency) = 3",
            name="ck_fx_rates_daily_currency_len",
        ),
    )

    op.create_table(
        "ingest_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("extraction_tier", sa.String(32), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "estimated_cost_usd", sa.Numeric(10, 6), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'done', 'failed')", name="ck_ingest_jobs_status"
        ),
        sa.CheckConstraint(
            "extraction_tier IS NULL OR extraction_tier IN "
            "('template', 'llm', 'dropped_otp', 'gmail_verify')",
            name="ck_ingest_jobs_extraction_tier",
        ),
    )
    op.create_index("ix_ingest_jobs_user_id", "ingest_jobs", ["user_id"])

    # 3. Seed default multilingual categories (EN / VI / JA) idempotently
    for slug, name_en, name_vi, name_ja, icon, kind in DEFAULT_CATEGORIES:
        op.execute(
            sa.text(
                """
                INSERT INTO categories (user_id, slug, name_en, name_vi, name_ja, icon, kind)
                VALUES (NULL, :slug, :name_en, :name_vi, :name_ja, :icon, :kind)
                ON CONFLICT (slug) WHERE user_id IS NULL DO NOTHING
                """
            ).bindparams(
                slug=slug,
                name_en=name_en,
                name_vi=name_vi,
                name_ja=name_ja,
                icon=icon,
                kind=kind,
            )
        )

    # 4. Create non-superuser NOBYPASSRLS roles (`anflow_app` and `readonly_agent`)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anflow_app') THEN
                CREATE ROLE anflow_app LOGIN PASSWORD 'anflow_app_dev'
                    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'readonly_agent') THEN
                CREATE ROLE readonly_agent LOGIN PASSWORD 'readonly_agent_dev'
                    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
            END IF;
        END
        $$;
        """
    )

    # 5. Narrow SECURITY DEFINER function for inbound webhook alias lookup
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_user_id_by_alias(p_alias TEXT)
        RETURNS UUID
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = public, pg_temp
        AS $$
            SELECT id FROM public.users WHERE ingest_alias_token = p_alias LIMIT 1;
        $$;
        """
    )

    # 6. Least-privilege grants
    op.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC;")
    op.execute("GRANT USAGE ON SCHEMA public TO anflow_app, readonly_agent;")
    op.execute(
        """
        GRANT SELECT, INSERT, UPDATE, DELETE ON
            users, accounts, categories, transactions, parser_templates,
            category_memory, user_rules, recurring_obligations, fx_rates_daily, ingest_jobs
        TO anflow_app;
        """
    )
    op.execute(
        """
        GRANT SELECT ON
            users, accounts, categories, transactions, parser_templates,
            category_memory, user_rules, recurring_obligations, fx_rates_daily, ingest_jobs
        TO readonly_agent;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION resolve_user_id_by_alias(TEXT) FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION resolve_user_id_by_alias(TEXT) TO anflow_app;")

    # 7. Strict PostgreSQL Row-Level Security (RLS) on every user-owned table
    # Using NULLIF(..., '')::uuid ensures unset/empty session GUCs fail CLOSED (0 rows).
    uid_expr = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"

    # 7a. `users` table: tenant can only see/update their own profile row
    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE users FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON users
            FOR ALL
            USING (id = {uid_expr})
            WITH CHECK (id = {uid_expr});
        """
    )

    # 7b. Strictly user-owned tables
    for table_name in STRICT_USER_ID_TABLES:
        op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table_name}
                FOR ALL
                USING (user_id = {uid_expr})
                WITH CHECK (user_id = {uid_expr});
            """
        )

    # 7c. `categories`: readable for system defaults (user_id IS NULL) + own custom categories;
    #     writable ONLY for own custom categories.
    op.execute("ALTER TABLE categories ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE categories FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation_select ON categories
            FOR SELECT
            USING (user_id IS NULL OR user_id = {uid_expr});
        """
    )
    op.execute(
        f"""
        CREATE POLICY tenant_isolation_insert ON categories
            FOR INSERT
            WITH CHECK (user_id = {uid_expr});
        """
    )
    op.execute(
        f"""
        CREATE POLICY tenant_isolation_update ON categories
            FOR UPDATE
            USING (user_id = {uid_expr})
            WITH CHECK (user_id = {uid_expr});
        """
    )
    op.execute(
        f"""
        CREATE POLICY tenant_isolation_delete ON categories
            FOR DELETE
            USING (user_id = {uid_expr});
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS resolve_user_id_by_alias(TEXT);")

    # Drop tables in reverse FK order
    op.drop_table("ingest_jobs")
    op.drop_table("fx_rates_daily")
    op.drop_table("recurring_obligations")
    op.drop_table("user_rules")
    op.drop_table("category_memory")
    op.drop_table("parser_templates")
    op.drop_table("transactions")
    op.drop_table("categories")
    op.drop_table("accounts")
    op.drop_table("users")
