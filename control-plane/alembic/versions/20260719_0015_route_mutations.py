"""Add durable provider route mutation outbox and per-route guards.

Revision ID: 20260719_0015
Revises: 20260719_0014
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0015"
down_revision: str | None = "20260719_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_route_mutation_guards",
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("active_mutation_id", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["network_routes.route_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("route_id"),
    )
    op.create_table(
        "network_route_mutations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("mutation_id", sa.String(length=64), nullable=False),
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False),
        sa.Column("from_state", sa.String(length=16), nullable=False),
        sa.Column("target_state", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_node_id", sa.String(length=128), nullable=False),
        sa.Column("prefix", sa.String(length=64), nullable=False),
        sa.Column("desired_enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "provider_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("provider_revision", sa.String(length=64), nullable=True),
        sa.Column("provider_observation_json", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("provider_applied_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["network_routes.route_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_network_route_mutation_idempotency",
        ),
    )
    op.create_index(
        "ix_network_route_mutations_mutation_id",
        "network_route_mutations",
        ["mutation_id"],
        unique=True,
    )
    op.create_index(
        "ix_network_route_mutations_route_id",
        "network_route_mutations",
        ["route_id"],
    )
    op.create_index(
        "ix_network_route_mutations_status_created",
        "network_route_mutations",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_network_route_mutations_route_created",
        "network_route_mutations",
        ["route_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("network_route_mutations")
    op.drop_table("network_route_mutation_guards")
