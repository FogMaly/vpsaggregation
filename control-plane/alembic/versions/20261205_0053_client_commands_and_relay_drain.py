"""Add client_commands table and DB-backed relay drain / policy columns on nodes (D8).

Revision ID: 20261205_0053
Revises: 20261203_0052
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261205_0053"
down_revision = "20261203_0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_commands",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("args_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_client_commands_node_id", "client_commands", ["node_id"], unique=False)
    op.create_index(
        "ix_client_commands_node_status_created",
        "client_commands",
        ["node_id", "status", "created_at"],
        unique=False,
    )

    op.add_column(
        "nodes",
        sa.Column("relay_drained", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("nodes", sa.Column("relay_drained_at", sa.DateTime(), nullable=True))
    op.add_column("nodes", sa.Column("relay_drain_reason", sa.String(length=256), nullable=True))
    op.add_column("nodes", sa.Column("relay_drained_by", sa.String(length=128), nullable=True))
    op.add_column("nodes", sa.Column("relay_parallelism_cap", sa.Integer(), nullable=True))
    op.add_column("nodes", sa.Column("relay_rate_limit_mbps", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("nodes", "relay_rate_limit_mbps")
    op.drop_column("nodes", "relay_parallelism_cap")
    op.drop_column("nodes", "relay_drained_by")
    op.drop_column("nodes", "relay_drain_reason")
    op.drop_column("nodes", "relay_drained_at")
    op.drop_column("nodes", "relay_drained")

    op.drop_index("ix_client_commands_node_status_created", table_name="client_commands")
    op.drop_index("ix_client_commands_node_id", table_name="client_commands")
    op.drop_table("client_commands")
