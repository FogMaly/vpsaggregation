"""Add a durable, lease-backed retry outbox for device revocation failures.

Revision ID: 20260722_0040
Revises: 20260722_0039
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0040"
down_revision: str | None = "20260722_0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.add_column(
            sa.Column(
                "revoke_attempts",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )
        batch.add_column(sa.Column("revoke_lease_token", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column("revoke_lease_expires_at", sa.DateTime(), nullable=True)
        )
        batch.create_index(
            "ix_device_enrollment_revocation_lease",
            ["state", "error_code", "revoke_lease_expires_at", "updated_at"],
            unique=False,
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_index("ix_device_enrollment_revocation_lease")
        batch.drop_column("revoke_lease_expires_at")
        batch.drop_column("revoke_lease_token")
        batch.drop_column("revoke_attempts")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
