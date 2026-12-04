"""Add encrypted, write-only DNS provider credentials.

Revision ID: 20260719_0029
Revises: 20260719_0028
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0029"
down_revision: str | None = "20260719_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("network_domain_configs") as batch:
        batch.add_column(sa.Column("dns_credential_ciphertext", sa.Text(), nullable=True))
        batch.add_column(sa.Column("dns_credential_digest", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("dns_credential_hint", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("dns_credential_zone", sa.String(length=253), nullable=True))
        batch.add_column(sa.Column("credential_saved_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("credential_saved_by", sa.String(length=128), nullable=True))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    count = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM network_domain_configs "
                "WHERE dns_credential_ciphertext IS NOT NULL"
            )
        ).scalar()
        or 0
    )
    if count:
        raise RuntimeError("refusing to discard encrypted DNS credentials")
    with op.batch_alter_table("network_domain_configs") as batch:
        batch.drop_column("credential_saved_by")
        batch.drop_column("credential_saved_at")
        batch.drop_column("dns_credential_zone")
        batch.drop_column("dns_credential_hint")
        batch.drop_column("dns_credential_digest")
        batch.drop_column("dns_credential_ciphertext")
