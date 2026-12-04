"""Serialize managed-node Agent upgrades until Overlay enrollment settles.

Revision ID: 20260727_0048
Revises: 20260724_0047
Create Date: 2026-07-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260727_0048"
down_revision: str | None = "20260724_0047"
branch_labels = None
depends_on = None


def _install_postgresql_audit_triggers() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def upgrade() -> None:
    with op.batch_alter_table("remote_exec_tasks") as batch:
        batch.add_column(
            sa.Column("managed_enrollment_id", sa.String(length=64), nullable=True)
        )
        batch.create_foreign_key(
            "fk_remote_exec_tasks_managed_enrollment_id",
            "device_enrollment_tickets",
            ["managed_enrollment_id"],
            ["enrollment_id"],
            ondelete="RESTRICT",
        )
        batch.create_index(
            "uq_remote_exec_tasks_managed_enrollment_id",
            ["managed_enrollment_id"],
            unique=True,
        )
    _install_postgresql_audit_triggers()


def downgrade() -> None:
    bind = op.get_bind()
    bound_rows = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM remote_exec_tasks "
                "WHERE managed_enrollment_id IS NOT NULL"
            )
        ).scalar()
        or 0
    )
    if bound_rows:
        raise RuntimeError("refusing to discard managed onboarding ordering evidence")
    with op.batch_alter_table("remote_exec_tasks") as batch:
        batch.drop_index("uq_remote_exec_tasks_managed_enrollment_id")
        batch.drop_constraint(
            "fk_remote_exec_tasks_managed_enrollment_id",
            type_="foreignkey",
        )
        batch.drop_column("managed_enrollment_id")
    _install_postgresql_audit_triggers()
