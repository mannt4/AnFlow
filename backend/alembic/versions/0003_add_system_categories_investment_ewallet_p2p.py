"""Seed 3 new system categories: investment_savings, ewallet_topup, p2p_settlement.

Revision ID: 0003_sys_cats_inv_ewallet_p2p
Revises: 0002_m2_queue_alerts_views
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_sys_cats_inv_ewallet_p2p"
down_revision: str | Sequence[str] | None = "0002_m2_queue_alerts_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_SYSTEM_CATEGORIES: list[tuple[str, str, str, str, str, str]] = [
    # (slug, name_en, name_vi, name_ja, icon, kind)
    (
        "investment_savings",
        "Investments & Savings",
        "Đầu tư & Tiết kiệm",
        "投資・貯蓄",
        "trending-up",
        "transfer",
    ),
    (
        "ewallet_topup",
        "E-Wallet & Transit Top-up",
        "Nạp ví & Thẻ tàu",
        "電子マネー・チャージ",
        "wallet",
        "transfer",
    ),
    (
        "p2p_settlement",
        "Split Bill & P2P",
        "Chia tiền & Bạn bè",
        "割り勘・個人間送金",
        "users",
        "expense",
    ),
]


def upgrade() -> None:
    for slug, name_en, name_vi, name_ja, icon, kind in NEW_SYSTEM_CATEGORIES:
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


def downgrade() -> None:
    for slug, *_ in NEW_SYSTEM_CATEGORIES:
        op.execute(
            sa.text(
                """
                DELETE FROM categories
                WHERE user_id IS NULL AND slug = :slug
                """
            ).bindparams(slug=slug)
        )
