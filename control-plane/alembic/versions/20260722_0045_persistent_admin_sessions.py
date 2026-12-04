"""Add rotating refresh-token state to persistent administrator sessions.

Revision ID: 20260722_0045
Revises: 20260722_0044
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0045"
down_revision: str | None = "20260722_0044"
branch_labels = None
depends_on = None


def _install_postgresql_audit_triggers() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Revision 0024 owns this function. ALTER TABLE keeps existing triggers,
        # while re-running the installer also verifies complete audit coverage.
        op.execute("SELECT public.security_audit_install_triggers()")


def upgrade() -> None:
    with op.batch_alter_table("admin_accounts") as batch:
        batch.add_column(
            sa.Column(
                "auth_version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch.create_check_constraint(
            "ck_admin_accounts_auth_version_positive",
            "auth_version > 0",
        )

    # last_active_at is introduced nullable so existing rows can be backfilled
    # from their durable legacy activity evidence before NOT NULL is enforced.
    with op.batch_alter_table("admin_sessions") as batch:
        batch.add_column(
            sa.Column(
                "version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch.add_column(
            sa.Column(
                "account_auth_version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'active'"),
            )
        )
        # Only a keyed HMAC/SHA-256 digest belongs in either hash column. The
        # opaque browser refresh secret is never persisted.
        batch.add_column(
            sa.Column("refresh_token_hash", sa.String(length=64), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "previous_refresh_token_hash",
                sa.String(length=64),
                nullable=True,
            )
        )
        batch.add_column(
            sa.Column("previous_refresh_valid_until", sa.DateTime(), nullable=True)
        )
        batch.add_column(sa.Column("last_active_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("last_rotated_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("ip_address", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("user_agent", sa.String(length=512), nullable=True))
        batch.create_check_constraint(
            "ck_admin_sessions_version_positive",
            "version > 0",
        )
        batch.create_check_constraint(
            "ck_admin_sessions_account_auth_version_positive",
            "account_auth_version > 0",
        )
        batch.create_check_constraint(
            "ck_admin_sessions_status",
            "status IN ('active','revoked')",
        )

    sessions = sa.table(
        "admin_sessions",
        sa.column("revoked_at", sa.DateTime()),
        sa.column("status", sa.String(length=16)),
        sa.column("issued_at", sa.DateTime()),
        sa.column("last_seen_at", sa.DateTime()),
        sa.column("last_active_at", sa.DateTime()),
    )
    op.execute(
        sessions.update()
        .where(sessions.c.revoked_at.is_not(None))
        .values(status="revoked")
    )
    op.execute(
        sessions.update().values(
            last_active_at=sa.func.coalesce(
                sessions.c.last_seen_at,
                sessions.c.issued_at,
            )
        )
    )

    with op.batch_alter_table("admin_sessions") as batch:
        batch.alter_column(
            "last_active_at",
            existing_type=sa.DateTime(),
            nullable=False,
        )

    op.create_index(
        "ix_admin_sessions_refresh_token_hash",
        "admin_sessions",
        ["refresh_token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_admin_sessions_account_status_expires",
        "admin_sessions",
        ["account_id", "status", "expires_at"],
    )
    op.create_index(
        "ix_admin_sessions_account_issued_at",
        "admin_sessions",
        ["account_id", "issued_at"],
    )
    _install_postgresql_audit_triggers()


def _downgrade_would_discard_evidence(bind: sa.engine.Connection) -> bool:
    metadata = sa.MetaData()
    accounts = sa.Table("admin_accounts", metadata, autoload_with=bind)
    sessions = sa.Table("admin_sessions", metadata, autoload_with=bind)

    changed_accounts = int(
        bind.execute(
            sa.select(sa.func.count())
            .select_from(accounts)
            .where(accounts.c.auth_version != 1)
        ).scalar_one()
    )
    if changed_accounts:
        return True

    expected_last_active = sa.func.coalesce(
        sessions.c.last_seen_at,
        sessions.c.issued_at,
    )
    changed_sessions = int(
        bind.execute(
            sa.select(sa.func.count())
            .select_from(sessions)
            .where(
                sa.or_(
                    sessions.c.version != 1,
                    sessions.c.account_auth_version != 1,
                    sessions.c.refresh_token_hash.is_not(None),
                    sessions.c.previous_refresh_token_hash.is_not(None),
                    sessions.c.previous_refresh_valid_until.is_not(None),
                    sessions.c.last_rotated_at.is_not(None),
                    sessions.c.ip_address.is_not(None),
                    sessions.c.user_agent.is_not(None),
                    sessions.c.last_active_at != expected_last_active,
                    sa.and_(
                        sessions.c.revoked_at.is_(None),
                        sessions.c.status != "active",
                    ),
                    sa.and_(
                        sessions.c.revoked_at.is_not(None),
                        sessions.c.status != "revoked",
                    ),
                )
            )
        ).scalar_one()
    )
    return changed_sessions > 0


def downgrade() -> None:
    bind = op.get_bind()
    if _downgrade_would_discard_evidence(bind):
        raise RuntimeError(
            "refusing to discard persistent administrator session evidence"
        )

    op.drop_index(
        "ix_admin_sessions_account_issued_at",
        table_name="admin_sessions",
    )
    op.drop_index(
        "ix_admin_sessions_account_status_expires",
        table_name="admin_sessions",
    )
    op.drop_index(
        "ix_admin_sessions_refresh_token_hash",
        table_name="admin_sessions",
    )
    with op.batch_alter_table("admin_sessions") as batch:
        batch.drop_constraint("ck_admin_sessions_status", type_="check")
        batch.drop_constraint(
            "ck_admin_sessions_account_auth_version_positive",
            type_="check",
        )
        batch.drop_constraint("ck_admin_sessions_version_positive", type_="check")
        batch.drop_column("user_agent")
        batch.drop_column("ip_address")
        batch.drop_column("last_rotated_at")
        batch.drop_column("last_active_at")
        batch.drop_column("previous_refresh_valid_until")
        batch.drop_column("previous_refresh_token_hash")
        batch.drop_column("refresh_token_hash")
        batch.drop_column("status")
        batch.drop_column("account_auth_version")
        batch.drop_column("version")
    with op.batch_alter_table("admin_accounts") as batch:
        batch.drop_constraint(
            "ck_admin_accounts_auth_version_positive",
            type_="check",
        )
        batch.drop_column("auth_version")
    _install_postgresql_audit_triggers()
