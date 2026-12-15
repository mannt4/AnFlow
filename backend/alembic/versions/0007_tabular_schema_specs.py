"""Add shared PII-free `tabular_schema_specs` persisted cache table.

Revision ID: 0007_tabular_schema_specs
Revises: 0006_agent_statement_import
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_tabular_schema_specs"
down_revision: str | Sequence[str] | None = "0006_agent_statement_import"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tabular_schema_specs",
        sa.Column("header_hash", sa.String(64), primary_key=True),
        sa.Column("profile_source", sa.String(32), nullable=False, server_default=sa.text("'llm_1shot_schema'")),
        sa.Column("schema_spec_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("verified_pass_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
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
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON tabular_schema_specs TO anflow_app;")
    op.execute("GRANT SELECT ON tabular_schema_specs TO readonly_agent;")


def downgrade() -> None:
    op.drop_table("tabular_schema_specs")
