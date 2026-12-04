"""Add local administrator MFA, recovery, lockout, and password security state.

Revision ID: 20260719_0026
Revises: 20260719_0025
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0026"
down_revision: str | None = "20260719_0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("admin_accounts") as batch:
        batch.add_column(
            sa.Column(
                "failed_login_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch.add_column(sa.Column("failed_login_started_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("locked_until", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("password_changed_at", sa.DateTime(), nullable=True))
        batch.create_check_constraint(
            "ck_admin_accounts_failed_login_nonnegative",
            "failed_login_count >= 0",
        )
        batch.create_index("ix_admin_accounts_locked_until", ["locked_until"])

    op.create_table(
        "admin_totp_credentials",
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("last_accepted_counter", sa.BigInteger(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "key_version > 0", name="ck_admin_totp_key_version_positive"
        ),
        sa.CheckConstraint(
            "last_accepted_counter IS NULL OR last_accepted_counter >= 0",
            name="ck_admin_totp_counter_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("account_id"),
    )

    op.create_table(
        "admin_totp_enrollments",
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "key_version > 0",
            name="ck_admin_totp_enrollment_key_version_positive",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("account_id"),
    )
    op.create_index(
        "ix_admin_totp_enrollments_expires_at",
        "admin_totp_enrollments",
        ["expires_at"],
    )

    op.create_table(
        "admin_recovery_codes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("code_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_id",
            "code_digest",
            name="uq_admin_recovery_codes_account_digest",
        ),
    )
    op.create_index(
        "ix_admin_recovery_codes_account_active",
        "admin_recovery_codes",
        ["account_id", "consumed_at"],
    )

    if op.get_bind().dialect.name == "postgresql":
        # Revision 0024 owns the trigger functions. Re-run its catalog installer
        # so these new durable tables receive ENABLE ALWAYS row/TRUNCATE guards.
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    protected_rows = int(
        bind.execute(
            sa.text(
                "SELECT "
                "(SELECT count(*) FROM admin_totp_credentials) + "
                "(SELECT count(*) FROM admin_totp_enrollments) + "
                "(SELECT count(*) FROM admin_recovery_codes) + "
                "(SELECT count(*) FROM admin_accounts "
                " WHERE failed_login_count <> 0 "
                "    OR failed_login_started_at IS NOT NULL "
                "    OR locked_until IS NOT NULL)"
            )
        ).scalar_one()
    )
    if protected_rows:
        raise RuntimeError(
            "cannot downgrade 20260719_0026 while local administrator MFA "
            "or lockout state exists"
        )
    op.drop_index(
        "ix_admin_recovery_codes_account_active",
        table_name="admin_recovery_codes",
    )
    op.drop_table("admin_recovery_codes")
    op.drop_index(
        "ix_admin_totp_enrollments_expires_at",
        table_name="admin_totp_enrollments",
    )
    op.drop_table("admin_totp_enrollments")
    op.drop_table("admin_totp_credentials")
    with op.batch_alter_table("admin_accounts") as batch:
        batch.drop_index("ix_admin_accounts_locked_until")
        batch.drop_constraint(
            "ck_admin_accounts_failed_login_nonnegative", type_="check"
        )
        batch.drop_column("password_changed_at")
        batch.drop_column("locked_until")
        batch.drop_column("failed_login_started_at")
        batch.drop_column("failed_login_count")
