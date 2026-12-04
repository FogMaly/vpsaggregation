"""Add durable provider-backed node and identity lifecycle outbox.

Revision ID: 20260719_0017
Revises: 20260719_0016
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0017"
down_revision: str | None = "20260719_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lifecycle_mutation_guards",
        sa.Column("resource_key", sa.String(length=192), nullable=False),
        sa.Column("active_mutation_id", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("resource_key"),
    )
    op.create_table(
        "lifecycle_mutations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("mutation_id", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=16), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("provider_targets_json", sa.Text(), nullable=False),
        sa.Column("provider_progress_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("provider_observation_json", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("provider_applied_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_lifecycle_mutation_idempotency"),
    )
    op.create_index(
        "ix_lifecycle_mutations_mutation_id",
        "lifecycle_mutations",
        ["mutation_id"],
        unique=True,
    )
    op.create_index(
        "ix_lifecycle_mutations_node_id",
        "lifecycle_mutations",
        ["node_id"],
    )
    op.create_index(
        "ix_lifecycle_mutations_status_created",
        "lifecycle_mutations",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_lifecycle_mutations_node_created",
        "lifecycle_mutations",
        ["node_id", "created_at"],
    )
    op.create_index(
        "ix_lifecycle_mutations_resource",
        "lifecycle_mutations",
        ["resource_type", "resource_id"],
    )


def downgrade() -> None:
    op.drop_table("lifecycle_mutations")
    op.drop_table("lifecycle_mutation_guards")
