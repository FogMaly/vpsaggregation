"""Add the one-time second-administrator quorum bootstrap marker.

Revision ID: 20260721_0032
Revises: 20260721_0031
Create Date: 2026-07-21
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0032"
down_revision: str | None = "20260721_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "iam_bootstrap_state",
        sa.Column("quorum_bootstrapped_at", sa.DateTime(), nullable=True),
    )
    bind = op.get_bind()
    accounts = sa.table("admin_accounts", sa.column("id", sa.Integer()))
    bootstrap = sa.table(
        "iam_bootstrap_state",
        sa.column("id", sa.Integer()),
        sa.column("quorum_bootstrapped_at", sa.DateTime()),
    )
    account_count = int(
        bind.execute(sa.select(sa.func.count()).select_from(accounts)).scalar_one()
    )
    if account_count >= 2:
        bind.execute(
            sa.update(bootstrap)
            .where(bootstrap.c.id == 1)
            .values(quorum_bootstrapped_at=datetime.utcnow())
        )


def downgrade() -> None:
    bind = op.get_bind()
    marker = bind.execute(
        sa.text(
            "SELECT quorum_bootstrapped_at FROM iam_bootstrap_state WHERE id = 1"
        )
    ).scalar_one_or_none()
    if marker is not None:
        raise RuntimeError("refusing to discard used administrator quorum bootstrap latch")
    op.drop_column("iam_bootstrap_state", "quorum_bootstrapped_at")
