"""
Event repository for audit and telemetry operations.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import select, delete, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import EventType
from app.models.event import EventORM
from app.repositories.base import BaseRepository


class EventRepository(BaseRepository[EventORM]):
    """Repository for Event operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(EventORM, session)

    async def get_by_event_id(self, event_id: str) -> Optional[EventORM]:
        """Get event by its unique event_id."""
        return await self.get_by(event_id=event_id)

    async def list_by_type(self, event_type: EventType, limit: int = 100) -> List[EventORM]:
        """List events by type."""
        return await self.list(
            filters={"event_type": event_type},
            order_by="created_at",
            desc=True,
            limit=limit,
        )

    async def list_by_source(self, source: str, limit: int = 100) -> List[EventORM]:
        """List events by source."""
        return await self.list(
            filters={"source": source},
            order_by="created_at",
            desc=True,
            limit=limit,
        )

    async def list_by_severity(self, severity: str, limit: int = 100) -> List[EventORM]:
        """List events by severity."""
        return await self.list(
            filters={"severity": severity},
            order_by="created_at",
            desc=True,
            limit=limit,
        )

    async def list_recent(self, hours: int = 24, limit: int = 100) -> List[EventORM]:
        """List recent events within the last N hours."""
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        stmt = (
            select(self.model)
            .where(self.model.created_at >= cutoff)
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_by_type(self, event_type: EventType, hours: int = 24) -> int:
        """Count events of a specific type in the last N hours."""
        cutoff = datetime.utcnow() - timedelta(hours=hours)
        stmt = (
            select(func.count())
            .select_from(self.model)
            .where(self.model.event_type == event_type)
            .where(self.model.created_at >= cutoff)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def cleanup_old(self, retention_days: int = 90) -> int:
        """Delete events older than retention period."""
        cutoff = datetime.utcnow() - timedelta(days=retention_days)
        stmt = delete(self.model).where(self.model.created_at < cutoff)
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount
