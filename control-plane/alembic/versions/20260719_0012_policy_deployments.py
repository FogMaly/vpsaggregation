"""Add durable policy deployment outbox and activation guard.

Revision ID: 20260719_0012
Revises: 20260719_0011
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260719_0012"
down_revision: Union[str, Sequence[str], None] = "20260719_0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "network_policy_deployment_guards",
        sa.Column("guard_name", sa.String(length=64), nullable=False),
        sa.Column("active_deployment_id", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("guard_name"),
    )
    op.execute(
        sa.text(
            "INSERT INTO network_policy_deployment_guards "
            "(guard_name, active_deployment_id, updated_at) "
            "VALUES ('active-policy', NULL, CURRENT_TIMESTAMP)"
        )
    )

    op.create_table(
        "network_policy_deployments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("deployment_id", sa.String(length=64), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False, server_default="activate"),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("policy_revision", sa.String(length=64), nullable=False),
        sa.Column("expected_active_revision", sa.String(length=64), nullable=True),
        sa.Column("artifact_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("provider_revision", sa.String(length=64), nullable=True),
        sa.Column("provider_artifact_json", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("provider_applied_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["policy_id"], ["network_policies.policy_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_network_policy_deployment_idempotency"),
    )
    op.create_index(
        "ix_network_policy_deployments_deployment_id",
        "network_policy_deployments",
        ["deployment_id"],
        unique=True,
    )
    op.create_index(
        "ix_network_policy_deployments_policy_id",
        "network_policy_deployments",
        ["policy_id"],
    )
    op.create_index(
        "ix_network_policy_deployments_policy_revision",
        "network_policy_deployments",
        ["policy_revision"],
    )
    op.create_index(
        "ix_network_policy_deployments_status_created",
        "network_policy_deployments",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_network_policy_deployments_policy_created",
        "network_policy_deployments",
        ["policy_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("network_policy_deployments")
    op.drop_table("network_policy_deployment_guards")
