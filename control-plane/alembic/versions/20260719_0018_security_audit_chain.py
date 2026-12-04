"""Add append-only security audit chain and delivery outbox.

Revision ID: 20260719_0018
Revises: 20260719_0017
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0018"
down_revision: str | None = "20260719_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_audit_chain_heads",
        sa.Column("chain_id", sa.String(length=64), nullable=False),
        sa.Column("last_sequence", sa.BigInteger(), nullable=False),
        sa.Column("last_entry_hash", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("chain_id"),
    )
    op.create_table(
        "security_audit_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("audit_id", sa.String(length=64), nullable=False),
        sa.Column("chain_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("phase", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("principal_id", sa.String(length=192), nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=True),
        sa.Column("auth_method", sa.String(length=32), nullable=False),
        sa.Column("roles_json", sa.Text(), nullable=False),
        sa.Column("http_method", sa.String(length=8), nullable=True),
        sa.Column("http_path", sa.String(length=512), nullable=True),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("result", sa.String(length=32), nullable=False),
        sa.Column("resource_type", sa.String(length=96), nullable=False),
        sa.Column("resource_id", sa.String(length=192), nullable=True),
        sa.Column("resource_revision", sa.String(length=128), nullable=True),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("after_json", sa.Text(), nullable=False),
        sa.Column("before_hash", sa.String(length=64), nullable=False),
        sa.Column("after_hash", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entry_hash"),
        sa.UniqueConstraint(
            "chain_id",
            "sequence",
            name="uq_security_audit_chain_sequence",
        ),
    )
    op.create_index(
        "ix_security_audit_entries_audit_id",
        "security_audit_entries",
        ["audit_id"],
        unique=True,
    )
    op.create_index(
        "ix_security_audit_request",
        "security_audit_entries",
        ["request_id", "sequence"],
    )
    op.create_index(
        "ix_security_audit_actor",
        "security_audit_entries",
        ["principal_id", "sequence"],
    )
    op.create_index(
        "ix_security_audit_resource",
        "security_audit_entries",
        ["resource_type", "resource_id", "sequence"],
    )
    op.create_index(
        "ix_security_audit_occurred",
        "security_audit_entries",
        ["occurred_at"],
    )
    op.create_table(
        "security_audit_deliveries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("delivery_id", sa.String(length=64), nullable=False),
        sa.Column("audit_id", sa.String(length=64), nullable=False),
        sa.Column("destination", sa.String(length=128), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("receipt", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["audit_id"],
            ["security_audit_entries.audit_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "audit_id",
            "destination",
            name="uq_security_audit_delivery_target",
        ),
    )
    op.create_index(
        "ix_security_audit_deliveries_delivery_id",
        "security_audit_deliveries",
        ["delivery_id"],
        unique=True,
    )
    op.create_index(
        "ix_security_audit_deliveries_audit_id",
        "security_audit_deliveries",
        ["audit_id"],
    )
    op.create_index(
        "ix_security_audit_delivery_ready",
        "security_audit_deliveries",
        ["state", "next_attempt_at"],
    )

    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            """
            CREATE FUNCTION reject_security_audit_entry_mutation()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'security_audit_entries is append-only';
            END;
            $$
            """
        )
        op.execute(
            """
            CREATE TRIGGER security_audit_entries_no_update
            BEFORE UPDATE ON security_audit_entries
            FOR EACH ROW EXECUTE FUNCTION reject_security_audit_entry_mutation()
            """
        )
        op.execute(
            """
            CREATE TRIGGER security_audit_entries_no_delete
            BEFORE DELETE ON security_audit_entries
            FOR EACH ROW EXECUTE FUNCTION reject_security_audit_entry_mutation()
            """
        )
    elif dialect == "sqlite":
        op.execute(
            """
            CREATE TRIGGER security_audit_entries_no_update
            BEFORE UPDATE ON security_audit_entries
            BEGIN
                SELECT RAISE(ABORT, 'security_audit_entries is append-only');
            END
            """
        )
        op.execute(
            """
            CREATE TRIGGER security_audit_entries_no_delete
            BEFORE DELETE ON security_audit_entries
            BEGIN
                SELECT RAISE(ABORT, 'security_audit_entries is append-only');
            END
            """
        )


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS security_audit_entries_no_delete "
            "ON security_audit_entries"
        )
        op.execute(
            "DROP TRIGGER IF EXISTS security_audit_entries_no_update "
            "ON security_audit_entries"
        )
        op.execute("DROP FUNCTION IF EXISTS reject_security_audit_entry_mutation()")
    elif dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS security_audit_entries_no_delete")
        op.execute("DROP TRIGGER IF EXISTS security_audit_entries_no_update")
    op.drop_table("security_audit_deliveries")
    op.drop_table("security_audit_entries")
    op.drop_table("security_audit_chain_heads")
