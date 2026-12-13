"""Add RLS-enforced agent_threads, agent_messages, and agent_action_proposals tables.

Revision ID: 0005_agent_threads_proposals
Revises: 0004_account_usage_mode
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_agent_threads_proposals"
down_revision: str | Sequence[str] | None = "0004_account_usage_mode"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AGENT_RLS_TABLES: tuple[str, ...] = (
    "agent_threads",
    "agent_messages",
    "agent_action_proposals",
)


def upgrade() -> None:
    op.create_table(
        "agent_threads",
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
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_agent_threads_user_id", "agent_threads", ["user_id"])
    op.create_index(
        "ix_agent_threads_user_updated",
        "agent_threads",
        ["user_id", "updated_at"],
    )

    op.create_table(
        "agent_messages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "thread_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_threads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_agent_messages_role",
        ),
    )
    op.create_index("ix_agent_messages_user_id", "agent_messages", ["user_id"])
    op.create_index(
        "ix_agent_messages_thread_created",
        "agent_messages",
        ["thread_id", "created_at"],
    )

    op.create_table(
        "agent_action_proposals",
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
            "thread_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agent_threads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action_type", sa.String(48), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "preview_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "status",
            sa.String(24),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column(
            "executed_result_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "action_type IN ("
            "'log_transaction', 'update_transaction', "
            "'upsert_fixed_obligation', 'update_budget_profile')",
            name="ck_agent_action_proposals_action_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'cancelled', 'expired')",
            name="ck_agent_action_proposals_status",
        ),
    )
    op.create_index(
        "ix_agent_action_proposals_user_id",
        "agent_action_proposals",
        ["user_id"],
    )
    op.create_index(
        "ix_agent_action_proposals_thread_created",
        "agent_action_proposals",
        ["thread_id", "created_at"],
    )
    op.create_index(
        "ix_agent_action_proposals_user_status",
        "agent_action_proposals",
        ["user_id", "status"],
    )
    op.create_index(
        "uq_agent_action_proposals_user_idem",
        "agent_action_proposals",
        ["user_id", "idempotency_key"],
        unique=True,
    )

    # Strict PostgreSQL Row-Level Security (RLS) & least-privilege grants
    uid_expr = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    for table_name in AGENT_RLS_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table_name} TO anflow_app;")
        op.execute(f"GRANT SELECT ON {table_name} TO readonly_agent;")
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


def downgrade() -> None:
    op.drop_table("agent_action_proposals")
    op.drop_table("agent_messages")
    op.drop_table("agent_threads")
