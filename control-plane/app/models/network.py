"""Normalized enterprise network-control models and API schemas."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column
from typing_extensions import Annotated

from app.core.db import Base


Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]*$",
    ),
]


class IdentityState(str, Enum):
    BOUND = "bound"
    REVOCATION_PENDING = "revocation_pending"
    REVOKED = "revoked"
    EXPIRED = "expired"


class LinkPathType(str, Enum):
    DIRECT = "direct"
    LAN = "lan"
    RELAY = "relay"
    SUBNET = "subnet"
    UNKNOWN = "unknown"


class RouteState(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class RouteMutationState(str, Enum):
    """Durable state of a provider-backed route mutation."""

    PENDING = "pending"
    PROVIDER_APPLIED = "provider_applied"
    COMPLETED = "completed"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    SUPERSEDED = "superseded"


class RelayState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"
    DISABLED = "disabled"


class ServiceState(str, Enum):
    ACTIVE = "active"
    DEGRADED = "degraded"
    DISABLED = "disabled"


class PolicyState(str, Enum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    ROLLED_BACK = "rolled_back"


class PolicyDeploymentState(str, Enum):
    """Durable state of a provider policy deployment transaction."""

    PENDING = "pending"
    PROVIDER_APPLIED = "provider_applied"
    COMPLETED = "completed"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class NetworkIdentityORM(Base):
    __tablename__ = "network_identities"
    __table_args__ = (
        UniqueConstraint("provider", "provider_node_id", name="uq_network_identity_provider_node"),
        Index("ix_network_identities_node_provider", "node_id", "provider"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    identity_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_node_id: Mapped[str] = mapped_column(String(128), nullable=False)
    dns_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    addresses_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default=IdentityState.BOUND.value)
    bound_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class NetworkEnrollmentORM(Base):
    __tablename__ = "network_enrollments"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "provider_key_id",
            name="uq_network_enrollment_provider_key",
        ),
        Index("ix_network_enrollments_node_state", "node_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    enrollment_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_key_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    binding_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    identity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NetworkLinkORM(Base):
    __tablename__ = "network_links"
    __table_args__ = (
        UniqueConstraint("source_node_id", "target_node_id", name="uq_network_link_pair"),
        Index("ix_network_links_path_observed", "path_type", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    link_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    source_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    path_type: Mapped[str] = mapped_column(String(16), nullable=False, default=LinkPathType.UNKNOWN.value)
    relay_region: Mapped[str | None] = mapped_column(String(32), nullable=True)
    endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rtt_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    jitter_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    packet_loss_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    mtu: Mapped[int | None] = mapped_column(Integer, nullable=True)
    throughput_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    successful: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class NetworkRouteORM(Base):
    __tablename__ = "network_routes"
    __table_args__ = (
        Index("ix_network_routes_prefix_state", "prefix", "state"),
        Index("ix_network_routes_site_state", "site_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    route_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    prefix: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    advertiser_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=RouteState.PENDING.value)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_exit_route: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class NetworkRouteMutationGuardORM(Base):
    """Per-route durable guard that prevents concurrent provider mutations."""

    __tablename__ = "network_route_mutation_guards"

    route_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("network_routes.route_id", ondelete="CASCADE"),
        primary_key=True,
    )
    active_mutation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class NetworkRouteMutationORM(Base):
    """Outbox/history row for one provider-backed route state change."""

    __tablename__ = "network_route_mutations"
    __table_args__ = (
        Index("ix_network_route_mutations_status_created", "status", "created_at"),
        Index("ix_network_route_mutations_route_created", "route_id", "created_at"),
        Index(
            "ix_network_route_mutations_reconcile_lease",
            "status",
            "lease_expires_at",
            "updated_at",
        ),
        UniqueConstraint("idempotency_key", name="uq_network_route_mutation_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mutation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    route_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("network_routes.route_id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    from_state: Mapped[str] = mapped_column(String(16), nullable=False)
    target_state: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_node_id: Mapped[str] = mapped_column(String(128), nullable=False)
    prefix: Mapped[str] = mapped_column(String(64), nullable=False)
    desired_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    provider_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=RouteMutationState.PENDING.value
    )
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_observation_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Reconciliation can be triggered by an API request or by any API worker.
    # A row lease prevents two replicas from performing the same Provider
    # read-back/mutation concurrently while still allowing crash recovery.
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    provider_applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RelayRegionORM(Base):
    __tablename__ = "relay_regions"
    __table_args__ = (Index("ix_relay_regions_region_state", "region_code", "state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    relay_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    region_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    node_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="SET NULL"), nullable=True, index=True
    )
    endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=RelayState.HEALTHY.value)
    capacity_mbps: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    active_sessions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_throughput_mbps: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class NetworkServiceORM(Base):
    __tablename__ = "network_services"
    __table_args__ = (
        UniqueConstraint("trust_domain", "name", name="uq_network_service_domain_name"),
        Index("ix_network_services_domain_state", "trust_domain", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    trust_domain: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    target_node_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="SET NULL"), nullable=True, index=True
    )
    target_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    port_start: Mapped[int] = mapped_column(Integer, nullable=False)
    port_end: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=ServiceState.ACTIVE.value)
    allowed_principals_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    required_posture_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    connector_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class NetworkPolicyORM(Base):
    __tablename__ = "network_policies"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_network_policy_name_version"),
        Index("ix_network_policies_state_created", "state", "created_at"),
        Index(
            "uq_network_policies_single_active",
            "state",
            unique=True,
            sqlite_where=text("state = 'active'"),
            postgresql_where=text("state = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    policy_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=PolicyState.CANDIDATE.value)
    revision: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_json: Mapped[str] = mapped_column(Text, nullable=False)
    compiled_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class NetworkPolicyDeploymentGuardORM(Base):
    """Singleton row used to serialize policy activations across workers.

    The row is intentionally separate from deployment history.  A partial
    unique index on history cannot protect the first activation race because
    two transactions can both observe an empty active-policy set.
    """

    __tablename__ = "network_policy_deployment_guards"

    guard_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_deployment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class NetworkPolicyDeploymentORM(Base):
    """Outbox/history row for one provider policy activation or rollback."""

    __tablename__ = "network_policy_deployments"
    __table_args__ = (
        Index("ix_network_policy_deployments_status_created", "status", "created_at"),
        Index("ix_network_policy_deployments_policy_created", "policy_id", "created_at"),
        UniqueConstraint("idempotency_key", name="uq_network_policy_deployment_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deployment_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    policy_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("network_policies.policy_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False, default="activate")
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_revision: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expected_active_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=PolicyDeploymentState.PENDING.value)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_revision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_artifact_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    provider_applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NetworkPolicyAuditORM(Base):
    __tablename__ = "network_policy_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    policy_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


RESERVED_LINK_METADATA_KEYS = frozenset(
    {"control_plane_evidence", "transport_security"}
)


class NetworkIdentityReport(StrictSchema):
    provider: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9-]{1,31}$")]
    provider_node_id: Identifier
    dns_name: str | None = Field(default=None, max_length=255)
    addresses: list[str] = Field(default_factory=list, max_length=8)
    expires_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("addresses")
    @classmethod
    def validate_addresses(cls, values: list[str]) -> list[str]:
        import ipaddress

        result: list[str] = []
        for value in values:
            normalized = str(ipaddress.ip_address(value))
            if normalized not in result:
                result.append(normalized)
        return result


class NetworkIdentityBind(NetworkIdentityReport):
    enrollment_id: Identifier
    binding_token: SecretStr


class NetworkIdentityResponse(StrictSchema):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    identity_id: str
    node_id: str
    provider: str
    provider_node_id: str
    dns_name: str | None
    addresses: list[str]
    state: IdentityState
    bound_at: datetime
    last_seen_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    metadata: dict[str, Any]


class NetworkLinkReport(StrictSchema):
    path_type: LinkPathType = LinkPathType.UNKNOWN
    relay_region: str | None = Field(default=None, max_length=32)
    endpoint: str | None = Field(default=None, max_length=255)
    rtt_ms: float | None = Field(default=None, ge=0, le=600_000, allow_inf_nan=False)
    jitter_ms: float | None = Field(default=None, ge=0, le=600_000, allow_inf_nan=False)
    packet_loss_pct: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    mtu: int | None = Field(default=None, ge=576, le=65_535)
    throughput_mbps: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    successful: bool = True
    observed_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def bound_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        try:
            encoded = json.dumps(value, separators=(",", ":"), sort_keys=True)
        except (TypeError, ValueError):
            raise ValueError("link metadata must be JSON-serializable") from None
        if len(encoded.encode("utf-8")) > 4096:
            raise ValueError("link metadata exceeds 4 KiB")
        # These fields are emitted only by the control plane after resolving
        # both Overlay identities. Responses inherit this schema, so allow the
        # server-owned fields only while constructing a response model.
        if cls.__name__ != "NetworkLinkResponse" and any(
            str(key).casefold() in RESERVED_LINK_METADATA_KEYS for key in value
        ):
            raise ValueError("link metadata contains control-plane reserved fields")
        forbidden = ("token", "secret", "password", "credential", "private", "key")
        if any(
            any(marker in str(key).lower() for marker in forbidden)
            for key in value
        ):
            raise ValueError("link metadata must not contain credential fields")
        return value


class NetworkLinkResponse(NetworkLinkReport):
    link_id: str
    source_node_id: str
    target_node_id: str
    observed_at: datetime


class NetworkRouteCreate(StrictSchema):
    prefix: str
    site_id: Identifier
    advertiser_node_id: Identifier
    priority: int = Field(default=100, ge=0, le=10_000)
    is_exit_route: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("prefix")
    @classmethod
    def validate_prefix(cls, value: str) -> str:
        import ipaddress

        return str(ipaddress.ip_network(value, strict=True))

    @model_validator(mode="after")
    def validate_exit_route(self) -> "NetworkRouteCreate":
        if self.is_exit_route and self.prefix not in {"0.0.0.0/0", "::/0"}:
            raise ValueError("exit routes must use an IPv4 or IPv6 default prefix")
        if not self.is_exit_route and self.prefix in {"0.0.0.0/0", "::/0"}:
            raise ValueError("default prefixes must be explicitly marked as exit routes")
        return self


class NetworkRouteResponse(NetworkRouteCreate):
    route_id: str
    state: RouteState
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class NetworkRouteMutationResponse(StrictSchema):
    mutation_id: str
    route_id: str
    operation: str
    from_state: RouteState
    target_state: RouteState
    provider: str
    provider_node_id: str
    prefix: str
    desired_enabled: bool
    provider_required: bool
    status: RouteMutationState
    actor: str
    idempotency_key: str
    provider_revision: str | None
    provider_observation: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    provider_applied_at: datetime | None
    completed_at: datetime | None
    reconciled_at: datetime | None


class RelayRegionUpsert(StrictSchema):
    relay_id: Identifier | None = None
    region_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=32)]
    node_id: Identifier | None = None
    endpoint: str = Field(min_length=1, max_length=255)
    state: RelayState = RelayState.HEALTHY
    capacity_mbps: float = Field(default=0, ge=0, allow_inf_nan=False)
    active_sessions: int = Field(default=0, ge=0)
    current_throughput_mbps: float = Field(default=0, ge=0, allow_inf_nan=False)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_capacity(self) -> "RelayRegionUpsert":
        if self.capacity_mbps and self.current_throughput_mbps > self.capacity_mbps * 1.25:
            raise ValueError("relay throughput cannot exceed declared capacity by more than 25 percent")
        return self


class RelayRegionResponse(RelayRegionUpsert):
    relay_id: str
    last_seen_at: datetime | None


class NetworkServiceCreate(StrictSchema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    trust_domain: Identifier = "default"
    protocol: Annotated[str, StringConstraints(to_lower=True, pattern=r"^(tcp|udp|http|https|ssh|rdp)$")]
    target_node_id: Identifier | None = None
    target_host: str | None = Field(default=None, max_length=255)
    port_start: int = Field(ge=1, le=65_535)
    port_end: int | None = Field(default=None, ge=1, le=65_535)
    state: ServiceState = ServiceState.ACTIVE
    allowed_principals: list[Identifier] = Field(default_factory=list, max_length=128)
    required_posture: dict[str, Any] = Field(default_factory=dict)
    connector_group: Identifier | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("target_host")
    @classmethod
    def validate_target_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        import ipaddress
        import re

        value = value.strip().rstrip(".")
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
        if len(value) > 253 or not re.fullmatch(
            r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
            value,
        ):
            raise ValueError("target_host must be an IP address or DNS hostname")
        return value.lower()

    @model_validator(mode="after")
    def validate_target_and_ports(self) -> "NetworkServiceCreate":
        if not self.target_node_id and not self.target_host:
            raise ValueError("target_node_id or target_host is required")
        if self.port_end is None:
            self.port_end = self.port_start
        if self.port_end < self.port_start:
            raise ValueError("port_end must be greater than or equal to port_start")
        if self.required_posture and not self.connector_group:
            raise ValueError("posture-gated services require a connector_group")
        return self


class NetworkServiceResponse(NetworkServiceCreate):
    service_id: str
    port_end: int
    created_at: datetime
    updated_at: datetime


class NetworkServiceUpdate(StrictSchema):
    protocol: Annotated[
        str | None,
        StringConstraints(to_lower=True, pattern=r"^(tcp|udp|http|https|ssh|rdp)$"),
    ] = None
    target_node_id: Identifier | None = None
    target_host: str | None = Field(default=None, max_length=255)
    port_start: int | None = Field(default=None, ge=1, le=65_535)
    port_end: int | None = Field(default=None, ge=1, le=65_535)
    state: ServiceState | None = None
    allowed_principals: list[Identifier] | None = Field(default=None, max_length=128)
    required_posture: dict[str, Any] | None = None
    connector_group: Identifier | None = None
    metadata: dict[str, Any] | None = None

    @field_validator("target_host")
    @classmethod
    def validate_target_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return NetworkServiceCreate.validate_target_host(value)

    @model_validator(mode="after")
    def validate_ports(self) -> "NetworkServiceUpdate":
        if self.port_start is not None and self.port_end is not None:
            if self.port_end < self.port_start:
                raise ValueError("port_end must be greater than or equal to port_start")
        return self


class NetworkServiceResolvedResponse(StrictSchema):
    service_id: str
    name: str
    trust_domain: str
    protocol: str
    target_host: str
    port_start: int
    port_end: int
    state: ServiceState
    connector_group: Identifier | None = None
    connector_grant: str | None = Field(default=None, repr=False)
    connector_grant_expires_at: datetime | None = None


class NetworkPolicyRule(StrictSchema):
    subjects: list[Identifier] = Field(min_length=1, max_length=64)
    destinations: list[Identifier] = Field(min_length=1, max_length=64)
    ports: list[str] = Field(min_length=1, max_length=64)
    via: list[Identifier] = Field(default_factory=list, max_length=16)

    @field_validator("subjects", "destinations")
    @classmethod
    def reject_wildcard_targets(cls, values: list[str]) -> list[str]:
        if "*" in values:
            raise ValueError("wildcard subjects and destinations are not allowed")
        return list(dict.fromkeys(values))

    @field_validator("ports")
    @classmethod
    def validate_ports(cls, values: list[str]) -> list[str]:
        import re

        pattern = re.compile(r"^(?:(?:tcp|udp):\d{1,5}(?:-\d{1,5})?|icmp:\*)$")
        normalized: list[str] = []
        intervals: dict[str, list[tuple[int, int]]] = {"tcp": [], "udp": []}
        for value in values:
            value = value.strip().lower()
            if value in {"*", "tcp:*", "udp:*"}:
                raise ValueError("all-port capabilities are not allowed in generated policies")
            if not pattern.fullmatch(value):
                raise ValueError(f"invalid network capability: {value}")
            numbers = [int(part) for part in re.findall(r"\d+", value)]
            if any(number < 1 or number > 65_535 for number in numbers):
                raise ValueError(f"port is outside the valid range: {value}")
            if len(numbers) == 2 and numbers[1] < numbers[0]:
                raise ValueError(f"port range is reversed: {value}")
            protocol = value.split(":", 1)[0]
            if protocol in intervals:
                start = numbers[0]
                end = numbers[1] if len(numbers) == 2 else start
                intervals[protocol].append((start, end))
            if value not in normalized:
                normalized.append(value)
        for protocol, ranges in intervals.items():
            cursor = 1
            for start, end in sorted(ranges):
                if start > cursor:
                    break
                cursor = max(cursor, end + 1)
                if cursor > 65_535:
                    raise ValueError(f"all-port {protocol} capabilities are not allowed")
        return normalized


class NetworkPolicyCreate(StrictSchema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    groups: dict[str, list[Identifier]] = Field(default_factory=dict, max_length=128)
    tag_owners: dict[str, list[Identifier]] = Field(default_factory=dict, max_length=128)
    rules: list[NetworkPolicyRule] = Field(min_length=1, max_length=256)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_policy_references(self) -> "NetworkPolicyCreate":
        for group, members in self.groups.items():
            if not group.startswith("group:") or not members or len(members) > 256:
                raise ValueError("groups must use group: names with non-empty bounded members")
        for tag, owners in self.tag_owners.items():
            if not tag.startswith("tag:") or not owners or len(owners) > 64:
                raise ValueError("tag owners must use tag: names with non-empty bounded owners")
        referenced_groups = {
            value
            for rule in self.rules
            for value in rule.subjects + rule.destinations + rule.via
            if value.startswith("group:")
        }
        referenced_tags = {
            value
            for rule in self.rules
            for value in rule.subjects + rule.destinations + rule.via
            if value.startswith("tag:")
        }
        if referenced_groups - set(self.groups):
            raise ValueError("policy references undefined groups")
        if referenced_tags - set(self.tag_owners):
            raise ValueError("policy references tags without explicit owners")
        return self


class NetworkPolicyResponse(StrictSchema):
    policy_id: str
    name: str
    version: int
    state: PolicyState
    revision: str
    source: dict[str, Any]
    compiled: dict[str, Any]
    created_by: str
    created_at: datetime
    activated_at: datetime | None
    notes: str | None


class NetworkPolicyDeploymentResponse(StrictSchema):
    deployment_id: str
    policy_id: str
    operation: str
    provider: str
    policy_revision: str
    expected_active_revision: str | None
    status: PolicyDeploymentState
    actor: str
    provider_revision: str | None
    error_code: str | None
    error_message: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    provider_applied_at: datetime | None
    completed_at: datetime | None
    reconciled_at: datetime | None


class NetworkPolicyActivation(StrictSchema):
    # Required even though null is valid: null means the caller observed no
    # active revision, while a hash means the caller observed that exact one.
    expected_active_revision: str | None = Field(...)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        import re

        if not re.fullmatch(r"[A-Za-z0-9_.:@/-]{1,128}", value):
            raise ValueError("idempotency_key contains unsupported characters")
        return value

    @field_validator("expected_active_revision")
    @classmethod
    def validate_revision(cls, value: str | None) -> str | None:
        if value is None:
            return None
        import re

        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("expected_active_revision must be a SHA-256 revision")
        return value


class NetworkPolicyPreviewResponse(StrictSchema):
    candidate: NetworkPolicyResponse
    active_policy_id: str | None
    active_revision: str | None
    artifact: dict[str, Any]
    unified_diff: list[str]
    provider: str
    publish_mode: str
    validation_status: str
    publish_ready: bool
