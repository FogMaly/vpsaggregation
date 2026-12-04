"""Add one-time, server-side MFA login challenges.

Revision ID: 20260721_0036
Revises: 20260721_0035
Create Date: 2026-07-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260721_0036"
down_revision: str | None = "20260721_0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_login_challenges",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("challenge_digest", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column(
            "failed_attempt_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.CheckConstraint(
            "failed_attempt_count >= 0",
            name="ck_admin_login_challenge_failed_attempt_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "challenge_digest", name="uq_admin_login_challenge_digest"
        ),
    )
    op.create_index(
        "ix_admin_login_challenges_account_id",
        "admin_login_challenges",
        ["account_id"],
    )
    op.create_index(
        "ix_admin_login_challenges_expiry",
        "admin_login_challenges",
        ["expires_at", "consumed_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    rows = int(
        bind.execute(sa.text("SELECT count(*) FROM admin_login_challenges")).scalar()
        or 0
    )
    if rows:
        raise RuntimeError("refusing to discard administrator login challenge evidence")
    op.drop_index(
        "ix_admin_login_challenges_expiry", table_name="admin_login_challenges"
    )
    op.drop_index(
        "ix_admin_login_challenges_account_id", table_name="admin_login_challenges"
    )
    op.drop_table("admin_login_challenges")
    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
