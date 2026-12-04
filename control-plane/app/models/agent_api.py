"""Explicit, credential-free response contracts for external Agents."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import DecisionType, IngressStatus, NodeStatus
from app.models.resource_pool import ResourcePoolType


class AgentModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="ignore")


class AgentHealthResponse(AgentModel):
    status: str


class AgentReadinessCheck(AgentModel):
    status: str
    required: bool
    error: Optional[str] = None
    latency_ms: Optional[float] = None


class AgentReadinessResponse(AgentModel):
    status: str
    checks: dict[str, AgentReadinessCheck] = Field(default_factory=dict)


class AgentNodeResponse(AgentModel):
    node_id: str
    name: str
    region: str
    status: NodeStatus
    role: str
    priority: int
    remote_exec_enabled: bool
    auto_update_enabled: bool
    desired_agent_version: Optional[str] = None
    agent_version: Optional[str] = None
    last_heartbeat_at: Optional[datetime] = None
    rtt_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    cpu_usage_pct: Optional[float] = None
    memory_usage_pct: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    disk_used_pct: Optional[float] = None
    load1: Optional[float] = None
    created_at: datetime
    updated_at: datetime


class AgentOverlayHealthResponse(AgentModel):
    provider: str
    status: str


class AgentOverlayNodeResponse(AgentModel):
    id: Optional[str] = None
    name: str
    given_name: Optional[str] = None
    ip_addresses: list[str] = Field(default_factory=list)
    online: bool
    last_seen: Optional[str] = None
    expiry: Optional[str] = None
    created_at: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    approved_routes: list[str] = Field(default_factory=list)
    available_routes: list[str] = Field(default_factory=list)
    subnet_routes: list[str] = Field(default_factory=list)


class AgentOverlayNodeListResponse(AgentModel):
    provider: str
    count: int
    nodes: list[AgentOverlayNodeResponse] = Field(default_factory=list)


class AgentResourcePoolResponse(AgentModel):
    pool_id: str
    name: str
    pool_type: ResourcePoolType
    description: Optional[str] = None
    enabled: bool
    scheduling_weight: int
    created_at: datetime
    updated_at: datetime


class AgentTransferMetrics(AgentModel):
    request_count: int = 0
    planned_request_count: int = 0
    pending_request_count: int = 0
    completed_request_count: int = 0
    plan_count: int = 0
    active_plan_count: int = 0
    running_plan_count: int = 0
    paused_plan_count: int = 0
    completed_plan_count: int = 0
    failed_plan_count: int = 0
    cancelled_plan_count: int = 0
    report_count: int = 0
    success_report_count: int = 0
    failed_report_count: int = 0
    success_rate: Optional[float] = None
    bytes_transferred: int = 0
    avg_mbps: Optional[float] = None
    compatibility_mode: bool = False
    node_count: int = 0
    online_node_count: int = 0


class AgentTransferFailure(AgentModel):
    error_code: str
    count: int


class AgentTransferProvider(AgentModel):
    provider_id: str
    plan_count: int = 0
    report_count: int = 0
    success_report_count: int = 0
    failed_report_count: int = 0
    bytes_transferred: int = 0
    avg_mbps: Optional[float] = None
    success_rate: Optional[float] = None
    node_id: Optional[str] = None
    node_status: Optional[str] = None
    region: Optional[str] = None
    rtt_ms: Optional[float] = None
    free_bandwidth_mbps: Optional[float] = None
    compatibility_source: Optional[str] = None


class AgentTransferRequest(AgentModel):
    request_id: str
    consumer_id: str
    content_hash: str
    requested_offset: int
    requested_length: Optional[int] = None
    priority: int
    max_parallelism: Optional[int] = None
    status: str
    expires_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class AgentTransferPlan(AgentModel):
    plan_id: str
    request_id: str
    consumer_id: str
    content_hash: str
    strategy: str
    total_bytes: int
    requested_offset: int
    requested_length: int
    chunk_size: Optional[int] = None
    parallelism: int
    progress_bytes: int
    attempt_count: int
    max_attempts: int
    status: str
    expires_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class AgentTransferReport(AgentModel):
    report_id: str
    plan_id: str
    participant_id: str
    bytes_transferred: int
    duration_ms: Optional[int] = None
    avg_mbps: Optional[float] = None
    success: bool
    error_code: Optional[str] = None
    created_at: datetime


class AgentTransferOverviewResponse(AgentModel):
    metrics: AgentTransferMetrics
    failures: list[AgentTransferFailure] = Field(default_factory=list)
    providers: list[AgentTransferProvider] = Field(default_factory=list)
    recent_requests: list[AgentTransferRequest] = Field(default_factory=list)
    recent_plans: list[AgentTransferPlan] = Field(default_factory=list)
    recent_reports: list[AgentTransferReport] = Field(default_factory=list)


class AgentIngressResponse(AgentModel):
    ingress_id: str
    path: str
    target_node_id: str
    status: IngressStatus
    priority: int
    ttl_seconds: int
    created_at: datetime
    updated_at: datetime
    expires_at: Optional[datetime] = None


class AgentDecisionResponse(AgentModel):
    decision_id: str
    decision_type: DecisionType
    ingress_path: Optional[str] = None
    selected_node_id: Optional[str] = None
    previous_node_id: Optional[str] = None
    score: Optional[float] = None
    reason: Optional[str] = None
    expires_at: Optional[datetime] = None
    created_at: datetime


class AgentNetworkIdentityResponse(AgentModel):
    identity_id: str
    node_id: str
    provider: str
    provider_node_id: str
    dns_name: Optional[str] = None
    state: str
    last_seen_at: datetime
    expires_at: Optional[datetime] = None


class AgentNetworkLinkResponse(AgentModel):
    link_id: str
    source_node_id: str
    target_node_id: str
    path_type: str
    relay_region: Optional[str] = None
    rtt_ms: Optional[float] = None
    jitter_ms: Optional[float] = None
    packet_loss_pct: Optional[float] = None
    mtu: Optional[int] = None
    throughput_mbps: Optional[float] = None
    successful: bool
    observed_at: datetime


class AgentNetworkRouteResponse(AgentModel):
    route_id: str
    prefix: str
    site_id: str
    advertiser_node_id: str
    state: str
    priority: int
    is_exit_route: bool
    approved_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    # Populated by the exact v2 route read. Collection reads keep this
    # optional so resolving a route remains bounded at large scale.
    provider: Optional[str] = None
    provider_node_id: Optional[str] = None
    authority_status: Optional[str] = None
    authority_revision: Optional[str] = None
    authority_observation: Optional[dict[str, Any]] = None
    authority_observed_at: Optional[datetime] = None
    authority_actor: Optional[str] = None


class AgentRelayRegionResponse(AgentModel):
    relay_id: str
    region_code: str
    node_id: Optional[str] = None
    state: str
    capacity_mbps: float
    active_sessions: int
    current_throughput_mbps: float
    last_seen_at: Optional[datetime] = None


class AgentNetworkServiceResponse(AgentModel):
    service_id: str
    name: str
    trust_domain: str
    protocol: str
    target_node_id: Optional[str] = None
    port_start: int
    port_end: int
    state: str
    connector_group: Optional[str] = None
    updated_at: datetime


class AgentNetworkPolicyResponse(AgentModel):
    policy_id: str
    name: str
    version: int
    state: str
    revision: str
    created_by: str
    created_at: datetime
    activated_at: Optional[datetime] = None
