"""
Node repository for VPS node operations.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Iterable, List, Optional

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import NodeStatus
from app.models.node import NodeMetricSampleORM, NodeORM
from app.repositories.base import BaseRepository


class NodeRepository(BaseRepository[NodeORM]):
    """Repository for Node operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(NodeORM, session)

    async def get_by_node_id(self, node_id: str) -> Optional[NodeORM]:
        """Get node by its unique node_id."""
        return await self.get_by(node_id=node_id)

    async def get_many(self, node_ids: Iterable[str]) -> dict[str, NodeORM]:
        """Load a candidate batch by node_id, omitting nodes that do not exist."""
        values = tuple(dict.fromkeys(node_id for node_id in node_ids if node_id))
        if not values:
            return {}
        result = await self.session.execute(
            select(self.model).where(self.model.node_id.in_(values))
        )
        return {node.node_id: node for node in result.scalars().all()}

    async def get_by_node_id_for_update(self, node_id: str) -> Optional[NodeORM]:
        """Lock one node credential/lifecycle row for an in-flight mutation."""
        result = await self.session.execute(
            select(self.model)
            .where(self.model.node_id == node_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_access_token_hash(self, access_token_hash: str) -> Optional[NodeORM]:
        """Resolve a keyed digest; raw node credentials never reach a SQL query."""
        return await self.get_by(access_token_hash=access_token_hash)

    async def get_by_access_token_hash_for_update(
        self,
        access_token_hash: str,
    ) -> Optional[NodeORM]:
        """Authenticate and pin the credential version until request commit."""
        result = await self.session.execute(
            select(self.model)
            .where(self.model.access_token_hash == access_token_hash)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_ip_address(self, ip_address: str) -> Optional[NodeORM]:
        """Get node by stored IP address."""
        return await self.get_by(ip_address=ip_address)

    async def get_by_name(self, name: str) -> Optional[NodeORM]:
        """Get node by display name."""
        return await self.get_by(name=name)

    async def get_by_agent_alias(self, agent_node_id: str) -> Optional[NodeORM]:
        """Resolve a Komari agent ID to the imported canonical node record."""
        match = re.fullmatch(r"komari-([0-9a-fA-F]{8})", agent_node_id)
        if not match:
            return None

        uuid_prefix = match.group(1).lower()
        stmt = (
            select(self.model)
            .where(self.model.tags.ilike(f"%komari_uuid={uuid_prefix}%"))
            .limit(2)
        )
        result = await self.session.execute(stmt)
        nodes = list(result.scalars().all())
        return nodes[0] if len(nodes) == 1 else None

    async def list_by_status(self, status: NodeStatus) -> List[NodeORM]:
        """List nodes by status."""
        return await self.list(filters={"status": status})

    async def list_by_region(self, region: str) -> List[NodeORM]:
        """List nodes by region."""
        return await self.list(filters={"region": region})

    async def list_provider_nodes(self, limit: int = 500, offset: int = 0) -> List[NodeORM]:
        """List nodes that advertise provider capability or role."""
        provider_pattern = "%provider%"
        stmt = (
            select(self.model)
            .where(
                or_(
                    self.model.role == "provider",
                    self.model.roles.ilike(provider_pattern),
                    self.model.capabilities.ilike(provider_pattern),
                    self.model.capabilities.ilike("%http_range%"),
                )
            )
            .order_by(self.model.updated_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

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
        ip_address: Optional[str] = None,
        region: Optional[str] = None,
        cpu_cores: Optional[int] = None,
        cpu_name: Optional[str] = None,
        memory_total_mb: Optional[int] = None,
        disk_total_gb: Optional[float] = None,
        disk_used_pct: Optional[float] = None,
        load1: Optional[float] = None,
        load5: Optional[float] = None,
        load15: Optional[float] = None,
        uptime_seconds: Optional[int] = None,
        tcp_connections: Optional[int] = None,
        udp_connections: Optional[int] = None,
        os_name: Optional[str] = None,
        kernel_version: Optional[str] = None,
        architecture: Optional[str] = None,
        virtualization: Optional[str] = None,
        agent_version: Optional[str] = None,
        roles: Optional[str] = None,
        capabilities: Optional[str] = None,
        status: Optional[NodeStatus] = None,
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
        if ip_address:
            values["ip_address"] = ip_address
        if region and region != "--":
            values["region"] = region.upper()
        if cpu_cores is not None:
            values["cpu_cores"] = cpu_cores
        if cpu_name is not None:
            values["cpu_name"] = cpu_name
        if memory_total_mb is not None:
            values["memory_total_mb"] = memory_total_mb
        if disk_total_gb is not None:
            values["disk_total_gb"] = disk_total_gb
        if disk_used_pct is not None:
            values["disk_used_pct"] = disk_used_pct
        if load1 is not None:
            values["load1"] = load1
        if load5 is not None:
            values["load5"] = load5
        if load15 is not None:
            values["load15"] = load15
        if uptime_seconds is not None:
            values["uptime_seconds"] = uptime_seconds
        if tcp_connections is not None:
            values["tcp_connections"] = tcp_connections
        if udp_connections is not None:
            values["udp_connections"] = udp_connections
        if os_name is not None:
            values["os_name"] = os_name
        if kernel_version is not None:
            values["kernel_version"] = kernel_version
        if architecture is not None:
            values["architecture"] = architecture
        if virtualization is not None:
            values["virtualization"] = virtualization
        if agent_version is not None:
            values["agent_version"] = agent_version
        if roles is not None:
            values["roles"] = roles
        if capabilities is not None:
            values["capabilities"] = capabilities
        if status is not None:
            values["status"] = status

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

    async def delete_by_node_id(self, node_id: str) -> bool:
        """Delete node by node_id."""
        stmt = delete(self.model).where(self.model.node_id == node_id)
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount > 0

    async def get_nodes_eligible_for_routing(self) -> List[NodeORM]:
        """Get nodes that are eligible for traffic routing."""
        stmt = (
            select(self.model)
            .where(self.model.status.in_([
                NodeStatus.HEALTHY,
                NodeStatus.DEGRADED,
                NodeStatus.ENABLED,
            ]))
            .order_by(self.model.priority.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class NodeMetricSampleRepository(BaseRepository[NodeMetricSampleORM]):
    """Time-series samples captured from node heartbeats."""

    def __init__(self, session: AsyncSession):
        super().__init__(NodeMetricSampleORM, session)

    async def latest_for_node(self, node_id: str) -> Optional[NodeMetricSampleORM]:
        stmt = (
            select(self.model)
            .where(self.model.node_id == node_id)
            .order_by(self.model.observed_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def record(self, node_id: str, values: dict, *, minimum_interval_seconds: int = 60) -> Optional[NodeMetricSampleORM]:
        latest = await self.latest_for_node(node_id)
        now = datetime.utcnow()
        if latest and (now - latest.observed_at).total_seconds() < minimum_interval_seconds:
            return None
        return await self.create(node_id=node_id, observed_at=now, **values)

    async def cleanup_old(self, retention_days: int = 30) -> int:
        cutoff = datetime.utcnow() - timedelta(days=max(retention_days, 1))
        result = await self.session.execute(
            delete(self.model).where(self.model.observed_at < cutoff)
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    async def list_history(self, node_id: str, *, hours: int, limit: int = 4000) -> list[NodeMetricSampleORM]:
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        stmt = (
            select(self.model)
            .where(self.model.node_id == node_id, self.model.observed_at >= cutoff)
            .order_by(self.model.observed_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
