"""
Repository for transfer scheduling strategy versions.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.strategy import TransferStrategyAuditORM, TransferStrategyORM
from app.repositories.base import BaseRepository


class TransferStrategyRepository(BaseRepository[TransferStrategyORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(TransferStrategyORM, session)

    async def next_version(self) -> int:
        result = await self.session.execute(select(func.max(self.model.version)))
        current = result.scalar_one_or_none() or 0
        return int(current) + 1

    async def get_by_strategy_id(self, strategy_id: str) -> Optional[TransferStrategyORM]:
        return await self.get_by(strategy_id=strategy_id)

    async def get_active(self) -> Optional[TransferStrategyORM]:
        stmt = select(self.model).where(self.model.is_active.is_(True)).order_by(self.model.activated_at.desc())
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def list_recent(self, limit: int = 50) -> list[TransferStrategyORM]:
        stmt = select(self.model).order_by(self.model.version.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def activate(self, strategy_id: str) -> Optional[TransferStrategyORM]:
        existing = await self.get_by_strategy_id(strategy_id)
        if not existing:
            return None
        await self.session.execute(update(self.model).where(self.model.is_active.is_(True)).values(is_active=False))
        stmt = (
            update(self.model)
            .where(self.model.strategy_id == strategy_id)
            .values(is_active=True, activated_at=datetime.utcnow())
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()


class TransferStrategyAuditRepository(BaseRepository[TransferStrategyAuditORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(TransferStrategyAuditORM, session)

    async def list_recent(self, limit: int = 50) -> list[TransferStrategyAuditORM]:
        stmt = select(self.model).order_by(self.model.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_latest_state_change(self) -> Optional[TransferStrategyAuditORM]:
        stmt = (
            select(self.model)
            .where(self.model.action.in_(["activate", "rollback"]))
            .order_by(self.model.created_at.desc(), self.model.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()
