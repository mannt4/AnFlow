"""Copilot v2 schema: canonical_brand, merchant_entity_memory (pgvector+RLS),
working_memory_json, monotonic message seq_num, extended HITL actions & analytical view.

Revision ID: 0008_copilot_v2_entities_memory
Revises: 0007_tabular_schema_specs
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0008_copilot_v2_entities_memory"
down_revision: str | Sequence[str] | None = "0007_tabular_schema_specs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. transactions.canonical_brand
    op.add_column(
        "transactions",
        sa.Column("canonical_brand", sa.String(120), nullable=True),
    )
    op.create_index(
        "ix_transactions_user_canonical_brand",
        "transactions",
        ["user_id", "canonical_brand"],
    )

    # 2. merchant_entity_memory (unified pgvector + alias/negative-alias store under strict RLS)
    op.create_table(
        "merchant_entity_memory",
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
        sa.Column("merchant_key", sa.String(255), nullable=False),
        sa.Column("canonical_brand", sa.String(120), nullable=True),
        sa.Column("display_label", sa.String(160), nullable=True),
        sa.Column(
            "aliases_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "excluded_brands_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("semantic_note", sa.Text(), nullable=True),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("tx_type_hint", sa.String(24), nullable=True),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column(
            "source",
            sa.String(24),
            nullable=False,
            server_default=sa.text("'llm_ingestion'"),
        ),
        sa.Column("confidence", sa.Float(), nullable=False, server_default=sa.text("0.9")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "source IN ('user_taught', 'brand_lexicon', 'llm_ingestion', 'backfill')",
            name="ck_merchant_entity_memory_source",
        ),
        sa.CheckConstraint(
            "tx_type_hint IS NULL OR tx_type_hint IN "
            "('expense', 'income', 'transfer', 'refund', 'adjustment')",
            name="ck_merchant_entity_memory_tx_type_hint",
        ),
    )
    op.create_index("ix_merchant_entity_memory_user_id", "merchant_entity_memory", ["user_id"])
    op.create_index(
        "uq_merchant_entity_memory_user_key",
        "merchant_entity_memory",
        ["user_id", "merchant_key"],
        unique=True,
    )
    op.create_index(
        "ix_merchant_entity_memory_user_brand",
        "merchant_entity_memory",
        ["user_id", "canonical_brand"],
    )
    op.execute(
        "CREATE INDEX ix_merchant_entity_memory_embedding_hnsw "
        "ON merchant_entity_memory USING hnsw (embedding vector_cosine_ops);"
    )

    uid_expr = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON merchant_entity_memory TO anflow_app;")
    op.execute("GRANT SELECT ON merchant_entity_memory TO readonly_agent;")
    op.execute("ALTER TABLE merchant_entity_memory ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE merchant_entity_memory FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON merchant_entity_memory
            FOR ALL
            USING (user_id = {uid_expr})
            WITH CHECK (user_id = {uid_expr});
        """
    )

    # 3. agent_threads.working_memory_json & agent_messages.seq_num
    op.add_column(
        "agent_threads",
        sa.Column(
            "working_memory_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "agent_messages",
        sa.Column(
            "seq_num",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.execute(
        """
        WITH ordered AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY thread_id
                       ORDER BY created_at ASC,
                                CASE WHEN role = 'user' THEN 0 ELSE 1 END ASC,
                                id ASC
                   ) AS rn
            FROM agent_messages
        )
        UPDATE agent_messages m
        SET seq_num = ordered.rn
        FROM ordered
        WHERE m.id = ordered.id;
        """
    )
    op.create_index(
        "ix_agent_messages_thread_seq",
        "agent_messages",
        ["thread_id", "seq_num"],
    )

    # 4. Expand agent_action_proposals action_type check constraint for Copilot v2 HITL actions
    op.drop_constraint(
        "ck_agent_action_proposals_action_type",
        "agent_action_proposals",
        type_="check",
    )
    op.create_check_constraint(
        "ck_agent_action_proposals_action_type",
        "agent_action_proposals",
        "action_type IN ("
        "'log_transaction', 'update_transaction', "
        "'upsert_fixed_obligation', 'update_budget_profile', 'import_statement', "
        "'teach_merchant_rule', 'reconcile_account_balance')",
    )

    # 5. Append canonical_brand & account_usage_mode to security_invoker analytical view
    op.execute(
        """
        CREATE OR REPLACE VIEW v_spending_transactions
        WITH (security_invoker = true) AS
        SELECT
            t.id,
            t.user_id,
            t.account_id,
            a.name AS account_name,
            a.account_type,
            t.tx_type,
            t.amount_original,
            t.currency_original,
            t.fx_rate_to_base,
            t.amount_base,
            t.occurred_at,
            t.merchant_raw_sanitized,
            t.merchant_normalized,
            t.category_id,
            c.slug AS category_slug,
            c.name_en AS category_name_en,
            c.name_vi AS category_name_vi,
            c.name_ja AS category_name_ja,
            t.source_channel,
            t.confidence_score,
            t.status,
            t.transfer_group_id,
            t.canonical_brand,
            a.usage_mode AS account_usage_mode
        FROM public.transactions t
        LEFT JOIN public.categories c ON c.id = t.category_id
        LEFT JOIN public.accounts a ON a.id = t.account_id
        WHERE t.status != 'merged_duplicate';
        """
    )
    op.execute("GRANT SELECT ON v_spending_transactions TO anflow_app, readonly_agent;")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_spending_transactions;")
    op.execute(
        """
        CREATE OR REPLACE VIEW v_spending_transactions
        WITH (security_invoker = true) AS
        SELECT
            t.id,
            t.user_id,
            t.account_id,
            a.name AS account_name,
            a.account_type,
            t.tx_type,
            t.amount_original,
            t.currency_original,
            t.fx_rate_to_base,
            t.amount_base,
            t.occurred_at,
            t.merchant_raw_sanitized,
            t.merchant_normalized,
            t.category_id,
            c.slug AS category_slug,
            c.name_en AS category_name_en,
            c.name_vi AS category_name_vi,
            c.name_ja AS category_name_ja,
            t.source_channel,
            t.confidence_score,
            t.status,
            t.transfer_group_id
        FROM public.transactions t
        LEFT JOIN public.categories c ON c.id = t.category_id
        LEFT JOIN public.accounts a ON a.id = t.account_id
        WHERE t.status != 'merged_duplicate';
        """
    )
    op.execute("GRANT SELECT ON v_spending_transactions TO anflow_app, readonly_agent;")

    op.drop_constraint(
        "ck_agent_action_proposals_action_type",
        "agent_action_proposals",
        type_="check",
    )
    op.create_check_constraint(
        "ck_agent_action_proposals_action_type",
        "agent_action_proposals",
        "action_type IN ("
        "'log_transaction', 'update_transaction', "
        "'upsert_fixed_obligation', 'update_budget_profile', 'import_statement')",
    )

    op.drop_index("ix_agent_messages_thread_seq", table_name="agent_messages")
    op.drop_column("agent_messages", "seq_num")
    op.drop_column("agent_threads", "working_memory_json")

    op.drop_table("merchant_entity_memory")

    op.drop_index("ix_transactions_user_canonical_brand", table_name="transactions")
    op.drop_column("transactions", "canonical_brand")
