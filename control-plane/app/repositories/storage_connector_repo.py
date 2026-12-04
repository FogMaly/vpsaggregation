"""Persistence operations for storage connector configuration and health."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.storage_connector import StorageConnectorORM
from app.repositories.base import BaseRepository


class StorageConnectorRepository(BaseRepository[StorageConnectorORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(StorageConnectorORM, session)

    async def get_by_connector_id(self, connector_id: str) -> Optional[StorageConnectorORM]:
        return await self.get_by(connector_id=connector_id)

    async def get_by_name(self, name: str) -> Optional[StorageConnectorORM]:
        return await self.get_by(name=name)

    async def list_connectors(
        self,
        *,
        kind: Optional[str] = None,
        enabled: Optional[bool] = None,
        status: Optional[str] = None,
        node_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StorageConnectorORM]:
        stmt = select(self.model)
        if kind is not None:
            stmt = stmt.where(self.model.kind == kind)
        if enabled is not None:
            stmt = stmt.where(self.model.enabled.is_(enabled))
        if status is not None:
            stmt = stmt.where(self.model.status == status)
        if node_id is not None:
            stmt = stmt.where(self.model.node_id == node_id)
        stmt = stmt.order_by(self.model.name.asc()).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_by_connector_id(
        self,
        connector_id: str,
        values: dict,
    ) -> Optional[StorageConnectorORM]:
        stmt = (
            update(self.model)
            .where(self.model.connector_id == connector_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def delete_by_connector_id(self, connector_id: str) -> bool:
        result = await self.session.execute(
            delete(self.model).where(self.model.connector_id == connector_id)
        )
        await self.session.flush()
        return result.rowcount > 0
