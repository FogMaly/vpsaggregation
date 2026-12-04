"""Add Agent API v2 workload token state and shared budgets.

Revision ID: 20260719_0021
Revises: 20260719_0020
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0021"
down_revision: str | None = "20260719_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_workload_jtis",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("jti_hash", sa.String(length=64), nullable=False),
        sa.Column("workload_id", sa.String(length=128), nullable=True),
        sa.Column("subject", sa.String(length=255), nullable=True),
        sa.Column("trust_domain", sa.String(length=253), nullable=True),
        sa.Column("cert_fingerprint_sha256", sa.String(length=64), nullable=True),
        sa.Column("issued_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by", sa.String(length=192), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jti_hash", name="uq_agent_workload_jti_hash"),
    )
    op.create_index(
        "ix_agent_workload_jtis_jti_hash",
        "agent_workload_jtis",
        ["jti_hash"],
        unique=True,
    )
    op.create_index(
        "ix_agent_workload_jti_expiry",
        "agent_workload_jtis",
        ["expires_at"],
    )
    op.create_index(
        "ix_agent_workload_jti_revoked",
        "agent_workload_jtis",
        ["revoked_at"],
    )

    op.create_table(
        "agent_workload_budgets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("workload_id", sa.String(length=128), nullable=False),
        sa.Column("trust_domain", sa.String(length=253), nullable=False),
        sa.Column("budget_kind", sa.String(length=16), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workload_id",
            "trust_domain",
            "budget_kind",
            "window_start",
            name="uq_agent_workload_budget_window",
        ),
    )
    op.create_index(
        "ix_agent_workload_budgets_workload_id",
        "agent_workload_budgets",
        ["workload_id"],
    )
    op.create_index(
        "ix_agent_workload_budget_window",
        "agent_workload_budgets",
        ["budget_kind", "window_start"],
    )


def downgrade() -> None:
    op.drop_table("agent_workload_budgets")
    op.drop_table("agent_workload_jtis")
