"""
Node service for business logic related to VPS nodes.
"""
from __future__ import annotations

import ipaddress
import json
import re
import uuid
from datetime import datetime
from typing import List, Optional

import httpx

from app.core.config import settings
from app.core.enums import NodeStatus, EventType, EventSeverity
from app.core.node_egress_policy import strip_privileged_node_tags
from app.models.node import (
    NodeCreate,
    NodeHeartbeatUpdate,
    NodeInstallResult,
    NodeMetricHistoryResponse,
    NodeMetricSampleORM,
    NodeMetricSampleResponse,
    NodeProbeTaskResponse,
    NodeORM,
    NodeRegistrationResponse,
    NodeResponse,
    NodeUpdate,
)
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.repositories.event_repo import EventRepository
from app.repositories.node_fail_close import invalidate_node_data_plane
from app.core.cache import CacheClient
from app.core.node_credentials import (
    NodeCredentialError,
    NodeCredentialManager,
)

_IP_REGION_CACHE: dict[str, Optional[str]] = {}


KOMARI_PROBE_TASKS = (
    {"id": 1, "name": "北京电信", "probe_type": "icmp", "target": "219.141.136.12", "interval_seconds": 30},
    {"id": 4, "name": "上海电信", "probe_type": "icmp", "target": "202.96.209.133", "interval_seconds": 30},
    {"id": 5, "name": "上海联通", "probe_type": "icmp", "target": "210.22.97.1", "interval_seconds": 30},
    {"id": 6, "name": "上海移动", "probe_type": "icmp", "target": "211.136.112.200", "interval_seconds": 30},
    {"id": 8, "name": "广州联通", "probe_type": "icmp", "target": "210.21.196.6", "interval_seconds": 30},
    {"id": 9, "name": "广州移动", "probe_type": "icmp", "target": "120.196.165.24", "interval_seconds": 30},
    {"id": 10, "name": "厦门", "probe_type": "tcp", "target": "fj-xiamen-cu-v4.ip.zstaticcdn.com:443", "interval_seconds": 30},
)


class NodeService:
    """Service for node management."""

    def __init__(
        self,
        node_repo: NodeRepository,
        event_repo: EventRepository,
        metric_repo: Optional[NodeMetricSampleRepository] = None,
        credential_manager: NodeCredentialManager | None = None,
    ):
        self.node_repo = node_repo
        self.event_repo = event_repo
        self.metric_repo = metric_repo
        self.credential_manager = credential_manager or NodeCredentialManager()

    async def register_node(
        self,
        node_data: NodeCreate,
        *,
        allow_privileged_tags: bool = False,
    ) -> NodeRegistrationResponse:
        """Register a new node. Strips admin-only authorization tags for non-admin callers."""
        node_id = node_data.node_id or await self._generate_node_id(node_data.name)
        existing = await self.node_repo.get_by_node_id(node_id)
        if existing:
            raise ValueError(f"Node {node_id} already exists")

        effective_tags = (
            node_data.tags
            if allow_privileged_tags
            else strip_privileged_node_tags(node_data.tags)
        )
        credential = self.credential_manager.next_material(node_id)
        orm_node = await self.node_repo.create(
            node_id=node_id,
            name=node_data.name,
            ip_address=node_data.ip_address or "",
            region=node_data.region or "--",
            role=node_data.role or "worker",
            roles=node_data.roles,
            capabilities=node_data.capabilities,
            priority=node_data.priority,
            tags=effective_tags,
            status=NodeStatus.ENABLED,
            access_token_hash=credential.token_hash,
            access_token_prefix=credential.token_prefix,
            access_token_version=credential.version,
            access_token_revoked_at=None,
            access_token_legacy_ciphertext=None,
        )

        await self._log_event(
            event_type=EventType.NODE_UP,
            severity=EventSeverity.INFO,
            source=node_id,
            message=f"Node {node_id} registered and enabled",
        )

        public = self._to_response(orm_node)
        return NodeRegistrationResponse(**public.model_dump(), access_token=credential.token)

    async def get_node(self, node_id: str) -> Optional[NodeResponse]:
        """Get node by ID."""
        node = await self.node_repo.get_by_node_id(node_id)
        return self._to_response(node) if node else None

    async def list_nodes(
        self,
        status: Optional[NodeStatus] = None,
        region: Optional[str] = None,
        limit: int = 100,
        include_internal: bool = False,
    ) -> List[NodeResponse]:
        """List nodes with filters (excluding internal virtual relay nodes by default)."""
        filters = {}
        if status:
            filters["status"] = status
        if region:
            filters["region"] = region

        nodes = await self.node_repo.list(filters=filters, limit=limit, order_by="created_at", desc=True)
        if not include_internal:
            # The relay row created before the internal role existed still has
            # role "provider", so match its node ID as well.
            relay_id = str(settings.transfer.desktop_upload_relay_node_id or "").strip()
            nodes = [
                n for n in nodes
                if str(getattr(n, "role", "") or "").strip().lower() != "internal_relay"
                and n.node_id != relay_id
            ]
        return [self._to_response(n) for n in nodes]

    async def update_node(self, node_id: str, update_data: NodeUpdate) -> Optional[NodeResponse]:
        """Update node information."""
        values = update_data.model_dump(exclude_unset=True)
        if not values:
            return await self.get_node(node_id)

        existing = await self.node_repo.get_by_node_id(node_id)
        if not existing:
            return None

        updated = await self.node_repo.update_by_node_id(node_id, values)
        if updated:
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.INFO,
                source=node_id,
                message=f"Node {node_id} updated: {values}",
            )
        return self._to_response(updated) if updated else None

    async def approve_node(self, node_id: str) -> Optional[NodeResponse]:
        """Approve a pending node registration."""
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            return None

        updated = await self.node_repo.update_by_node_id(node_id, {"status": NodeStatus.ENABLED})
        if updated:
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.INFO,
                source=node_id,
                message=f"Node {node_id} approved for access",
            )
        return self._to_response(updated) if updated else None

    async def reject_node(self, node_id: str) -> bool:
        """Reject a pending node registration by deleting it."""
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            return False

        deleted = await self.node_repo.delete_by_node_id(node_id)
        if deleted:
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.WARNING,
                source=node_id,
                message=f"Node {node_id} rejected and deleted",
            )
        return deleted

    async def process_heartbeat(
        self,
        node_id: str,
        heartbeat: NodeHeartbeatUpdate,
        client_ip: Optional[str] = None,
    ) -> Optional[NodeResponse]:
        """Process node heartbeat and update status."""
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            raise ValueError(f"Node {node_id} not found")

        heartbeat = self._normalize_legacy_heartbeat(heartbeat)
        previous_status = self._status_value(node.status)
        next_status = self._status_from_heartbeat(heartbeat, previous_status)
        heartbeat_ip = self._clean_public_ip(heartbeat.ip_address) or self._clean_public_ip(client_ip)
        heartbeat_region = self._clean_region(heartbeat.region)
        if not heartbeat_region and self._should_update_region(node.region, None):
            heartbeat_region = await self._detect_region_from_ip(heartbeat_ip)
        next_ip_address = heartbeat_ip if self._should_update_ip(node.ip_address, heartbeat_ip) else None
        next_region = heartbeat_region if self._should_update_region(node.region, heartbeat_region) else None

        updated = await self.node_repo.update_heartbeat(
            node_id=node_id,
            rtt_ms=heartbeat.rtt_ms,
            packet_loss_pct=heartbeat.packet_loss_pct,
            cpu_usage_pct=heartbeat.cpu_usage_pct,
            memory_usage_pct=heartbeat.memory_usage_pct,
            free_bandwidth_mbps=heartbeat.free_bandwidth_mbps,
            ip_address=next_ip_address,
            region=next_region,
            cpu_cores=heartbeat.cpu_cores,
            cpu_name=heartbeat.cpu_name,
            memory_total_mb=heartbeat.memory_total_mb,
            disk_total_gb=heartbeat.disk_total_gb,
            disk_used_pct=heartbeat.disk_used_pct,
            load1=heartbeat.load1,
            load5=heartbeat.load5,
            load15=heartbeat.load15,
            uptime_seconds=heartbeat.uptime_seconds,
            tcp_connections=heartbeat.tcp_connections,
            udp_connections=heartbeat.udp_connections,
            os_name=heartbeat.os_name,
            kernel_version=heartbeat.kernel_version,
            architecture=heartbeat.architecture,
            virtualization=heartbeat.virtualization,
            agent_version=heartbeat.agent_version,
            status=next_status,
        )

        if self.metric_repo is not None:
            await self.metric_repo.record(node_id, {
                "rtt_ms": heartbeat.rtt_ms,
                "packet_loss_pct": heartbeat.packet_loss_pct,
                "cpu_usage_pct": heartbeat.cpu_usage_pct,
                "memory_usage_pct": heartbeat.memory_usage_pct,
                "disk_used_pct": heartbeat.disk_used_pct,
                "free_bandwidth_mbps": heartbeat.free_bandwidth_mbps,
                "load1": heartbeat.load1,
                "load5": heartbeat.load5,
                "load15": heartbeat.load15,
                "probe_results_json": json.dumps(
                    {str(item.task_id): item.value_ms for item in heartbeat.probe_results},
                    separators=(",", ":"),
                ),
            })

        if CacheClient.is_configured():
            try:
                await CacheClient.set_json(f"node:{node_id}:heartbeat", heartbeat.model_dump(), ttl_seconds=60)
            except Exception:
                pass

        if next_status and previous_status != next_status.value:
            event_type = EventType.NODE_HEALTHY if next_status == NodeStatus.HEALTHY else EventType.NODE_DEGRADED
            await self._log_event(
                event_type=event_type,
                severity=EventSeverity.INFO if next_status == NodeStatus.HEALTHY else EventSeverity.WARNING,
                source=node_id,
                message=f"Node {node_id} status changed by heartbeat: {previous_status} -> {next_status.value}",
            )

        return self._to_response(updated) if updated else None

    def _normalize_legacy_heartbeat(self, heartbeat: NodeHeartbeatUpdate) -> NodeHeartbeatUpdate:
        """Discard the fixed latency emitted by pre-0.4 bootstrap agents."""
        if heartbeat.rtt_ms == 1 and heartbeat.agent_version in {"bash-0.2", "bash-0.3"}:
            return heartbeat.model_copy(update={"rtt_ms": None, "packet_loss_pct": None})
        return heartbeat

    async def get_metric_history(self, node_id: str, *, hours: int) -> Optional[NodeMetricHistoryResponse]:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            return None
        samples = await self.metric_repo.list_history(node_id, hours=hours) if self.metric_repo else []
        return NodeMetricHistoryResponse(
            node_id=node_id,
            hours=hours,
            sample_interval_seconds=60,
            tasks=[NodeProbeTaskResponse(**task) for task in KOMARI_PROBE_TASKS],
            samples=[self._metric_sample_response(sample) for sample in samples],
        )

    async def delete_node(self, node_id: str) -> bool:
        """Delete a node by node_id."""
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            return False

        deleted = await self.node_repo.delete_by_node_id(node_id)
        if deleted:
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.WARNING,
                source=node_id,
                message=f"Node {node_id} deleted",
            )
        return deleted


    async def resolve_node_id_by_token(self, access_token: str) -> Optional[str]:
        """Resolve a node_id from a Komari-style per-node token."""
        if not access_token:
            return None
        try:
            token_hash = self.credential_manager.token_hash(access_token)
        except NodeCredentialError:
            return None
        node = await self.node_repo.get_by_access_token_hash(token_hash)
        return node.node_id if node and self.credential_manager.verify(node, access_token) else None

    async def get_node_token(self, node_id: str) -> Optional[str]:
        """Existing bearer credentials are intentionally never re-disclosed."""
        node = await self.node_repo.get_by_node_id(node_id)
        return None if node is None else ""

    async def reset_node_token(self, node_id: str) -> Optional[str]:
        """Regenerate a node access token, Komari-style."""
        # Serialize credential rotation with direct node mutations.  Those
        # requests authenticate with a FOR UPDATE lock on this same row, so an
        # old credential can only commit before the rotation or be rejected
        # after it; it cannot resume the data plane after rotation commits.
        node = await self.node_repo.get_by_node_id_for_update(node_id)
        if not node:
            return None
        material = self.credential_manager.next_material(
            node_id,
            getattr(node, "access_token_version", 0),
        )
        updated = await self.node_repo.update_by_node_id(
            node_id,
            {
                "access_token_hash": material.token_hash,
                "access_token_prefix": material.token_prefix,
                "access_token_version": material.version,
                "access_token_revoked_at": None,
                "access_token_legacy_ciphertext": None,
            },
        )
        if updated:
            await invalidate_node_data_plane(
                self.node_repo.session,
                node_id,
                now=datetime.utcnow(),
                reason="node_token_rotated",
            )
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.WARNING,
                source=node_id,
                message=f"Node {node_id} access token regenerated",
            )
        return material.token if updated else None

    async def record_install_result(
        self,
        node_id: str,
        result: NodeInstallResult,
    ) -> Optional[NodeResponse]:
        """Persist the latest installer outcome separately from node health."""
        updated = await self.node_repo.update_by_node_id(
            node_id,
            {
                "last_install_status": result.status,
                "last_install_scheduler": result.scheduler,
                "last_install_message": result.message,
                "last_install_at": datetime.utcnow(),
            },
        )
        if not updated:
            return None
        detail = result.message or result.scheduler or "no detail"
        await self._log_event(
            event_type=EventType.NODE_STATUS_CHANGE,
            severity=EventSeverity.INFO if result.status == "success" else EventSeverity.ERROR,
            source=node_id,
            message=f"Node installer {result.status}: {detail}",
        )
        return self._to_response(updated)

    async def get_eligible_routing_nodes(self) -> List[NodeResponse]:
        """Get nodes eligible for traffic routing."""
        nodes = await self.node_repo.get_nodes_eligible_for_routing()
        return [self._to_response(n) for n in nodes]

    async def _log_event(self, event_type: EventType, severity: EventSeverity, source: str, message: str):
        """Log an event."""
        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        await self.event_repo.create(
            event_id=event_id,
            event_type=event_type,
            source=source,
            severity=severity.value,
            payload_json=message,
        )

    async def _generate_node_id(self, name: str) -> str:
        """Generate a stable-looking unique node id for draft/manual nodes."""
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not base:
            base = "node"

        candidate = f"{base}-{uuid.uuid4().hex[:6]}"
        while await self.node_repo.get_by_node_id(candidate):
            candidate = f"{base}-{uuid.uuid4().hex[:6]}"
        return candidate


    def _clean_public_ip(self, ip_address: Optional[str]) -> Optional[str]:
        """Return a public IP string suitable for storing on a node."""
        if not ip_address:
            return None
        value = ip_address.strip()
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError:
            return None
        if parsed.is_private or parsed.is_loopback or parsed.is_link_local or parsed.is_multicast or parsed.is_reserved:
            return None
        return value

    def _clean_region(self, region: Optional[str]) -> Optional[str]:
        """Normalize a country/region code from the agent."""
        if not region:
            return None
        value = re.sub(r"[^A-Za-z0-9_-]", "", region.strip()).upper()
        if not value or value == "--" or len(value) > 16:
            return None
        return value


    async def _detect_region_from_ip(self, ip_address: Optional[str]) -> Optional[str]:
        """Best-effort async country code detection for nodes that do not send region."""
        if not ip_address:
            return None
        if ip_address in _IP_REGION_CACHE:
            return _IP_REGION_CACHE[ip_address]
        url = f"https://ipapi.co/{ip_address}/country/"
        detected: Optional[str] = None
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.get(url)
                if response.status_code == 200:
                    detected = self._clean_region(response.text[:16].strip())
        except Exception:
            detected = None
        if len(_IP_REGION_CACHE) >= 512:
            _IP_REGION_CACHE.pop(next(iter(_IP_REGION_CACHE)))
        _IP_REGION_CACHE[ip_address] = detected
        return detected

    def _should_update_ip(self, current: Optional[str], incoming: Optional[str]) -> bool:
        """Only fill missing placeholder IPs from heartbeat metadata."""
        if not incoming:
            return False
        return not current or current in {"--", "0.0.0.0", "127.0.0.1"}

    def _should_update_region(self, current: Optional[str], incoming: Optional[str]) -> bool:
        """Only fill missing placeholder regions from heartbeat metadata."""
        if current and current != "--":
            return False
        return incoming is None or bool(incoming)

    def _status_from_heartbeat(
        self,
        heartbeat: NodeHeartbeatUpdate,
        previous_status: str,
    ) -> Optional[NodeStatus]:
        """Map heartbeat metrics to node status unless manually blocked."""
        if previous_status in {NodeStatus.DRAFT.value, NodeStatus.DISABLED.value, NodeStatus.DRAINING.value}:
            return None

        degraded = any([
            heartbeat.packet_loss_pct is not None and heartbeat.packet_loss_pct > settings.heartbeat.degraded_threshold_packet_loss,
            heartbeat.cpu_usage_pct is not None and heartbeat.cpu_usage_pct > settings.heartbeat.degraded_threshold_cpu,
            heartbeat.memory_usage_pct is not None and heartbeat.memory_usage_pct > settings.heartbeat.degraded_threshold_mem,
        ])
        return NodeStatus.DEGRADED if degraded else NodeStatus.HEALTHY

    def _status_value(self, status: NodeStatus | str) -> str:
        """Return plain string status for ORM rows stored as strings."""
        return status.value if isinstance(status, NodeStatus) else str(status)

    def _to_response(self, orm_node: NodeORM) -> NodeResponse:
        """Convert ORM to response schema."""
        return NodeResponse(
            id=orm_node.id,
            node_id=orm_node.node_id,
            name=orm_node.name,
            ip_address=orm_node.ip_address,
            region=orm_node.region,
            status=orm_node.status,
            remote_exec_enabled=orm_node.remote_exec_enabled,
            auto_update_enabled=orm_node.auto_update_enabled,
            desired_agent_version=orm_node.desired_agent_version,
            last_install_status=orm_node.last_install_status,
            last_install_scheduler=orm_node.last_install_scheduler,
            last_install_message=orm_node.last_install_message,
            last_install_at=orm_node.last_install_at,
            role=orm_node.role,
            roles=orm_node.roles,
            capabilities=orm_node.capabilities,
            priority=orm_node.priority,
            tags=orm_node.tags,
            last_heartbeat_at=orm_node.last_heartbeat_at,
            rtt_ms=orm_node.rtt_ms,
            packet_loss_pct=orm_node.packet_loss_pct,
            cpu_usage_pct=orm_node.cpu_usage_pct,
            memory_usage_pct=orm_node.memory_usage_pct,
            free_bandwidth_mbps=orm_node.free_bandwidth_mbps,
            cpu_cores=orm_node.cpu_cores,
            cpu_name=orm_node.cpu_name,
            memory_total_mb=orm_node.memory_total_mb,
            disk_total_gb=orm_node.disk_total_gb,
            disk_used_pct=orm_node.disk_used_pct,
            load1=orm_node.load1,
            load5=orm_node.load5,
            load15=orm_node.load15,
            uptime_seconds=orm_node.uptime_seconds,
            tcp_connections=orm_node.tcp_connections,
            udp_connections=orm_node.udp_connections,
            os_name=orm_node.os_name,
            kernel_version=orm_node.kernel_version,
            architecture=orm_node.architecture,
            virtualization=orm_node.virtualization,
            agent_version=orm_node.agent_version,
            created_at=orm_node.created_at,
            updated_at=orm_node.updated_at,
        )

    def _metric_sample_response(self, sample: NodeMetricSampleORM) -> NodeMetricSampleResponse:
        return NodeMetricSampleResponse(
            observed_at=sample.observed_at,
            rtt_ms=sample.rtt_ms,
            packet_loss_pct=sample.packet_loss_pct,
            cpu_usage_pct=sample.cpu_usage_pct,
            memory_usage_pct=sample.memory_usage_pct,
            disk_used_pct=sample.disk_used_pct,
            free_bandwidth_mbps=sample.free_bandwidth_mbps,
            load1=sample.load1,
            load5=sample.load5,
            load15=sample.load15,
            probe_results=self._decode_probe_results(sample.probe_results_json),
        )

    def _decode_probe_results(self, value: Optional[str]) -> dict[str, Optional[float]]:
        if not value:
            return {}
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        if not isinstance(decoded, dict):
            return {}
        return {
            str(key): float(item) if item is not None else None
            for key, item in decoded.items()
            if item is None or isinstance(item, (int, float))
        }
