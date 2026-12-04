"""Record explicit single-owner privileged approvals.

Revision ID: 20260721_0035
Revises: 20260721_0034
Create Date: 2026-07-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0035"
down_revision: str | None = "20260721_0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("privileged_approval_requests") as batch:
        batch.add_column(
            sa.Column(
                "approval_mode",
                sa.String(length=24),
                nullable=False,
                server_default="independent",
            )
        )
        batch.create_check_constraint(
            "ck_privileged_approval_requests_mode",
            "approval_mode IN ('independent','single_owner')",
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    single_owner_rows = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM privileged_approval_requests "
                "WHERE approval_mode = 'single_owner'"
            )
        ).scalar()
        or 0
    )
    if single_owner_rows:
        raise RuntimeError("refusing to discard single-owner approval evidence")
    with op.batch_alter_table("privileged_approval_requests") as batch:
        batch.drop_constraint(
            "ck_privileged_approval_requests_mode", type_="check"
        )
        batch.drop_column("approval_mode")
    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
