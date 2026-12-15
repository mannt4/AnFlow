"""Allow `import_statement` in `agent_action_proposals.action_type` check constraint.

Revision ID: 0006_agent_statement_import
Revises: 0005_agent_threads_proposals
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006_agent_statement_import"
down_revision: str | Sequence[str] | None = "0005_agent_threads_proposals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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


def downgrade() -> None:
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
        "'upsert_fixed_obligation', 'update_budget_profile')",
    )
