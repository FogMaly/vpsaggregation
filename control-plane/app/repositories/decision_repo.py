"""
Decision repository for routing decision operations.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import DecisionType
from app.models.decision import DecisionORM
from app.repositories.base import BaseRepository


class DecisionRepository(BaseRepository[DecisionORM]):
    """Repository for Decision operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(DecisionORM, session)

    async def get_by_decision_id(self, decision_id: str) -> Optional[DecisionORM]:
        """Get decision by its unique decision_id."""
        return await self.get_by(decision_id=decision_id)

    async def list_by_type(self, decision_type: DecisionType, limit: int = 50) -> List[DecisionORM]:
        """List decisions by type."""
        return await self.list(
            filters={"decision_type": decision_type},
            order_by="created_at",
            desc=True,
            limit=limit,
        )

    async def list_by_node(self, node_id: str, limit: int = 50) -> List[DecisionORM]:
        """List decisions involving a specific node."""
        stmt = (
            select(self.model)
            .where(
                (self.model.selected_node_id == node_id)
                | (self.model.previous_node_id == node_id)
            )
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_by_ingress_path(self, ingress_path: str, limit: int = 50) -> List[DecisionORM]:
        """List decisions for a specific ingress path."""
        return await self.list(
            filters={"ingress_path": ingress_path},
            order_by="created_at",
            desc=True,
            limit=limit,
        )

    async def get_latest_for_path(self, ingress_path: str) -> Optional[DecisionORM]:
        """Get the most recent decision for an ingress path."""
        decisions = await self.list_by_ingress_path(ingress_path, limit=1)
        return decisions[0] if decisions else None

    async def cleanup_expired(self) -> int:
        """Delete expired decisions."""
        stmt = delete(self.model).where(
            self.model.expires_at < datetime.utcnow()
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount
