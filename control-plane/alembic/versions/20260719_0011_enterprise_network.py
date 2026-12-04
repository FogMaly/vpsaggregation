"""Add enterprise network identities, topology, services, and policies.

Revision ID: 20260719_0011
Revises: 20260719_0010
Create Date: 2026-07-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260719_0011"
down_revision: Union[str, Sequence[str], None] = "20260719_0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "network_identities",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_node_id", sa.String(length=128), nullable=False),
        sa.Column("dns_name", sa.String(length=255), nullable=True),
        sa.Column("addresses_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("state", sa.String(length=24), nullable=False, server_default="bound"),
        sa.Column("bound_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_node_id", name="uq_network_identity_provider_node"),
    )
    op.create_index("ix_network_identities_identity_id", "network_identities", ["identity_id"], unique=True)
    op.create_index("ix_network_identities_node_id", "network_identities", ["node_id"])
    op.create_index("ix_network_identities_node_provider", "network_identities", ["node_id", "provider"])

    op.create_table(
        "network_enrollments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("enrollment_id", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_key_id", sa.String(length=128), nullable=False),
        sa.Column("binding_token_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("identity_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider",
            "provider_key_id",
            name="uq_network_enrollment_provider_key",
        ),
    )
    op.create_index("ix_network_enrollments_enrollment_id", "network_enrollments", ["enrollment_id"], unique=True)
    op.create_index("ix_network_enrollments_node_id", "network_enrollments", ["node_id"])
    op.create_index("ix_network_enrollments_provider_key_id", "network_enrollments", ["provider_key_id"])
    op.create_index("ix_network_enrollments_node_state", "network_enrollments", ["node_id", "state"])

    op.create_table(
        "network_links",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("link_id", sa.String(length=64), nullable=False),
        sa.Column("source_node_id", sa.String(length=64), nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=False),
        sa.Column("path_type", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("relay_region", sa.String(length=32), nullable=True),
        sa.Column("endpoint", sa.String(length=255), nullable=True),
        sa.Column("rtt_ms", sa.Float(), nullable=True),
        sa.Column("jitter_ms", sa.Float(), nullable=True),
        sa.Column("packet_loss_pct", sa.Float(), nullable=True),
        sa.Column("mtu", sa.Integer(), nullable=True),
        sa.Column("throughput_mbps", sa.Float(), nullable=True),
        sa.Column("successful", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["source_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_node_id", "target_node_id", name="uq_network_link_pair"),
    )
    op.create_index("ix_network_links_link_id", "network_links", ["link_id"], unique=True)
    op.create_index("ix_network_links_source_node_id", "network_links", ["source_node_id"])
    op.create_index("ix_network_links_target_node_id", "network_links", ["target_node_id"])
    op.create_index("ix_network_links_path_observed", "network_links", ["path_type", "observed_at"])

    op.create_table(
        "network_routes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("route_id", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("advertiser_node_id", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("is_exit_route", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["advertiser_node_id"], ["nodes.node_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_network_routes_route_id", "network_routes", ["route_id"], unique=True)
    op.create_index("ix_network_routes_advertiser_node_id", "network_routes", ["advertiser_node_id"])
    op.create_index("ix_network_routes_site_id", "network_routes", ["site_id"])
    op.create_index("ix_network_routes_prefix_state", "network_routes", ["prefix", "state"])
    op.create_index("ix_network_routes_site_state", "network_routes", ["site_id", "state"])

    op.create_table(
        "relay_regions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("relay_id", sa.String(length=64), nullable=False),
        sa.Column("region_code", sa.String(length=32), nullable=False),
        sa.Column("node_id", sa.String(length=64), nullable=True),
        sa.Column("endpoint", sa.String(length=255), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="healthy"),
        sa.Column("capacity_mbps", sa.Float(), nullable=False, server_default="0"),
        sa.Column("active_sessions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_throughput_mbps", sa.Float(), nullable=False, server_default="0"),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.node_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_relay_regions_relay_id", "relay_regions", ["relay_id"], unique=True)
    op.create_index("ix_relay_regions_node_id", "relay_regions", ["node_id"])
    op.create_index("ix_relay_regions_region_code", "relay_regions", ["region_code"])
    op.create_index("ix_relay_regions_region_state", "relay_regions", ["region_code", "state"])

    op.create_table(
        "network_services",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("service_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("trust_domain", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("protocol", sa.String(length=16), nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=True),
        sa.Column("target_host", sa.String(length=255), nullable=True),
        sa.Column("port_start", sa.Integer(), nullable=False),
        sa.Column("port_end", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("allowed_principals_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("required_posture_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("connector_group", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["target_node_id"], ["nodes.node_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trust_domain", "name", name="uq_network_service_domain_name"),
    )
    op.create_index("ix_network_services_service_id", "network_services", ["service_id"], unique=True)
    op.create_index("ix_network_services_target_node_id", "network_services", ["target_node_id"])
    op.create_index("ix_network_services_domain_state", "network_services", ["trust_domain", "state"])

    op.create_table(
        "network_policies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="candidate"),
        sa.Column("revision", sa.String(length=64), nullable=False),
        sa.Column("source_json", sa.Text(), nullable=False),
        sa.Column("compiled_json", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", "version", name="uq_network_policy_name_version"),
    )
    op.create_index("ix_network_policies_policy_id", "network_policies", ["policy_id"], unique=True)
    op.create_index("ix_network_policies_revision", "network_policies", ["revision"])
    op.create_index("ix_network_policies_state_created", "network_policies", ["state", "created_at"])
    op.create_index(
        "uq_network_policies_single_active",
        "network_policies",
        ["state"],
        unique=True,
        sqlite_where=sa.text("state = 'active'"),
        postgresql_where=sa.text("state = 'active'"),
    )

    op.create_table(
        "network_policy_audit",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("audit_id", sa.String(length=64), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("detail_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_network_policy_audit_audit_id", "network_policy_audit", ["audit_id"], unique=True)
    op.create_index("ix_network_policy_audit_policy_id", "network_policy_audit", ["policy_id"])
    op.create_index("ix_network_policy_audit_action", "network_policy_audit", ["action"])

    op.create_table(
        "agent_operations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("operation_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("risk", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=True),
        sa.Column("parameters_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", "idempotency_key", name="uq_agent_operation_idempotency"),
    )
    op.create_index("ix_agent_operations_operation_id", "agent_operations", ["operation_id"], unique=True)
    op.create_index("ix_agent_operations_agent_id", "agent_operations", ["agent_id"])
    op.create_index("ix_agent_operations_kind", "agent_operations", ["kind"])
    op.create_index("ix_agent_operations_state_requested", "agent_operations", ["state", "requested_at"])


def downgrade() -> None:
    op.drop_table("agent_operations")
    op.drop_table("network_policy_audit")
    op.drop_table("network_policies")
    op.drop_table("network_services")
    op.drop_table("relay_regions")
    op.drop_table("network_routes")
    op.drop_table("network_links")
    op.drop_table("network_enrollments")
    op.drop_table("network_identities")
