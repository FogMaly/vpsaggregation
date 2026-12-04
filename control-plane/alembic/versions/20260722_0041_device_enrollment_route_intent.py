"""Persist approved site-gateway route intent on device enrollments.

Revision ID: 20260722_0041
Revises: 20260722_0040
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0041"
down_revision: str | None = "20260722_0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.add_column(sa.Column("site_id", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column(
                "advertise_routes_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_column("advertise_routes_json")
        batch.drop_column("site_id")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
