"""Add durable Cloudflare DNS mutation outbox.

Revision ID: 20260719_0030
Revises: 20260719_0029
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "20260719_0030"
down_revision: str | None = "20260719_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_domain_dns_mutations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("mutation_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("zone", sa.String(length=253), nullable=False),
        sa.Column("record_type", sa.String(length=8), nullable=False),
        sa.Column("desired_content", sa.String(length=64), nullable=False),
        sa.Column("desired_proxied", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("after_json", sa.Text(), nullable=False),
        sa.Column("provider_record_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_network_domain_dns_mutation_idempotency"),
        sa.UniqueConstraint("mutation_id", name="uq_network_domain_dns_mutation_id"),
    )
    op.create_index(
        "ix_network_domain_dns_mutations_mutation_id",
        "network_domain_dns_mutations",
        ["mutation_id"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    if int(bind.execute(sa.text("SELECT count(*) FROM network_domain_dns_mutations")).scalar() or 0):
        raise RuntimeError("refusing to discard DNS mutation history")
    op.drop_index("ix_network_domain_dns_mutations_mutation_id", table_name="network_domain_dns_mutations")
    op.drop_table("network_domain_dns_mutations")
