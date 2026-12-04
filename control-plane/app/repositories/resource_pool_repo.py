"""Persistence operations for normalized resource pools and node capabilities."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.resource_pool import (
    NodeCapabilityORM,
    ResourcePoolMemberORM,
    ResourcePoolORM,
)
from app.repositories.base import BaseRepository


class ResourcePoolRepository(BaseRepository[ResourcePoolORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(ResourcePoolORM, session)

    async def get_by_pool_id(self, pool_id: str) -> Optional[ResourcePoolORM]:
        return await self.get_by(pool_id=pool_id)

    async def get_by_name(self, name: str) -> Optional[ResourcePoolORM]:
        return await self.get_by(name=name)

    async def list_pools(
        self,
        *,
        pool_type: Optional[str] = None,
        enabled: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ResourcePoolORM]:
        stmt = select(self.model)
        if pool_type is not None:
            stmt = stmt.where(self.model.pool_type == pool_type)
        if enabled is not None:
            stmt = stmt.where(self.model.enabled.is_(enabled))
        stmt = stmt.order_by(self.model.name.asc()).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_by_pool_id(self, pool_id: str, values: dict) -> Optional[ResourcePoolORM]:
        stmt = (
            update(self.model)
            .where(self.model.pool_id == pool_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def delete_by_pool_id(self, pool_id: str) -> bool:
        result = await self.session.execute(delete(self.model).where(self.model.pool_id == pool_id))
        await self.session.flush()
        return result.rowcount > 0


class ResourcePoolMemberRepository(BaseRepository[ResourcePoolMemberORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(ResourcePoolMemberORM, session)

    async def get_membership(self, pool_id: str, node_id: str) -> Optional[ResourcePoolMemberORM]:
        return await self.get_by(pool_id=pool_id, node_id=node_id)

    async def list_members(
        self,
        pool_id: str,
        *,
        enabled: Optional[bool] = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[ResourcePoolMemberORM]:
        stmt = select(self.model).where(self.model.pool_id == pool_id)
        if enabled is not None:
            stmt = stmt.where(self.model.enabled.is_(enabled))
        stmt = stmt.order_by(self.model.priority.desc(), self.model.node_id.asc()).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert(self, pool_id: str, node_id: str, values: dict) -> ResourcePoolMemberORM:
        await _lock_upsert_key(self.session, f"resource-pool-member:{pool_id}:{node_id}")
        existing = await self.get_membership(pool_id, node_id)
        now = datetime.utcnow()
        if existing is None:
            existing = self.model(
                pool_id=pool_id,
                node_id=node_id,
                created_at=now,
                updated_at=now,
                **values,
            )
            self.session.add(existing)
        else:
            for name, value in values.items():
                setattr(existing, name, value)
            existing.updated_at = now
        await self.session.flush()
        return existing

    async def remove(self, pool_id: str, node_id: str) -> bool:
        stmt = delete(self.model).where(
            self.model.pool_id == pool_id,
            self.model.node_id == node_id,
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount > 0


class NodeCapabilityRepository(BaseRepository[NodeCapabilityORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(NodeCapabilityORM, session)

    async def get_capability(
        self,
        node_id: str,
        capability_type: str,
        capability_key: str,
    ) -> Optional[NodeCapabilityORM]:
        return await self.get_by(
            node_id=node_id,
            capability_type=capability_type,
            capability_key=capability_key,
        )

    async def list_capabilities(
        self,
        node_id: str,
        *,
        capability_type: Optional[str] = None,
        enabled: Optional[bool] = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[NodeCapabilityORM]:
        stmt = select(self.model).where(self.model.node_id == node_id)
        if capability_type is not None:
            stmt = stmt.where(self.model.capability_type == capability_type)
        if enabled is not None:
            stmt = stmt.where(self.model.enabled.is_(enabled))
        stmt = (
            stmt.order_by(self.model.capability_type.asc(), self.model.capability_key.asc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert(
        self,
        node_id: str,
        capability_type: str,
        capability_key: str,
        values: dict,
    ) -> NodeCapabilityORM:
        await _lock_upsert_key(
            self.session,
            f"node-capability:{node_id}:{capability_type}:{capability_key}",
        )
        existing = await self.get_capability(node_id, capability_type, capability_key)
        now = datetime.utcnow()
        if existing is None:
            existing = self.model(
                node_id=node_id,
                capability_type=capability_type,
                capability_key=capability_key,
                created_at=now,
                updated_at=now,
                **values,
            )
            self.session.add(existing)
        else:
            for name, value in values.items():
                setattr(existing, name, value)
            existing.updated_at = now
        await self.session.flush()
        return existing

    async def remove(self, node_id: str, capability_type: str, capability_key: str) -> bool:
        stmt = delete(self.model).where(
            self.model.node_id == node_id,
            self.model.capability_type == capability_type,
            self.model.capability_key == capability_key,
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount > 0


async def _lock_upsert_key(session: AsyncSession, key: str) -> None:
    """Serialize absent-row upserts so ORM mutations remain auditable."""
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"vpsaggregation:{key}"},
    )
