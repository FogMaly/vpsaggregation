"""
Node service for business logic related to VPS nodes.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import List, Optional

from app.core.enums import NodeStatus, NodeRole, NodeCapability, EventType, EventSeverity
from app.models.node import NodeORM, NodeCreate, NodeUpdate, NodeResponse, NodeHeartbeatUpdate
from app.repositories.node_repo import NodeRepository
from app.repositories.event_repo import EventRepository
from app.core.cache import CacheClient


class NodeService:
    """Service for node management."""

    def __init__(self, node_repo: NodeRepository, event_repo: EventRepository):
        self.node_repo = node_repo
        self.event_repo = event_repo

    async def register_node(self, node_data: NodeCreate) -> NodeResponse:
        """Register a new node."""
        existing = await self.node_repo.get_by_node_id(node_data.node_id)
        if existing:
            raise ValueError(f"Node {node_data.node_id} already exists")

        orm_node = await self.node_repo.create(
            node_id=node_data.node_id,
            name=node_data.name,
            ip_address=node_data.ip_address,
            region=node_data.region,
            role=node_data.role,
            priority=node_data.priority,
            tags=node_data.tags,
            status=NodeStatus.ENABLED,
        )

        await self._log_event(
            event_type=EventType.NODE_UP,
            severity=EventSeverity.INFO,
            source=node_data.node_id,
            message=f"Node {node_data.node_id} registered",
        )

        return self._to_response(orm_node)

    async def get_node(self, node_id: str) -> Optional[NodeResponse]:
        """Get node by ID."""
        node = await self.node_repo.get_by_node_id(node_id)
        return self._to_response(node) if node else None

    async def list_nodes(
        self,
        status: Optional[NodeStatus] = None,
        region: Optional[str] = None,
        limit: int = 100,
    ) -> List[NodeResponse]:
        """List nodes with filters."""
        filters = {}
        if status:
            filters["status"] = status
        if region:
            filters["region"] = region

        nodes = await self.node_repo.list(filters=filters, limit=limit, order_by="created_at", desc=True)
        return [self._to_response(n) for n in nodes]

    async def update_node(self, node_id: str, update_data: NodeUpdate) -> Optional[NodeResponse]:
        """Update node information."""
        values = update_data.model_dump(exclude_unset=True)
        if not values:
            return await self.get_node(node_id)

        updated = await self.node_repo.update_by_node_id(node_id, values)
        if updated:
            await self._log_event(
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.INFO,
                source=node_id,
                message=f"Node {node_id} updated: {values}",
            )
        return self._to_response(updated) if updated else None

    async def process_heartbeat(self, node_id: str, heartbeat: NodeHeartbeatUpdate) -> Optional[NodeResponse]:
        """Process node heartbeat and update status."""
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            raise ValueError(f"Node {node_id} not found")

        updated = await self.node_repo.update_heartbeat(
            node_id=node_id,
            rtt_ms=heartbeat.rtt_ms,
            packet_loss_pct=heartbeat.packet_loss_pct,
            cpu_usage_pct=heartbeat.cpu_usage_pct,
            memory_usage_pct=heartbeat.memory_usage_pct,
            free_bandwidth_mbps=heartbeat.free_bandwidth_mbps,
        )

        # Cache latest heartbeat for quick access
        if heartbeat.rtt_ms:
            await CacheClient.set_json(f"node:{node_id}:heartbeat", heartbeat.model_dump(), ttl_seconds=60)

        return self._to_response(updated) if updated else None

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

    def _to_response(self, orm_node: NodeORM) -> NodeResponse:
        """Convert ORM to response schema."""
        return NodeResponse(
            id=orm_node.id,
            node_id=orm_node.node_id,
            name=orm_node.name,
            ip_address=orm_node.ip_address,
            region=orm_node.region,
            status=orm_node.status,
            role=orm_node.role,
            priority=orm_node.priority,
            tags=orm_node.tags,
            last_heartbeat_at=orm_node.last_heartbeat_at,
            rtt_ms=orm_node.rtt_ms,
            packet_loss_pct=orm_node.packet_loss_pct,
            cpu_usage_pct=orm_node.cpu_usage_pct,
            memory_usage_pct=orm_node.memory_usage_pct,
            free_bandwidth_mbps=orm_node.free_bandwidth_mbps,
            created_at=orm_node.created_at,
            updated_at=orm_node.updated_at,
        )
