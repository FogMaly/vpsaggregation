"""Add claim-bound completion fields to remote execution tasks.

Revision ID: 20260722_0037
Revises: 20260721_0036
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0037"
down_revision: str | None = "20260721_0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("remote_exec_tasks") as batch:
        # Actor IDs are issued by the authenticated principal layer and may
        # include an external subject prefix.  The old baseline allowed only
        # 64 bytes, which silently truncated/blocked legitimate OIDC subjects.
        batch.alter_column(
            "created_by",
            existing_type=sa.String(length=64),
            type_=sa.String(length=128),
            existing_nullable=False,
        )
        batch.add_column(
            sa.Column("claim_token_hash", sa.String(length=64), nullable=True)
        )
        batch.add_column(sa.Column("claim_expires_at", sa.DateTime(), nullable=True))
        batch.add_column(
            sa.Column("result_digest", sa.String(length=64), nullable=True)
        )
        batch.create_index(
            "ix_remote_exec_tasks_claim_expires_at",
            ["claim_expires_at"],
            unique=False,
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    oversized_actor_rows = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM remote_exec_tasks "
                "WHERE length(created_by) > 64"
            )
        ).scalar()
        or 0
    )
    evidence_rows = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM remote_exec_tasks "
                "WHERE claim_token_hash IS NOT NULL "
                "OR claim_expires_at IS NOT NULL "
                "OR result_digest IS NOT NULL"
            )
        ).scalar()
        or 0
    )
    if oversized_actor_rows:
        raise RuntimeError("refusing to narrow remote execution actor identifiers")
    if evidence_rows:
        raise RuntimeError("refusing to discard remote execution claim/result evidence")

    with op.batch_alter_table("remote_exec_tasks") as batch:
        batch.drop_index("ix_remote_exec_tasks_claim_expires_at")
        batch.drop_column("result_digest")
        batch.drop_column("claim_expires_at")
        batch.drop_column("claim_token_hash")
        batch.alter_column(
            "created_by",
            existing_type=sa.String(length=128),
            type_=sa.String(length=64),
            existing_nullable=False,
        )
    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
