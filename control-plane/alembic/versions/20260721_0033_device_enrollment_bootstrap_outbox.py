"""Add durable device enrollment PAK creation outbox.

Revision ID: 20260721_0033
Revises: 20260721_0032
Create Date: 2026-07-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0033"
down_revision: str | None = "20260721_0032"
branch_labels = None
depends_on = None


STATES = (
    "prepared",
    "reconciling",
    "completed",
    "reconciliation_required",
)


def _values(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "device_enrollment_bootstrap_guards",
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("active_mutation_id", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("provider"),
    )
    op.create_table(
        "device_enrollment_bootstrap_mutations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("mutation_id", sa.String(length=64), nullable=False),
        sa.Column("enrollment_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=32), nullable=False),
        sa.Column("reusable", sa.Boolean(), nullable=False),
        sa.Column("ephemeral", sa.Boolean(), nullable=False),
        sa.Column("expiration_at", sa.DateTime(), nullable=False),
        sa.Column("acl_tags_json", sa.Text(), nullable=False),
        sa.Column("provider_baseline_json", sa.Text(), nullable=False),
        sa.Column("provider_observation_json", sa.Text(), nullable=True),
        sa.Column("provider_key_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("provider_applied_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            f"state IN ({_values(STATES)})",
            name="ck_device_enrollment_bootstrap_mutation_state",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="ck_device_enrollment_bootstrap_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["enrollment_id"],
            ["device_enrollment_tickets.enrollment_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_mutations_mutation_id",
        "device_enrollment_bootstrap_mutations",
        ["mutation_id"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_mutations_enrollment_id",
        "device_enrollment_bootstrap_mutations",
        ["enrollment_id"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_state_updated",
        "device_enrollment_bootstrap_mutations",
        ["state", "updated_at"],
    )
    op.create_index(
        "ix_device_enrollment_bootstrap_lease",
        "device_enrollment_bootstrap_mutations",
        ["lease_expires_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    count = int(
        bind.execute(
            sa.text("SELECT count(*) FROM device_enrollment_bootstrap_mutations")
        ).scalar()
        or 0
    )
    if count:
        raise RuntimeError("refusing to discard device enrollment bootstrap history")
    op.drop_table("device_enrollment_bootstrap_mutations")
    op.drop_table("device_enrollment_bootstrap_guards")
