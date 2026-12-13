"""Add usage_mode column to accounts ('daily' | 'occasional_trip' | 'savings_investment').

Revision ID: 0004_account_usage_mode
Revises: 0003_sys_cats_inv_ewallet_p2p
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_account_usage_mode"
down_revision: str | Sequence[str] | None = "0003_sys_cats_inv_ewallet_p2p"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column(
            "usage_mode",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'daily'"),
        ),
    )
    op.create_check_constraint(
        "ck_accounts_usage_mode",
        "accounts",
        "usage_mode IN ('daily', 'occasional_trip', 'savings_investment')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_accounts_usage_mode", "accounts", type_="check")
    op.drop_column("accounts", "usage_mode")
