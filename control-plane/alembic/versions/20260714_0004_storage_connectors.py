"""Add encrypted storage connector registry.

Revision ID: 20260714_0004
Revises: 20260714_0003
Create Date: 2026-07-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260714_0004"
down_revision: Union[str, Sequence[str], None] = "20260714_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "storage_connectors",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("connector_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("endpoint_url", sa.String(length=2048), nullable=False),
        sa.Column("bucket", sa.String(length=255), nullable=True),
        sa.Column("base_path", sa.String(length=1024), nullable=True),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("node_id", sa.String(length=64), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("verify_tls", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_latency_ms", sa.Float(), nullable=True),
        sa.Column("capacity_total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("capacity_available_bytes", sa.BigInteger(), nullable=True),
        sa.Column("credentials_encrypted", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('webdav', 's3', 'http')",
            name="ck_storage_connectors_kind",
        ),
        sa.CheckConstraint(
            "status IN ('unknown', 'healthy', 'unhealthy', 'disabled')",
            name="ck_storage_connectors_status",
        ),
        sa.CheckConstraint(
            "capacity_total_bytes IS NULL OR capacity_total_bytes >= 0",
            name="ck_storage_connectors_capacity_total",
        ),
        sa.CheckConstraint(
            "capacity_available_bytes IS NULL OR capacity_available_bytes >= 0",
            name="ck_storage_connectors_capacity_available",
        ),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_storage_connectors_connector_id",
        "storage_connectors",
        ["connector_id"],
        unique=True,
    )
    op.create_index(
        "ix_storage_connectors_enabled",
        "storage_connectors",
        ["enabled"],
        unique=False,
    )
    op.create_index(
        "ix_storage_connectors_kind",
        "storage_connectors",
        ["kind"],
        unique=False,
    )
    op.create_index(
        "ix_storage_connectors_name",
        "storage_connectors",
        ["name"],
        unique=True,
    )
    op.create_index(
        "ix_storage_connectors_node_id",
        "storage_connectors",
        ["node_id"],
        unique=False,
    )
    op.create_index(
        "ix_storage_connectors_status",
        "storage_connectors",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_storage_connectors_status", table_name="storage_connectors")
    op.drop_index("ix_storage_connectors_node_id", table_name="storage_connectors")
    op.drop_index("ix_storage_connectors_name", table_name="storage_connectors")
    op.drop_index("ix_storage_connectors_kind", table_name="storage_connectors")
    op.drop_index("ix_storage_connectors_enabled", table_name="storage_connectors")
    op.drop_index("ix_storage_connectors_connector_id", table_name="storage_connectors")
    op.drop_table("storage_connectors")
