"""Add one-time device enrollment tickets and approval state.

Revision ID: 20260721_0031
Revises: 20260719_0030
Create Date: 2026-07-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0031"
down_revision: str | None = "20260719_0030"
branch_labels = None
depends_on = None


STATES = (
    "issued",
    "claimed",
    "approved",
    "bootstrap_issuing",
    "bootstrap_issued",
    "connected",
    "rejected",
    "expired",
    "reconciliation_required",
)
GROUPS = ("compute", "storage", "controller", "relay", "site-gateway")
DEVICE_TYPES = (
    "vps",
    "linux",
    "windows",
    "macos",
    "ios",
    "android",
    "nas",
    "router",
    "other",
)


def _values(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "device_enrollment_tickets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("enrollment_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_hash", sa.String(length=64), nullable=False),
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False, server_default="issued"),
        sa.Column("requested_group", sa.String(length=32), nullable=False, server_default="compute"),
        sa.Column("ephemeral", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("node_id", sa.String(length=64), nullable=True),
        sa.Column("expected_name", sa.String(length=128), nullable=False),
        sa.Column("expected_device_type", sa.String(length=24), nullable=False),
        sa.Column("device_name", sa.String(length=128), nullable=True),
        sa.Column("device_type", sa.String(length=24), nullable=True),
        sa.Column("os_name", sa.String(length=128), nullable=True),
        sa.Column("architecture", sa.String(length=32), nullable=True),
        sa.Column("device_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("source_ip", sa.String(length=45), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("provider_key_id", sa.String(length=128), nullable=True),
        sa.Column("provider_node_id", sa.String(length=128), nullable=True),
        sa.Column("network_enrollment_id", sa.String(length=64), nullable=True),
        sa.Column("identity_id", sa.String(length=64), nullable=True),
        sa.Column("approval_id", sa.String(length=64), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("revoked_by", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("bootstrap_issued_at", sa.DateTime(), nullable=True),
        sa.Column("connected_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(f"state IN ({_values(STATES)})", name="ck_device_enrollment_state"),
        sa.CheckConstraint(
            f"requested_group IN ({_values(GROUPS)})",
            name="ck_device_enrollment_requested_group",
        ),
        sa.CheckConstraint(
            f"device_type IS NULL OR device_type IN ({_values(DEVICE_TYPES)})",
            name="ck_device_enrollment_device_type",
        ),
        sa.CheckConstraint(
            f"expected_device_type IN ({_values(DEVICE_TYPES)})",
            name="ck_device_enrollment_expected_device_type",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_device_enrollment_revision_positive"),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_device_enrollment_tickets_enrollment_id",
        "device_enrollment_tickets",
        ["enrollment_id"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_tickets_ticket_hash",
        "device_enrollment_tickets",
        ["ticket_hash"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_tickets_claim_token_hash",
        "device_enrollment_tickets",
        ["claim_token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_tickets_node_id",
        "device_enrollment_tickets",
        ["node_id"],
    )
    op.create_index(
        "ix_device_enrollment_tickets_network_enrollment_id",
        "device_enrollment_tickets",
        ["network_enrollment_id"],
        unique=True,
    )
    op.create_index(
        "ix_device_enrollment_tickets_identity_id",
        "device_enrollment_tickets",
        ["identity_id"],
    )
    op.create_index(
        "ix_device_enrollment_tickets_approval_id",
        "device_enrollment_tickets",
        ["approval_id"],
    )
    op.create_index(
        "ix_device_enrollment_state_expires",
        "device_enrollment_tickets",
        ["state", "expires_at"],
    )
    op.create_index(
        "ix_device_enrollment_node_state",
        "device_enrollment_tickets",
        ["node_id", "state"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    count = int(
        bind.execute(sa.text("SELECT count(*) FROM device_enrollment_tickets")).scalar() or 0
    )
    if count:
        raise RuntimeError("refusing to discard device enrollment audit state")
    op.drop_table("device_enrollment_tickets")
