"""Add normalized resource pools and node capabilities.

Revision ID: 20260714_0003
Revises: 20260714_0002
Create Date: 2026-07-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260714_0003"
down_revision: Union[str, Sequence[str], None] = "20260714_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "resource_pools",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("pool_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("pool_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("scheduling_weight", sa.Integer(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "pool_type IN ('compute', 'storage', 'egress', 'relay', 'custom')",
            name="ck_resource_pools_pool_type",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_resource_pools_enabled", "resource_pools", ["enabled"], unique=False)
    op.create_index("ix_resource_pools_name", "resource_pools", ["name"], unique=True)
    op.create_index("ix_resource_pools_pool_id", "resource_pools", ["pool_id"], unique=True)
    op.create_index("ix_resource_pools_pool_type", "resource_pools", ["pool_type"], unique=False)

    op.create_table(
        "resource_pool_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("pool_id", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("allocation_ratio", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pool_id"], ["resource_pools.pool_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pool_id", "node_id", name="uq_resource_pool_members_pool_node"),
    )
    op.create_index(
        "ix_resource_pool_members_enabled",
        "resource_pool_members",
        ["enabled"],
        unique=False,
    )
    op.create_index(
        "ix_resource_pool_members_node_id",
        "resource_pool_members",
        ["node_id"],
        unique=False,
    )
    op.create_index(
        "ix_resource_pool_members_pool_id",
        "resource_pool_members",
        ["pool_id"],
        unique=False,
    )

    op.create_table(
        "node_capabilities",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("capability_type", sa.String(length=32), nullable=False),
        sa.Column("capability_key", sa.String(length=64), nullable=False),
        sa.Column("capacity_value", sa.Float(), nullable=True),
        sa.Column("available_value", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("attributes_json", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "capability_type IN ('compute', 'storage', 'egress', 'relay', 'custom')",
            name="ck_node_capabilities_type",
        ),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "node_id",
            "capability_type",
            "capability_key",
            name="uq_node_capabilities_node_type_key",
        ),
    )
    op.create_index(
        "ix_node_capabilities_capability_type",
        "node_capabilities",
        ["capability_type"],
        unique=False,
    )
    op.create_index(
        "ix_node_capabilities_enabled",
        "node_capabilities",
        ["enabled"],
        unique=False,
    )
    op.create_index(
        "ix_node_capabilities_node_id",
        "node_capabilities",
        ["node_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_node_capabilities_node_id", table_name="node_capabilities")
    op.drop_index("ix_node_capabilities_enabled", table_name="node_capabilities")
    op.drop_index("ix_node_capabilities_capability_type", table_name="node_capabilities")
    op.drop_table("node_capabilities")

    op.drop_index("ix_resource_pool_members_pool_id", table_name="resource_pool_members")
    op.drop_index("ix_resource_pool_members_node_id", table_name="resource_pool_members")
    op.drop_index("ix_resource_pool_members_enabled", table_name="resource_pool_members")
    op.drop_table("resource_pool_members")

    op.drop_index("ix_resource_pools_pool_type", table_name="resource_pools")
    op.drop_index("ix_resource_pools_pool_id", table_name="resource_pools")
    op.drop_index("ix_resource_pools_name", table_name="resource_pools")
    op.drop_index("ix_resource_pools_enabled", table_name="resource_pools")
    op.drop_table("resource_pools")
