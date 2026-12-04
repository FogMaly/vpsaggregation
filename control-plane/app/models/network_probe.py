"""Budgeted active network-probe tasks and append-only path evidence."""
from __future__ import annotations

import ipaddress
import json
from datetime import datetime
from enum import Enum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.network import Identifier, LinkPathType


class ProbeKind(str, Enum):
    PING = "ping"
    PING_NETCHECK = "ping_netcheck"


class ProbeTaskState(str, Enum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    FAILED = "failed"
    EXPIRED = "expired"


class ProbeTransitionScope(str, Enum):
    WITHIN_PROBE = "within_probe"
    BETWEEN_PROBES = "between_probes"


class NetworkProbeBudgetORM(Base):
    __tablename__ = "network_probe_budgets"
    __table_args__ = (
        UniqueConstraint(
            "source_node_id",
            "window_started_at",
            name="uq_network_probe_budget_node_window",
        ),
        Index("ix_network_probe_budget_window", "window_ends_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    budget_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    source_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    window_started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    window_ends_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    max_cost: Mapped[int] = mapped_column(Integer, nullable=False)
    used_cost: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class NetworkProbeTaskORM(Base):
    __tablename__ = "network_probe_tasks"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_network_probe_task_idempotency"),
        Index("ix_network_probe_task_claim", "source_node_id", "state", "expires_at"),
        Index("ix_network_probe_task_pair_created", "source_node_id", "target_node_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    source_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    target_provider_node_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target_address: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    packet_count: Mapped[int] = mapped_column(Integer, nullable=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    mtu_probe_sizes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    budget_cost: Mapped[int] = mapped_column(Integer, nullable=False)
    budget_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("network_probe_budgets.budget_id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=ProbeTaskState.QUEUED.value)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


class NetworkProbeSampleORM(Base):
    __tablename__ = "network_probe_samples"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_network_probe_sample_task"),
        Index("ix_network_probe_sample_pair_time", "source_node_id", "target_node_id", "observed_at"),
        Index("ix_network_probe_sample_path_time", "path_type", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sample_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("network_probe_tasks.task_id", ondelete="RESTRICT"), nullable=False
    )
    source_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    path_type: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    explanation: Mapped[str] = mapped_column(String(512), nullable=False)
    relay_region: Mapped[str | None] = mapped_column(String(32), nullable=True)
    endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rtt_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    jitter_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    packet_loss_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    mtu: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nat_mapping_v4: Mapped[str | None] = mapped_column(String(128), nullable=True)
    nat_mapping_v6: Mapped[str | None] = mapped_column(String(128), nullable=True)
    mapping_varies_by_destination: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    udp_available: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ipv4_available: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ipv6_available: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    preferred_relay: Mapped[str | None] = mapped_column(String(32), nullable=True)
    successful: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class NetworkPathTransitionORM(Base):
    __tablename__ = "network_path_transitions"
    __table_args__ = (
        Index("ix_network_path_transition_pair_time", "source_node_id", "target_node_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transition_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    sample_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("network_probe_samples.sample_id", ondelete="CASCADE"), nullable=False
    )
    source_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_node_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("nodes.node_id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_path: Mapped[str] = mapped_column(String(16), nullable=False)
    to_path: Mapped[str] = mapped_column(String(16), nullable=False)
    scope: Mapped[str] = mapped_column(String(24), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class StrictProbeSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NetworkProbeTaskCreate(StrictProbeSchema):
    source_node_id: Identifier
    target_node_id: Identifier
    kind: ProbeKind = ProbeKind.PING_NETCHECK
    packet_count: int = Field(default=3, ge=1, le=10)
    timeout_seconds: int = Field(default=3, ge=1, le=5)
    mtu_probe_sizes: list[int] = Field(default_factory=lambda: [1200, 1280], max_length=4)
    ttl_seconds: int = Field(default=300, ge=30, le=900)
    idempotency_key: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=8,
            max_length=128,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]+$",
        ),
    ]

    @field_validator("mtu_probe_sizes")
    @classmethod
    def validate_mtu_sizes(cls, values: list[int]) -> list[int]:
        result = sorted(set(values))
        if any(value < 576 or value > 1400 for value in result):
            raise ValueError("MTU probe sizes must be between 576 and 1400 bytes")
        return result

    @model_validator(mode="after")
    def validate_pair(self) -> "NetworkProbeTaskCreate":
        if self.source_node_id == self.target_node_id:
            raise ValueError("probe source and target must differ")
        return self


class NetworkProbeBootstrapCreate(StrictProbeSchema):
    source_node_id: Identifier
    target_address: str
    packet_count: int = Field(default=5, ge=1, le=10)
    timeout_seconds: int = Field(default=3, ge=1, le=5)

    @field_validator("target_address")
    @classmethod
    def validate_overlay_target(cls, value: str) -> str:
        address = ipaddress.ip_address(value)
        allowed = (
            address in ipaddress.ip_network("100.64.0.0/10")
            if address.version == 4
            else address in ipaddress.ip_network("fd7a:115c:a1e0::/48")
        )
        if not allowed:
            raise ValueError("target_address must be inside the private Overlay ranges")
        return str(address)


class NetworkProbeTaskResponse(StrictProbeSchema):
    task_id: str
    source_node_id: str
    target_node_id: str
    provider: str
    target_provider_node_id: str
    kind: ProbeKind
    packet_count: int
    timeout_seconds: int
    mtu_probe_sizes: list[int]
    budget_cost: int
    state: ProbeTaskState
    expires_at: datetime
    attempts: int
    max_attempts: int
    created_by: str
    created_at: datetime
    claimed_at: datetime | None
    completed_at: datetime | None
    error_code: str | None


class NetworkProbeTaskCreatedResponse(NetworkProbeTaskResponse):
    budget_remaining: int
    budget_window_ends_at: datetime


class NetworkProbeTaskClaimResponse(StrictProbeSchema):
    task_id: str
    provider: str
    target_provider_node_id: str
    target_address: str
    kind: ProbeKind
    packet_count: int
    timeout_seconds: int
    mtu_probe_sizes: list[int]
    expires_at: datetime
    claim_expires_at: datetime
    claim_token: str = Field(min_length=32, max_length=128, repr=False)

    @field_validator("target_address")
    @classmethod
    def validate_target_address(cls, value: str) -> str:
        return str(ipaddress.ip_address(value))


class NetworkProbeResultReport(StrictProbeSchema):
    claim_token: SecretStr = Field(min_length=32, max_length=128, repr=False)
    observed_at: datetime
    path_type: LinkPathType = LinkPathType.UNKNOWN
    relay_region: str | None = Field(default=None, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    endpoint: str | None = Field(default=None, max_length=255)
    rtt_ms: float | None = Field(default=None, ge=0, le=600_000, allow_inf_nan=False)
    jitter_ms: float | None = Field(default=None, ge=0, le=600_000, allow_inf_nan=False)
    packet_loss_pct: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    mtu: int | None = Field(default=None, ge=576, le=65_535)
    nat_mapping_v4: str | None = Field(default=None, max_length=128)
    nat_mapping_v6: str | None = Field(default=None, max_length=128)
    mapping_varies_by_destination: bool | None = None
    udp_available: bool | None = None
    ipv4_available: bool | None = None
    ipv6_available: bool | None = None
    preferred_relay: str | None = Field(default=None, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    ping_attempts: int = Field(default=0, ge=0, le=20)
    ping_replies: int = Field(default=0, ge=0, le=20)
    direct_replies: int = Field(default=0, ge=0, le=20)
    relay_replies: int = Field(default=0, ge=0, le=20)
    peer_relay_replies: int = Field(default=0, ge=0, le=20)
    mtu_successful_sizes: list[int] = Field(default_factory=list, max_length=4)
    path_sequence: list[LinkPathType] = Field(default_factory=list, max_length=20)
    port_mapping_protocols: list[
        Annotated[str, StringConstraints(pattern=r"^(upnp|pmp|pcp)$")]
    ] = Field(default_factory=list, max_length=3)
    successful: bool
    error_code: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_]+$")

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        lowered = text.lower()
        forbidden = ("nodekey:", "machinekey:", "discokey:", "preauthkey:", "tskey-", "privatekey:")
        if not text or any(marker in lowered for marker in forbidden) or any(ord(char) < 32 for char in text):
            raise ValueError("endpoint contains unsupported data")
        return text

    @field_validator("nat_mapping_v4", "nat_mapping_v6")
    @classmethod
    def validate_nat_mapping(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        try:
            if text.startswith("["):
                host, _, port = text[1:].partition("]:")
            else:
                host, _, port = text.rpartition(":")
            ipaddress.ip_address(host)
            if not port.isdigit() or not 1 <= int(port) <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError("NAT mapping must be an IP:port value") from None
        return text

    @field_validator("mtu_successful_sizes")
    @classmethod
    def validate_successful_mtu_sizes(cls, values: list[int]) -> list[int]:
        result = sorted(set(values))
        if any(value < 576 or value > 1400 for value in result):
            raise ValueError("successful MTU probe sizes are out of range")
        return result

    @model_validator(mode="after")
    def validate_counts(self) -> "NetworkProbeResultReport":
        if self.ping_replies > self.ping_attempts:
            raise ValueError("ping replies cannot exceed attempts")
        if self.direct_replies + self.relay_replies > self.ping_replies:
            raise ValueError("classified replies cannot exceed all replies")
        if self.peer_relay_replies > self.relay_replies:
            raise ValueError("peer relay replies cannot exceed relay replies")
        if len(self.path_sequence) > self.ping_replies:
            raise ValueError("path sequence cannot exceed ping replies")
        return self

    def evidence(self) -> dict[str, Any]:
        value = {
            "ping_attempts": self.ping_attempts,
            "ping_replies": self.ping_replies,
            "direct_replies": self.direct_replies,
            "relay_replies": self.relay_replies,
            "peer_relay_replies": self.peer_relay_replies,
            "mtu_successful_sizes": self.mtu_successful_sizes,
            "path_sequence": [item.value for item in self.path_sequence],
            "port_mapping_protocols": self.port_mapping_protocols,
        }
        # Bound the stored evidence even if this schema grows later.
        if len(json.dumps(value, separators=(",", ":")).encode("utf-8")) > 4096:
            raise ValueError("probe evidence exceeds 4 KiB")
        return value


class NetworkProbeSampleResponse(StrictProbeSchema):
    sample_id: str
    task_id: str
    source_node_id: str
    target_node_id: str
    path_type: LinkPathType
    reason_code: str
    explanation: str
    relay_region: str | None
    endpoint: str | None
    rtt_ms: float | None
    jitter_ms: float | None
    packet_loss_pct: float | None
    mtu: int | None
    nat_mapping_v4: str | None
    nat_mapping_v6: str | None
    mapping_varies_by_destination: bool | None
    udp_available: bool | None
    ipv4_available: bool | None
    ipv6_available: bool | None
    preferred_relay: str | None
    successful: bool
    evidence: dict[str, Any]
    observed_at: datetime


class NetworkPathTransitionResponse(StrictProbeSchema):
    transition_id: str
    sample_id: str
    source_node_id: str
    target_node_id: str
    from_path: LinkPathType
    to_path: LinkPathType
    scope: ProbeTransitionScope
    sequence: int
    reason_code: str
    evidence: dict[str, Any]
    observed_at: datetime


class NetworkProbeTimeSeriesResponse(StrictProbeSchema):
    source_node_id: str
    target_node_id: str
    samples: list[NetworkProbeSampleResponse]
    transitions: list[NetworkPathTransitionResponse]


class NetworkPathExplanationResponse(StrictProbeSchema):
    source_node_id: str
    target_node_id: str
    current_path: LinkPathType
    reason_code: str
    explanation: str
    evidence: dict[str, Any]
    observed_at: datetime
    recent_transitions: list[NetworkPathTransitionResponse]
