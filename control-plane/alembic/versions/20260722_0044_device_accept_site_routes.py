"""Persist Owner-approved device route acceptance.

Revision ID: 20260722_0044
Revises: 20260722_0043
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0044"
down_revision: str | None = "20260722_0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.add_column(
            sa.Column(
                "accept_site_routes",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    enabled = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM device_enrollment_tickets "
                "WHERE accept_site_routes = TRUE"
            )
        ).scalar()
        or 0
    )
    if enabled:
        raise RuntimeError("refusing to discard approved device route acceptance")
    with op.batch_alter_table("device_enrollment_tickets") as batch:
        batch.drop_column("accept_site_routes")
    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
