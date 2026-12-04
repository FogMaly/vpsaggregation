"""Add owner, trust-domain, principal, and posture policy to file manifests.

Revision ID: 20260722_0038
Revises: 20260722_0037
Create Date: 2026-07-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260722_0038"
down_revision: str | None = "20260722_0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("file_manifests") as batch:
        batch.add_column(
            sa.Column(
                "owner_principal",
                sa.String(length=320),
                nullable=False,
                server_default="node:system",
            )
        )
        batch.add_column(
            sa.Column(
                "trust_domain",
                sa.String(length=253),
                nullable=False,
                server_default="default",
            )
        )
        batch.add_column(
            sa.Column(
                "allowed_principals_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )
        batch.add_column(
            sa.Column(
                "required_posture_json",
                sa.Text(),
                nullable=False,
                server_default="{}",
            )
        )

    # Historical rows become owner-only. A legacy creator that no longer maps
    # to a node remains inaccessible until an administrator explicitly re-owns
    # the manifest; migration never broadens access to preserve compatibility.
    op.execute(
        sa.text(
            "UPDATE file_manifests "
            "SET owner_principal = 'node:' || "
            "COALESCE(NULLIF(trim(created_by), ''), 'system'), "
            "trust_domain = 'default', "
            "allowed_principals_json = '[]', "
            "required_posture_json = '{}'"
        )
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")


def downgrade() -> None:
    bind = op.get_bind()
    manifest_rows = int(
        bind.execute(
            sa.text("SELECT count(*) FROM file_manifests")
        ).scalar()
        or 0
    )
    if manifest_rows:
        raise RuntimeError("refusing to discard file-manifest access policy")
    with op.batch_alter_table("file_manifests") as batch:
        batch.drop_column("required_posture_json")
        batch.drop_column("allowed_principals_json")
        batch.drop_column("trust_domain")
        batch.drop_column("owner_principal")
    if bind.dialect.name == "postgresql":
        op.execute("SELECT public.security_audit_install_triggers()")
