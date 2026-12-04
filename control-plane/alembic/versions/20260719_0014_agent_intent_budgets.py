"""Add atomic shared hourly budgets for external Agent intents.

Revision ID: 20260719_0014
Revises: 20260719_0013
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0014"
down_revision: str | None = "20260719_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_intent_budgets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "agent_id",
            "window_start",
            name="uq_agent_intent_budget_window",
        ),
    )
    op.create_index(
        "ix_agent_intent_budgets_agent_id",
        "agent_intent_budgets",
        ["agent_id"],
    )
    op.create_index(
        "ix_agent_intent_budgets_window_start",
        "agent_intent_budgets",
        ["window_start"],
    )


def downgrade() -> None:
    op.drop_table("agent_intent_budgets")
