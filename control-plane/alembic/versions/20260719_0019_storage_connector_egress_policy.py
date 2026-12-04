"""Add fail-closed storage connector egress policy.

Revision ID: 20260719_0019
Revises: 20260719_0018
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0019"
down_revision: str | None = "20260719_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("storage_connectors") as batch:
        batch.add_column(
            sa.Column(
                "egress_allow_cidrs_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )
        batch.add_column(
            sa.Column(
                "egress_allow_hostnames_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("storage_connectors") as batch:
        batch.drop_column("egress_allow_hostnames_json")
        batch.drop_column("egress_allow_cidrs_json")
