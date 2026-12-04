"""Add replica-safe leases for route mutation reconciliation.

Revision ID: 20260722_0039
Revises: 20260722_0038
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0039"
down_revision: str | None = "20260722_0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("network_route_mutations") as batch:
        batch.add_column(sa.Column("lease_token", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("lease_expires_at", sa.DateTime(), nullable=True))
        batch.create_index(
            "ix_network_route_mutations_reconcile_lease",
            ["status", "lease_expires_at", "updated_at"],
            unique=False,
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    with op.batch_alter_table("network_route_mutations") as batch:
        batch.drop_index("ix_network_route_mutations_reconcile_lease")
        batch.drop_column("lease_expires_at")
        batch.drop_column("lease_token")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
