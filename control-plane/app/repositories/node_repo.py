"""
Node repository for VPS node operations.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import NodeStatus
from app.models.node import NodeORM
from app.repositories.base import BaseRepository


class NodeRepository(BaseRepository[NodeORM]):
    """Repository for Node operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(NodeORM, session)

    async def get_by_node_id(self, node_id: str) -> Optional[NodeORM]:
        """Get node by its unique node_id."""
        return await self.get_by(node_id=node_id)

    async def list_by_status(self, status: NodeStatus) -> List[NodeORM]:
        """List nodes by status."""
        return await self.list(filters={"status": status})

    async def list_by_region(self, region: str) -> List[NodeORM]:
        """List nodes by region."""
        return await self.list(filters={"region": region})

    async def list_active(self) -> List[NodeORM]:
        """List active nodes."""
        return await self.list(
            filters={"status": NodeStatus.ACTIVE},
            order_by="priority",
            desc=True,
        )

    async def list_degraded(self) -> List[NodeORM]:
        """List degraded nodes."""
        return await self.list(filters={"status": NodeStatus.DEGRADED})

    async def update_heartbeat(
        self,
        node_id: str,
        rtt_ms: Optional[float] = None,
        packet_loss_pct: Optional[float] = None,
        cpu_usage_pct: Optional[float] = None,
        memory_usage_pct: Optional[float] = None,
        free_bandwidth_mbps: Optional[float] = None,
    ) -> Optional[NodeORM]:
        """Update heartbeat metrics for a node."""
        values = {
            "last_heartbeat_at": datetime.utcnow(),
        }
        if rtt_ms is not None:
            values["rtt_ms"] = rtt_ms
        if packet_loss_pct is not None:
            values["packet_loss_pct"] = packet_loss_pct
        if cpu_usage_pct is not None:
            values["cpu_usage_pct"] = cpu_usage_pct
        if memory_usage_pct is not None:
            values["memory_usage_pct"] = memory_usage_pct
        if free_bandwidth_mbps is not None:
            values["free_bandwidth_mbps"] = free_bandwidth_mbps

        stmt = (
            update(self.model)
            .where(self.model.node_id == node_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def update_status(
        self,
        node_id: str,
        status: NodeStatus,
    ) -> Optional[NodeORM]:
        """Update node status."""
        return await self.update_by_node_id(node_id, {"status": status})

    async def update_by_node_id(
        self,
        node_id: str,
        values: dict,
    ) -> Optional[NodeORM]:
        """Update node by node_id."""
        stmt = (
            update(self.model)
            .where(self.model.node_id == node_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def get_nodes_eligible_for_routing(self) -> List[NodeORM]:
        """Get nodes that are eligible for traffic routing (active or degraded)."""
        stmt = (
            select(self.model)
            .where(self.model.status.in_([NodeStatus.ACTIVE, NodeStatus.DEGRADED]))
            .order_by(self.model.priority.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
