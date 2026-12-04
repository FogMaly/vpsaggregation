"""Add budgeted active network probes and path evidence.

Revision ID: 20260719_0020
Revises: 20260719_0019
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0020"
down_revision: str | None = "20260719_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_probe_budgets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("budget_id", sa.String(length=64), nullable=False),
        sa.Column("source_node_id", sa.String(length=64), nullable=False),
        sa.Column("window_started_at", sa.DateTime(), nullable=False),
        sa.Column("window_ends_at", sa.DateTime(), nullable=False),
        sa.Column("max_cost", sa.Integer(), nullable=False),
        sa.Column("used_cost", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["source_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_node_id",
            "window_started_at",
            name="uq_network_probe_budget_node_window",
        ),
    )
    op.create_index("ix_network_probe_budgets_budget_id", "network_probe_budgets", ["budget_id"], unique=True)
    op.create_index("ix_network_probe_budgets_source_node_id", "network_probe_budgets", ["source_node_id"])
    op.create_index("ix_network_probe_budget_window", "network_probe_budgets", ["window_ends_at"])

    op.create_table(
        "network_probe_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("source_node_id", sa.String(length=64), nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("target_provider_node_id", sa.String(length=128), nullable=False),
        sa.Column("target_address", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("packet_count", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("mtu_probe_sizes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("budget_cost", sa.Integer(), nullable=False),
        sa.Column("budget_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["source_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["budget_id"], ["network_probe_budgets.budget_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_network_probe_task_idempotency"),
    )
    op.create_index("ix_network_probe_tasks_task_id", "network_probe_tasks", ["task_id"], unique=True)
    op.create_index("ix_network_probe_tasks_source_node_id", "network_probe_tasks", ["source_node_id"])
    op.create_index("ix_network_probe_tasks_target_node_id", "network_probe_tasks", ["target_node_id"])
    op.create_index("ix_network_probe_task_claim", "network_probe_tasks", ["source_node_id", "state", "expires_at"])
    op.create_index("ix_network_probe_task_pair_created", "network_probe_tasks", ["source_node_id", "target_node_id", "created_at"])

    op.create_table(
        "network_probe_samples",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sample_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("source_node_id", sa.String(length=64), nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=False),
        sa.Column("path_type", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("explanation", sa.String(length=512), nullable=False),
        sa.Column("relay_region", sa.String(length=32), nullable=True),
        sa.Column("endpoint", sa.String(length=255), nullable=True),
        sa.Column("rtt_ms", sa.Float(), nullable=True),
        sa.Column("jitter_ms", sa.Float(), nullable=True),
        sa.Column("packet_loss_pct", sa.Float(), nullable=True),
        sa.Column("mtu", sa.Integer(), nullable=True),
        sa.Column("nat_mapping_v4", sa.String(length=128), nullable=True),
        sa.Column("nat_mapping_v6", sa.String(length=128), nullable=True),
        sa.Column("mapping_varies_by_destination", sa.Boolean(), nullable=True),
        sa.Column("udp_available", sa.Boolean(), nullable=True),
        sa.Column("ipv4_available", sa.Boolean(), nullable=True),
        sa.Column("ipv6_available", sa.Boolean(), nullable=True),
        sa.Column("preferred_relay", sa.String(length=32), nullable=True),
        sa.Column("successful", sa.Boolean(), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["network_probe_tasks.task_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", name="uq_network_probe_sample_task"),
    )
    op.create_index("ix_network_probe_samples_sample_id", "network_probe_samples", ["sample_id"], unique=True)
    op.create_index("ix_network_probe_samples_source_node_id", "network_probe_samples", ["source_node_id"])
    op.create_index("ix_network_probe_samples_target_node_id", "network_probe_samples", ["target_node_id"])
    op.create_index("ix_network_probe_sample_pair_time", "network_probe_samples", ["source_node_id", "target_node_id", "observed_at"])
    op.create_index("ix_network_probe_sample_path_time", "network_probe_samples", ["path_type", "observed_at"])

    op.create_table(
        "network_path_transitions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("transition_id", sa.String(length=64), nullable=False),
        sa.Column("sample_id", sa.String(length=64), nullable=False),
        sa.Column("source_node_id", sa.String(length=64), nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=False),
        sa.Column("from_path", sa.String(length=16), nullable=False),
        sa.Column("to_path", sa.String(length=16), nullable=False),
        sa.Column("scope", sa.String(length=24), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["sample_id"], ["network_probe_samples.sample_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_network_path_transitions_transition_id", "network_path_transitions", ["transition_id"], unique=True)
    op.create_index("ix_network_path_transitions_source_node_id", "network_path_transitions", ["source_node_id"])
    op.create_index("ix_network_path_transitions_target_node_id", "network_path_transitions", ["target_node_id"])
    op.create_index("ix_network_path_transition_pair_time", "network_path_transitions", ["source_node_id", "target_node_id", "observed_at"])


def downgrade() -> None:
    op.drop_table("network_path_transitions")
    op.drop_table("network_probe_samples")
    op.drop_table("network_probe_tasks")
    op.drop_table("network_probe_budgets")
