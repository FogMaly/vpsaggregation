"""Add authoritative SCIM, posture, and Connector grants.

Revision ID: 20260719_0022
Revises: 20260719_0021
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0022"
down_revision: str | None = "20260719_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scim_users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scim_id", sa.String(128), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("user_name", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_scim_users_scim_id", "scim_users", ["scim_id"], unique=True)
    op.create_index("ix_scim_users_external_id", "scim_users", ["external_id"], unique=True)
    op.create_index("ix_scim_users_user_name", "scim_users", ["user_name"], unique=True)
    op.create_index("ix_scim_users_external_active", "scim_users", ["external_id", "active"])

    op.create_table(
        "scim_groups",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scim_id", sa.String(128), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_scim_groups_scim_id", "scim_groups", ["scim_id"], unique=True)
    op.create_index("ix_scim_groups_external_id", "scim_groups", ["external_id"], unique=True)
    op.create_index("ix_scim_groups_display_name", "scim_groups", ["display_name"], unique=True)
    op.create_index("ix_scim_groups_external_active", "scim_groups", ["external_id", "active"])

    op.create_table(
        "scim_group_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("group_scim_id", sa.String(128), nullable=False),
        sa.Column("user_scim_id", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["group_scim_id"], ["scim_groups.scim_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_scim_id"], ["scim_users.scim_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_scim_id", "user_scim_id", name="uq_scim_group_member"),
    )
    op.create_index("ix_scim_group_members_group_scim_id", "scim_group_members", ["group_scim_id"])
    op.create_index("ix_scim_group_members_user_scim_id", "scim_group_members", ["user_scim_id"])
    op.create_index("ix_scim_group_members_user", "scim_group_members", ["user_scim_id"])

    op.create_table(
        "scim_node_subjects",
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("user_scim_id", sa.String(128), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_scim_id"], ["scim_users.scim_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("node_id"),
    )
    op.create_index("ix_scim_node_subjects_user_scim_id", "scim_node_subjects", ["user_scim_id"])

    op.create_table(
        "device_posture_attestations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("attestation_id", sa.String(128), nullable=False),
        sa.Column("issuer", sa.String(128), nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("identity_id", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("claims_json", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("issuer", "attestation_id", name="uq_device_posture_issuer_attestation"),
        sa.UniqueConstraint("node_id", "identity_id", "sequence", name="uq_device_posture_identity_sequence"),
    )
    op.create_index("ix_device_posture_attestations_attestation_id", "device_posture_attestations", ["attestation_id"])
    op.create_index("ix_device_posture_attestations_issuer", "device_posture_attestations", ["issuer"])
    op.create_index("ix_device_posture_attestations_node_id", "device_posture_attestations", ["node_id"])
    op.create_index("ix_device_posture_attestations_identity_id", "device_posture_attestations", ["identity_id"])
    op.create_index("ix_device_posture_node_expiry", "device_posture_attestations", ["node_id", "expires_at"])
    op.create_index("ix_device_posture_identity_expiry", "device_posture_attestations", ["identity_id", "expires_at"])

    op.create_table(
        "connector_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("jti", sa.String(64), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("service_id", sa.String(64), nullable=False),
        sa.Column("trust_domain", sa.String(64), nullable=False),
        sa.Column("connector_group", sa.String(64), nullable=False),
        sa.Column("issued_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by", sa.String(128), nullable=True),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["service_id"], ["network_services.service_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_connector_grants_jti", "connector_grants", ["jti"], unique=True)
    op.create_index("ix_connector_grants_node_id", "connector_grants", ["node_id"])
    op.create_index("ix_connector_grants_service_id", "connector_grants", ["service_id"])
    op.create_index("ix_connector_grants_node_service", "connector_grants", ["node_id", "service_id", "expires_at"])
    op.create_index("ix_connector_grants_group_expiry", "connector_grants", ["connector_group", "expires_at"])


def downgrade() -> None:
    op.drop_table("connector_grants")
    op.drop_table("device_posture_attestations")
    op.drop_table("scim_node_subjects")
    op.drop_table("scim_group_members")
    op.drop_table("scim_groups")
    op.drop_table("scim_users")
