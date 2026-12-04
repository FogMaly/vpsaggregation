"""Add administrator key ids, assurance evidence, and WebAuthn state.

Revision ID: 20260723_0046
Revises: 20260722_0045
Create Date: 2026-07-23
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260723_0046"
down_revision: str | None = "20260722_0045"
branch_labels = None
depends_on = None


def _install_postgresql_audit_triggers() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def upgrade() -> None:
    with op.batch_alter_table("admin_sessions") as batch:
        batch.add_column(
            sa.Column(
                "refresh_key_id",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'legacy'"),
            )
        )
        batch.add_column(
            sa.Column("previous_refresh_key_id", sa.String(length=64), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "assurance_level",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch.add_column(
            sa.Column(
                "authentication_methods",
                sa.Text(),
                nullable=False,
                server_default=sa.text("'[]'"),
            )
        )
        batch.add_column(
            sa.Column("phishing_resistant_verified_at", sa.DateTime(), nullable=True)
        )
        batch.create_check_constraint(
            "ck_admin_sessions_assurance_level",
            "assurance_level IN (1,2,3)",
        )

    sessions = sa.table(
        "admin_sessions",
        sa.column("auth_method", sa.String(length=32)),
        sa.column("mfa_verified_at", sa.DateTime()),
        sa.column("previous_refresh_token_hash", sa.String(length=64)),
        sa.column("previous_refresh_key_id", sa.String(length=64)),
        sa.column("assurance_level", sa.Integer()),
        sa.column("authentication_methods", sa.Text()),
    )
    op.execute(
        sessions.update()
        .where(sessions.c.previous_refresh_token_hash.is_not(None))
        .values(previous_refresh_key_id="legacy")
    )
    op.execute(
        sessions.update().values(
            assurance_level=sa.case(
                (sessions.c.mfa_verified_at.is_not(None), 2),
                else_=1,
            ),
            authentication_methods=sa.case(
                (
                    sessions.c.auth_method.like("%webauthn%"),
                    '["pwd","webauthn","hwk"]',
                ),
                (
                    sessions.c.auth_method.like("%totp%"),
                    '["pwd","otp"]',
                ),
                (
                    sessions.c.auth_method.like("%recovery%"),
                    '["pwd","recovery"]',
                ),
                (
                    sessions.c.auth_method.like("oidc%"),
                    '["oidc"]',
                ),
                else_='["pwd"]',
            ),
        )
    )

    op.create_table(
        "admin_webauthn_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.String(length=1024), nullable=False),
        sa.Column("credential_data", sa.Text(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("aaguid", sa.String(length=36), nullable=True),
        sa.Column("sign_count", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("transports", sa.Text(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("backup_eligible", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("backed_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "sign_count >= 0", name="ck_admin_webauthn_sign_count_nonnegative"
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "credential_id", name="uq_admin_webauthn_credential_id"
        ),
    )
    op.create_index(
        "ix_admin_webauthn_account_active",
        "admin_webauthn_credentials",
        ["account_id", "revoked_at"],
    )

    op.create_table(
        "admin_webauthn_challenges",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("challenge_digest", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("login_challenge_id", sa.Integer(), nullable=True),
        sa.Column("session_jti_hash", sa.String(length=64), nullable=True),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("state_json", sa.Text(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("failed_attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint(
            "purpose IN ('registration','login','step_up')",
            name="ck_admin_webauthn_challenge_purpose",
        ),
        sa.CheckConstraint(
            "failed_attempt_count >= 0",
            name="ck_admin_webauthn_challenge_failures_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["admin_accounts.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["login_challenge_id"],
            ["admin_login_challenges.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("challenge_digest"),
    )
    op.create_index(
        "ix_admin_webauthn_challenge_expiry",
        "admin_webauthn_challenges",
        ["expires_at", "consumed_at"],
    )
    _install_postgresql_audit_triggers()


def downgrade() -> None:
    bind = op.get_bind()
    protected = int(
        bind.execute(
            sa.text(
                "SELECT "
                "(SELECT count(*) FROM admin_webauthn_credentials) + "
                "(SELECT count(*) FROM admin_webauthn_challenges) + "
                "(SELECT count(*) FROM admin_sessions "
                " WHERE refresh_key_id <> 'legacy' "
                "    OR previous_refresh_key_id IS NOT NULL "
                "    OR phishing_resistant_verified_at IS NOT NULL)"
            )
        ).scalar_one()
    )
    if protected:
        raise RuntimeError(
            "refusing to discard administrator key rotation or WebAuthn evidence"
        )
    op.drop_index(
        "ix_admin_webauthn_challenge_expiry",
        table_name="admin_webauthn_challenges",
    )
    op.drop_table("admin_webauthn_challenges")
    op.drop_index(
        "ix_admin_webauthn_account_active",
        table_name="admin_webauthn_credentials",
    )
    op.drop_table("admin_webauthn_credentials")
    with op.batch_alter_table("admin_sessions") as batch:
        batch.drop_constraint("ck_admin_sessions_assurance_level", type_="check")
        batch.drop_column("phishing_resistant_verified_at")
        batch.drop_column("authentication_methods")
        batch.drop_column("assurance_level")
        batch.drop_column("previous_refresh_key_id")
        batch.drop_column("refresh_key_id")
