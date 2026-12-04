"""
Node (VPS) model for database ORM and Pydantic schemas.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.enums import NodeStatus


# SQLAlchemy ORM Model
class NodeORM(Base):
    __tablename__ = "nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    region: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[NodeStatus] = mapped_column(String(32), nullable=False, default=NodeStatus.ACTIVE)
    access_token_hash: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )
    access_token_prefix: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    access_token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    access_token_revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Only legacy random credentials need reversible storage for transfer-token
    # signing. New versioned credentials are derived and leave this null.
    access_token_legacy_ciphertext: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    remote_exec_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_update_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    desired_agent_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_install_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    last_install_scheduler: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_install_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_install_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Heartbeat metrics
    last_heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rtt_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    packet_loss_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cpu_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    memory_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    free_bandwidth_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cpu_cores: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cpu_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    memory_total_mb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    disk_total_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    disk_used_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load1: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load5: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load15: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    uptime_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tcp_connections: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    udp_connections: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    os_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    kernel_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    architecture: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    virtualization: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    agent_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    # Role and priority
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="worker")
    roles: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    capabilities: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Relay traffic orchestration state (DB-backed drain + per-relay caps)
    relay_drained: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    relay_drained_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    relay_drain_reason: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    relay_drained_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    relay_parallelism_cap: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    relay_rate_limit_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Metadata
    tags: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class NodeMetricSampleORM(Base):
    __tablename__ = "node_metric_samples"
    __table_args__ = (
        Index("ix_node_metric_samples_node_time", "node_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("nodes.node_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    rtt_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    packet_loss_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cpu_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    memory_usage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    disk_used_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    free_bandwidth_mbps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load1: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load5: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    load15: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    probe_results_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# Pydantic Schemas
class NodeBase(BaseModel):
    name: str
    node_id: Optional[str] = None
    ip_address: Optional[str] = None
    region: Optional[str] = None
    cpu_cores: Optional[int] = None
    cpu_name: Optional[str] = None
    memory_total_mb: Optional[int] = None
    disk_total_gb: Optional[float] = None
    disk_used_pct: Optional[float] = None
    load1: Optional[float] = None
    load5: Optional[float] = None
    load15: Optional[float] = None
    uptime_seconds: Optional[int] = None
    tcp_connections: Optional[int] = None
    udp_connections: Optional[int] = None
    os_name: Optional[str] = None
    kernel_version: Optional[str] = None
    architecture: Optional[str] = None
    virtualization: Optional[str] = None
    agent_version: Optional[str] = None
    role: Optional[str] = "worker"
    roles: Optional[str] = None
    capabilities: Optional[str] = None
    priority: int = 0
    tags: Optional[str] = None


class NodeCreate(NodeBase):
    pass


class NodeUpdate(BaseModel):
    name: Optional[str] = None
    ip_address: Optional[str] = None
    region: Optional[str] = None
    status: Optional[NodeStatus] = None
    cpu_cores: Optional[int] = None
    cpu_name: Optional[str] = None
    memory_total_mb: Optional[int] = None
    disk_total_gb: Optional[float] = None
    disk_used_pct: Optional[float] = None
    load1: Optional[float] = None
    load5: Optional[float] = None
    load15: Optional[float] = None
    uptime_seconds: Optional[int] = None
    tcp_connections: Optional[int] = None
    udp_connections: Optional[int] = None
    os_name: Optional[str] = None
    kernel_version: Optional[str] = None
    architecture: Optional[str] = None
    virtualization: Optional[str] = None
    agent_version: Optional[str] = None
    role: Optional[str] = None
    roles: Optional[str] = None
    capabilities: Optional[str] = None
    priority: Optional[int] = None
    tags: Optional[str] = None
    remote_exec_enabled: Optional[bool] = None
    auto_update_enabled: Optional[bool] = None
    desired_agent_version: Optional[str] = Field(default=None, max_length=32)


class NodeControlPolicyUpdate(BaseModel):
    """Exact high-risk changes to the node's remote control authority."""

    model_config = ConfigDict(extra="forbid")

    remote_exec_enabled: Optional[bool] = None
    auto_update_enabled: Optional[bool] = None

    @model_validator(mode="after")
    def require_change(self) -> "NodeControlPolicyUpdate":
        if not self.model_fields_set or all(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("At least one node control policy field is required")
        return self


class NodeProbeResult(BaseModel):
    task_id: int = Field(ge=1)
    value_ms: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)


class NodeHeartbeatUpdate(BaseModel):
    rtt_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    cpu_usage_pct: Optional[float] = None
    memory_usage_pct: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    ip_address: Optional[str] = None
    region: Optional[str] = None
    cpu_cores: Optional[int] = None
    cpu_name: Optional[str] = None
    memory_total_mb: Optional[int] = None
    disk_total_gb: Optional[float] = None
    disk_used_pct: Optional[float] = None
    load1: Optional[float] = None
    load5: Optional[float] = None
    load15: Optional[float] = None
    uptime_seconds: Optional[int] = None
    tcp_connections: Optional[int] = None
    udp_connections: Optional[int] = None
    os_name: Optional[str] = None
    kernel_version: Optional[str] = None
    architecture: Optional[str] = None
    virtualization: Optional[str] = None
    agent_version: Optional[str] = None
    roles: Optional[str] = None
    capabilities: Optional[str] = None
    probe_results: list[NodeProbeResult] = Field(default_factory=list)


class NodeInstallResult(BaseModel):
    status: Literal["success", "failed"]
    scheduler: Optional[str] = Field(default=None, max_length=32)
    message: Optional[str] = Field(default=None, max_length=512)


class NodeResponse(NodeBase):
    id: int
    node_id: str
    ip_address: str
    region: str
    role: str
    status: NodeStatus
    remote_exec_enabled: bool
    auto_update_enabled: bool
    desired_agent_version: Optional[str]
    last_install_status: Optional[str]
    last_install_scheduler: Optional[str]
    last_install_message: Optional[str]
    last_install_at: Optional[datetime]
    last_heartbeat_at: Optional[datetime]
    rtt_ms: Optional[float]
    packet_loss_pct: Optional[float]
    cpu_usage_pct: Optional[float]
    memory_usage_pct: Optional[float]
    free_bandwidth_mbps: Optional[float]
    cpu_cores: Optional[int]
    cpu_name: Optional[str]
    memory_total_mb: Optional[int]
    disk_total_gb: Optional[float]
    disk_used_pct: Optional[float]
    load1: Optional[float]
    load5: Optional[float]
    load15: Optional[float]
    uptime_seconds: Optional[int]
    tcp_connections: Optional[int]
    udp_connections: Optional[int]
    os_name: Optional[str]
    kernel_version: Optional[str]
    architecture: Optional[str]
    virtualization: Optional[str]
    agent_version: Optional[str]
    roles: Optional[str]
    capabilities: Optional[str]
    access_token_prefix: Optional[str] = None
    access_token_version: int = 0
    access_token_revoked_at: Optional[datetime] = None
    relay_drained: bool = False
    relay_drained_at: Optional[datetime] = None
    relay_drain_reason: Optional[str] = None
    relay_drained_by: Optional[str] = None
    relay_parallelism_cap: Optional[int] = None
    relay_rate_limit_mbps: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NodeRegistrationResponse(NodeResponse):
    """One-time enrollment response; regular node reads never include this secret."""

    access_token: str


class NodeMetricSampleResponse(BaseModel):
    observed_at: datetime
    rtt_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    cpu_usage_pct: Optional[float] = None
    memory_usage_pct: Optional[float] = None
    disk_used_pct: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    load1: Optional[float] = None
    load5: Optional[float] = None
    load15: Optional[float] = None
    probe_results: dict[str, Optional[float]] = Field(default_factory=dict)


class NodeProbeTaskResponse(BaseModel):
    id: int
    name: str
    probe_type: str
    target: str
    interval_seconds: int


class NodeMetricHistoryResponse(BaseModel):
    node_id: str
    hours: int
    sample_interval_seconds: int
    tasks: list[NodeProbeTaskResponse]
    samples: list[NodeMetricSampleResponse]
