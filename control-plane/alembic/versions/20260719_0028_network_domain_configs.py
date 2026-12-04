"""Add persisted desired state for the network-domain website wizard.

Revision ID: 20260719_0028
Revises: 20260719_0027
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0028"
down_revision: str | None = "20260719_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_domain_configs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("desired_domain", sa.String(length=253), nullable=False),
        sa.Column("dns_provider", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("last_preflight_json", sa.Text(), nullable=False),
        sa.Column("last_preflight_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("updated_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_network_domain_configs_singleton"),
        sa.CheckConstraint("revision > 0", name="ck_network_domain_configs_revision_positive"),
        sa.PrimaryKeyConstraint("id"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    if int(bind.execute(sa.text("SELECT count(*) FROM network_domain_configs")).scalar() or 0):
        raise RuntimeError("refusing to discard network domain configuration")
    op.drop_table("network_domain_configs")
