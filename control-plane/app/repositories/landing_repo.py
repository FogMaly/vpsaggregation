"""Persistence for verified full-file deliveries (入库确认)."""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.landing import FileLandingORM
from app.repositories.base import BaseRepository


class FileLandingRepository(BaseRepository[FileLandingORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(FileLandingORM, session)

    async def get_by_plan_id(self, plan_id: str) -> Optional[FileLandingORM]:
        return await self.get_by(plan_id=plan_id)

    async def list_for_content(self, content_hash: str, limit: int = 50) -> list[FileLandingORM]:
        stmt = (
            select(FileLandingORM)
            .where(FileLandingORM.content_hash == content_hash)
            .order_by(FileLandingORM.landed_at.desc(), FileLandingORM.id.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def latest_storage_landings(self, content_hashes: Iterable[str]) -> dict[str, FileLandingORM]:
        """Newest landing on a storage node for each content hash."""
        hashes = sorted({value for value in content_hashes if value})
        if not hashes:
            return {}
        stmt = (
            select(FileLandingORM)
            .where(FileLandingORM.content_hash.in_(hashes), FileLandingORM.storage_node.is_(True))
            .order_by(FileLandingORM.landed_at.desc(), FileLandingORM.id.desc())
        )
        latest: dict[str, FileLandingORM] = {}
        for row in (await self.session.execute(stmt)).scalars().all():
            latest.setdefault(row.content_hash, row)
        return latest
