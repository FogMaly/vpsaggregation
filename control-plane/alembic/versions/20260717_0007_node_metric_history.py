"""Add node heartbeat metric history.

Revision ID: 20260717_0007
Revises: 20260714_0006
Create Date: 2026-07-17
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260717_0007"
down_revision: Union[str, Sequence[str], None] = "20260714_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "node_metric_samples",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("rtt_ms", sa.Float(), nullable=True),
        sa.Column("packet_loss_pct", sa.Float(), nullable=True),
        sa.Column("cpu_usage_pct", sa.Float(), nullable=True),
        sa.Column("memory_usage_pct", sa.Float(), nullable=True),
        sa.Column("disk_used_pct", sa.Float(), nullable=True),
        sa.Column("free_bandwidth_mbps", sa.Float(), nullable=True),
        sa.Column("load1", sa.Float(), nullable=True),
        sa.Column("load5", sa.Float(), nullable=True),
        sa.Column("load15", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_node_metric_samples_node_id", "node_metric_samples", ["node_id"], unique=False)
    op.create_index("ix_node_metric_samples_observed_at", "node_metric_samples", ["observed_at"], unique=False)
    op.create_index("ix_node_metric_samples_node_time", "node_metric_samples", ["node_id", "observed_at"], unique=False)
    op.execute(
        """
        INSERT INTO node_metric_samples (
            node_id, observed_at, rtt_ms, packet_loss_pct, cpu_usage_pct,
            memory_usage_pct, disk_used_pct, free_bandwidth_mbps,
            load1, load5, load15
        )
        SELECT
            node_id, last_heartbeat_at, rtt_ms, packet_loss_pct, cpu_usage_pct,
            memory_usage_pct, disk_used_pct, free_bandwidth_mbps,
            load1, load5, load15
        FROM nodes
        WHERE last_heartbeat_at IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_index("ix_node_metric_samples_node_time", table_name="node_metric_samples")
    op.drop_index("ix_node_metric_samples_observed_at", table_name="node_metric_samples")
    op.drop_index("ix_node_metric_samples_node_id", table_name="node_metric_samples")
    op.drop_table("node_metric_samples")
