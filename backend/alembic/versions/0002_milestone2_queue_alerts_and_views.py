"""Milestone 2 schema additions: async job queue fields, proactive_alerts (RLS), analytical view.

Revision ID: 0002_m2_queue_alerts_views
Revises: 0001_initial_schema_rls
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_m2_queue_alerts_views"
down_revision: str | Sequence[str] | None = "0001_initial_schema_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extend ingest_jobs for Postgres-backed async worker queue (sanitized payloads only)
    op.add_column(
        "ingest_jobs",
        sa.Column(
            "job_type",
            sa.String(48),
            nullable=False,
            server_default=sa.text("'ingest'"),
        ),
    )
    op.add_column(
        "ingest_jobs",
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "ingest_jobs",
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "ingest_jobs",
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ingest_jobs_status_scheduled",
        "ingest_jobs",
        ["status", "scheduled_for", "created_at"],
    )

    # 2. Proactive alerts table (Ghost Subscription Hunter + Weekly Guilt-Free Digest)
    op.create_table(
        "proactive_alerts",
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
        sa.Column("alert_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("dedup_key", sa.String(128), nullable=True),
        sa.Column(
            "is_dismissed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "alert_type IN ("
            "'ghost_subscription', 'weekly_digest', 'spending_anomaly', 'reconcile_reminder')",
            name="ck_proactive_alerts_type",
        ),
    )
    op.create_index("ix_proactive_alerts_user_id", "proactive_alerts", ["user_id"])
    op.create_index(
        "ix_proactive_alerts_user_created",
        "proactive_alerts",
        ["user_id", "created_at"],
    )
    op.create_index(
        "uq_proactive_alerts_user_dedup",
        "proactive_alerts",
        ["user_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL"),
    )

    # 3. RLS & least-privilege grants for proactive_alerts
    uid_expr = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON proactive_alerts TO anflow_app;")
    op.execute("GRANT SELECT ON proactive_alerts TO readonly_agent;")
    op.execute("ALTER TABLE proactive_alerts ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE proactive_alerts FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON proactive_alerts
            FOR ALL
            USING (user_id = {uid_expr})
            WITH CHECK (user_id = {uid_expr});
        """
    )

    # 4. Security-invoker analytical view for Safe SQL (enforces caller's RLS!)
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

    # 5. Narrow SECURITY DEFINER email lookup for auth (anflow_app only, NOT readonly_agent)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION resolve_user_id_by_email(p_email TEXT)
        RETURNS UUID
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = public, pg_temp
        AS $$
            SELECT id FROM public.users WHERE lower(email) = lower(p_email) LIMIT 1;
        $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION resolve_user_id_by_email(TEXT) FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION resolve_user_id_by_email(TEXT) TO anflow_app;")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS resolve_user_id_by_email(TEXT);")
    op.execute("DROP VIEW IF EXISTS v_spending_transactions;")
    op.drop_table("proactive_alerts")
    op.drop_index("ix_ingest_jobs_status_scheduled", table_name="ingest_jobs")
    op.drop_column("ingest_jobs", "scheduled_for")
    op.drop_column("ingest_jobs", "result_json")
    op.drop_column("ingest_jobs", "payload_json")
    op.drop_column("ingest_jobs", "job_type")
