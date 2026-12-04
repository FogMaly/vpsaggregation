"""replace plaintext node tokens with keyed hashes and protected legacy recovery

Revision ID: 20260719_0013
Revises: 20260719_0012
Create Date: 2026-07-19
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import context, op



revision: str = "20260719_0013"
down_revision: str | None = "20260719_0012"
branch_labels = None
depends_on = None


def _require_online() -> sa.Connection:
    if context.is_offline_mode():
        raise RuntimeError(
            "20260719_0013 is a credential data migration and must run in online mode"
        )
    return op.get_bind()


def upgrade() -> None:
    bind = _require_online()

    op.add_column("nodes", sa.Column("access_token_hash", sa.String(64), nullable=True))
    op.add_column("nodes", sa.Column("access_token_prefix", sa.String(16), nullable=True))
    op.add_column(
        "nodes",
        sa.Column("access_token_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("nodes", sa.Column("access_token_revoked_at", sa.DateTime(), nullable=True))
    op.add_column(
        "nodes",
        sa.Column("access_token_legacy_ciphertext", sa.Text(), nullable=True),
    )

    rows = bind.execute(sa.text("SELECT id, access_token FROM nodes")).fetchall()
    manager = None
    if any(str(row[1] or "") for row in rows):
        from app.core.node_credentials import NodeCredentialManager

        manager = NodeCredentialManager()
    revoked_at = datetime.utcnow()
    for row in rows:
        token = str(row[1] or "")
        if token:
            assert manager is not None
            protected = manager.protect_legacy(token)
            values = {
                "token_hash": protected.token_hash,
                "token_prefix": protected.token_prefix,
                "ciphertext": protected.legacy_ciphertext,
                "revoked_at": None,
                "id": row[0],
            }
        else:
            values = {
                "token_hash": None,
                "token_prefix": None,
                "ciphertext": None,
                "revoked_at": revoked_at,
                "id": row[0],
            }
        bind.execute(
            sa.text(
                "UPDATE nodes SET access_token_hash=:token_hash, "
                "access_token_prefix=:token_prefix, access_token_version=0, "
                "access_token_revoked_at=:revoked_at, "
                "access_token_legacy_ciphertext=:ciphertext WHERE id=:id"
            ),
            values,
        )

    op.create_index(
        "ix_nodes_access_token_hash",
        "nodes",
        ["access_token_hash"],
        unique=True,
    )
    with op.batch_alter_table("nodes") as batch:
        batch.drop_column("access_token")


def downgrade() -> None:
    bind = _require_online()

    with op.batch_alter_table("nodes") as batch:
        batch.add_column(
            sa.Column("access_token", sa.String(128), nullable=False, server_default="")
        )

    # Never restore a bearer secret into a downgrade schema. Operators must
    # explicitly reset every node token after rolling back the application.
    bind.execute(sa.text("UPDATE nodes SET access_token=''"))

    op.drop_index("ix_nodes_access_token_hash", table_name="nodes")
    with op.batch_alter_table("nodes") as batch:
        batch.drop_column("access_token_legacy_ciphertext")
        batch.drop_column("access_token_revoked_at")
        batch.drop_column("access_token_version")
        batch.drop_column("access_token_prefix")
        batch.drop_column("access_token_hash")
