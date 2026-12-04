"""Add multi-administrator IAM, persistent sessions, and four-eyes approvals.

Revision ID: 20260719_0016
Revises: 20260719_0015
Create Date: 2026-07-19
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0016"
down_revision: str | None = "20260719_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("admin_accounts") as batch:
        batch.drop_constraint("ck_admin_accounts_singleton", type_="check")
        batch.add_column(
            sa.Column("role", sa.String(length=32), nullable=False, server_default="platform_admin")
        )
        batch.add_column(
            sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(sa.Column("external_subject", sa.String(length=255), nullable=True))

    op.create_index(
        "ix_admin_accounts_external_subject",
        "admin_accounts",
        ["external_subject"],
        unique=True,
    )

    op.create_table(
        "iam_bootstrap_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("initial_account_id", sa.Integer(), nullable=True),
        sa.Column("initialized_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_iam_bootstrap_state_singleton"),
        sa.ForeignKeyConstraint(
            ["initial_account_id"], ["admin_accounts.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("initial_account_id"),
    )
    bind = op.get_bind()
    admin_accounts = sa.table("admin_accounts", sa.column("id", sa.Integer()))
    initial_account_id = bind.execute(
        sa.select(sa.func.min(admin_accounts.c.id))
    ).scalar_one_or_none()
    if initial_account_id is not None:
        bootstrap_state = sa.table(
            "iam_bootstrap_state",
            sa.column("id", sa.Integer()),
            sa.column("initial_account_id", sa.Integer()),
            sa.column("initialized_at", sa.DateTime()),
        )
        op.bulk_insert(
            bootstrap_state,
            [
                {
                    "id": 1,
                    "initial_account_id": initial_account_id,
                    "initialized_at": datetime.utcnow(),
                }
            ],
        )

    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("jti_hash", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("auth_method", sa.String(length=32), nullable=False),
        sa.Column("mfa_verified_at", sa.DateTime(), nullable=True),
        sa.Column("step_up_verified_at", sa.DateTime(), nullable=True),
        sa.Column("issued_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by", sa.String(length=128), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["admin_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jti_hash", name="uq_admin_sessions_jti_hash"),
    )
    op.create_index("ix_admin_sessions_account_id", "admin_sessions", ["account_id"])
    op.create_index("ix_admin_sessions_expires_at", "admin_sessions", ["expires_at"])
    op.create_index(
        "ix_admin_sessions_account_active",
        "admin_sessions",
        ["account_id", "revoked_at", "expires_at"],
    )

    op.create_table(
        "oidc_login_transactions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("nonce_hash", sa.String(length=64), nullable=False),
        sa.Column("pkce_verifier_ciphertext", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.String(length=2048), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash", name="uq_oidc_login_transactions_state_hash"),
    )
    op.create_index(
        "ix_oidc_login_transactions_expires_at",
        "oidc_login_transactions",
        ["expires_at"],
    )

    op.create_table(
        "privileged_approval_requests",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("approval_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requester_id", sa.Integer(), nullable=False),
        sa.Column("requester_actor", sa.String(length=128), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("required_approvals", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("executed_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.ForeignKeyConstraint(["requester_id"], ["admin_accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "requester_id",
            "idempotency_key",
            name="uq_privileged_approval_request_idempotency",
        ),
    )
    op.create_index(
        "ix_privileged_approval_requests_approval_id",
        "privileged_approval_requests",
        ["approval_id"],
        unique=True,
    )
    op.create_index(
        "ix_privileged_approval_requests_state_expires",
        "privileged_approval_requests",
        ["state", "expires_at"],
    )
    op.create_index(
        "ix_privileged_approval_requests_resource",
        "privileged_approval_requests",
        ["resource_type", "resource_id"],
    )

    op.create_table(
        "privileged_approval_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("approval_id", sa.String(length=64), nullable=False),
        sa.Column("approver_id", sa.Integer(), nullable=False),
        sa.Column("approver_actor", sa.String(length=128), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("comment", sa.String(length=1000), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["privileged_approval_requests.approval_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["approver_id"], ["admin_accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "approval_id",
            "approver_id",
            name="uq_privileged_approval_decision_actor",
        ),
    )
    op.create_index(
        "ix_privileged_approval_decisions_approval_id",
        "privileged_approval_decisions",
        ["approval_id"],
    )


def downgrade() -> None:
    op.drop_table("privileged_approval_decisions")
    op.drop_table("privileged_approval_requests")
    op.drop_table("oidc_login_transactions")
    op.drop_table("admin_sessions")
    op.drop_table("iam_bootstrap_state")
    op.drop_index("ix_admin_accounts_external_subject", table_name="admin_accounts")
    with op.batch_alter_table("admin_accounts") as batch:
        batch.drop_column("external_subject")
        batch.drop_column("mfa_enabled")
        batch.drop_column("role")
        batch.create_check_constraint("ck_admin_accounts_singleton", "id = 1")
