"""
Runtime repository for traffic routing operations.
"""
from __future__ import annotations

from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import RuntimeStatus
from app.models.runtime import RuntimeORM
from app.repositories.base import BaseRepository


class RuntimeRepository(BaseRepository[RuntimeORM]):
    """Repository for Runtime operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(RuntimeORM, session)

    async def get_by_runtime_id(self, runtime_id: str) -> Optional[RuntimeORM]:
        """Get runtime by its unique runtime_id."""
        return await self.get_by(runtime_id=runtime_id)

    async def list_by_source_node(self, source_node_id: str) -> List[RuntimeORM]:
        """List all runtimes originating from a source node."""
        return await self.list(filters={"source_node_id": source_node_id})

    async def list_by_target_node(self, target_node_id: str) -> List[RuntimeORM]:
        """List all runtimes targeting a node."""
        return await self.list(filters={"target_node_id": target_node_id})

    async def list_active(self) -> List[RuntimeORM]:
        """List active runtimes."""
        return await self.list(filters={"status": RuntimeStatus.ACTIVE})

    async def list_standby(self) -> List[RuntimeORM]:
        """List standby runtimes."""
        return await self.list(filters={"status": RuntimeStatus.STANDBY})

    async def update_status(
        self,
        runtime_id: str,
        status: RuntimeStatus,
    ) -> Optional[RuntimeORM]:
        """Update runtime status."""
        return await self.update_by_runtime_id(runtime_id, {"status": status})

    async def update_performance(
        self,
        runtime_id: str,
        latency_ms: Optional[float] = None,
        bandwidth_mbps: Optional[float] = None,
    ) -> Optional[RuntimeORM]:
        """Update performance metrics."""
        values = {}
        if latency_ms is not None:
            values["current_latency_ms"] = latency_ms
        if bandwidth_mbps is not None:
            values["current_bandwidth_mbps"] = bandwidth_mbps
        if values:
            return await self.update_by_runtime_id(runtime_id, values)
        return await self.get_by_runtime_id(runtime_id)

    async def update_by_runtime_id(
        self,
        runtime_id: str,
        values: dict,
    ) -> Optional[RuntimeORM]:
        """Update runtime by runtime_id."""
        stmt = (
            update(self.model)
            .where(self.model.runtime_id == runtime_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def get_or_create_runtime(
        self,
        runtime_id: str,
        name: str,
        source_node_id: str,
        target_node_id: str,
    ) -> RuntimeORM:
        """Get existing runtime or create new one."""
        existing = await self.get_by_runtime_id(runtime_id)
        if existing:
            return existing
        return await self.create(
            runtime_id=runtime_id,
            name=name,
            source_node_id=source_node_id,
            target_node_id=target_node_id,
        )
