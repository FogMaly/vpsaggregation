"""Add durable, checkpointed network-domain activation intents.

Revision ID: 20260722_0042
Revises: 20260722_0041
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0042"
down_revision: str | None = "20260722_0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_domain_activations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("activation_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("target_ip", sa.String(length=15), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "config_revision > 0",
            name="ck_network_domain_activation_revision_positive",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'running', 'reconciliation_required', 'completed')",
            name="ck_network_domain_activation_state",
        ),
        sa.CheckConstraint(
            "stage IN ('pending', 'dns_verified', 'tls_verified', "
            "'headscale_verified', 'completed')",
            name="ck_network_domain_activation_stage",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "activation_id",
            name="uq_network_domain_activation_id",
        ),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_network_domain_activation_idempotency",
        ),
    )
    op.create_index(
        "ix_network_domain_activations_activation_id",
        "network_domain_activations",
        ["activation_id"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    count = int(
        bind.execute(
            sa.text("SELECT count(*) FROM network_domain_activations")
        ).scalar()
        or 0
    )
    if count:
        raise RuntimeError("refusing to discard network-domain activation history")
    op.drop_index(
        "ix_network_domain_activations_activation_id",
        table_name="network_domain_activations",
    )
    op.drop_table("network_domain_activations")
