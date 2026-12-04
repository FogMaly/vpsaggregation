"""
Ingress repository for ingress configuration operations.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import select, update, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import IngressStatus
from app.models.ingress import IngressORM
from app.repositories.base import BaseRepository


class IngressRepository(BaseRepository[IngressORM]):
    """Repository for Ingress operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(IngressORM, session)

    async def get_by_ingress_id(self, ingress_id: str) -> Optional[IngressORM]:
        """Get ingress by its unique ingress_id."""
        return await self.get_by(ingress_id=ingress_id)

    async def get_by_path(self, path: str) -> Optional[IngressORM]:
        """Get ingress configuration for a specific path."""
        return await self.get_by(path=path)

    async def list_published(self) -> List[IngressORM]:
        """List published ingresses."""
        return await self.list(
            filters={"status": IngressStatus.PUBLISHED},
            order_by="priority",
            desc=True,
        )

    async def list_pending(self) -> List[IngressORM]:
        """List pending ingresses."""
        return await self.list(filters={"status": IngressStatus.PENDING})

    async def list_expired(self) -> List[IngressORM]:
        """List expired ingresses."""
        stmt = select(self.model).where(
            self.model.expires_at < datetime.utcnow()
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_status(
        self,
        ingress_id: str,
        status: IngressStatus,
    ) -> Optional[IngressORM]:
        """Update ingress status."""
        return await self.update_by_ingress_id(ingress_id, {"status": status})

    async def publish(
        self,
        ingress_id: str,
        target_node_id: str,
        ttl_seconds: int,
    ) -> Optional[IngressORM]:
        """Publish an ingress configuration."""
        expires_at = datetime.utcnow() + timedelta(seconds=ttl_seconds)
        return await self.update_by_ingress_id(
            ingress_id,
            {
                "status": IngressStatus.PUBLISHED,
                "target_node_id": target_node_id,
                "ttl_seconds": ttl_seconds,
                "expires_at": expires_at,
            },
        )

    async def update_by_ingress_id(
        self,
        ingress_id: str,
        values: dict,
    ) -> Optional[IngressORM]:
        """Update ingress by ingress_id."""
        stmt = (
            update(self.model)
            .where(self.model.ingress_id == ingress_id)
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def cleanup_expired(self) -> int:
        """Delete expired ingresses."""
        stmt = delete(self.model).where(
            self.model.expires_at < datetime.utcnow()
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount
