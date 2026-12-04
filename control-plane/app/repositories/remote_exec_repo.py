"""Simplified repository for remote execution tasks (managed-onboarding shell stripped)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.base import BaseRepository


class RemoteExecRepository(BaseRepository[RemoteExecTaskORM]):
    MANAGED_LEGACY_RESULT_TIMEOUT_ERROR = "remote execution result timed out"

    def __init__(self, session: AsyncSession):
        super().__init__(RemoteExecTaskORM, session)

    async def get_by_task_id(self, task_id: str) -> Optional[RemoteExecTaskORM]:
        result = await self.session.execute(
            select(self.model).where(self.model.task_id == task_id)
        )
        return result.scalar_one_or_none()

    async def list_for_node(self, node_id: str, limit: int = 50) -> List[RemoteExecTaskORM]:
        result = await self.session.execute(
            select(self.model)
            .where(self.model.node_id == node_id)
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def claim_next(
        self,
        node_id: str,
        *,
        claim_token_hash: str,
        claim_expires_at: datetime,
        created_by: str | None = None,
    ) -> Optional[RemoteExecTaskORM]:
        conditions = [
            self.model.node_id == node_id,
            self.model.status == "queued",
        ]
        if created_by is not None:
            conditions.append(self.model.created_by == created_by)
        stmt = (
            select(self.model)
            .where(*conditions)
            .order_by(self.model.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        task = (await self.session.execute(stmt)).scalar_one_or_none()
        if not task:
            return None
        now = datetime.utcnow()
        claim_stmt = (
            update(self.model)
            .where(self.model.task_id == task.task_id, self.model.status == "queued")
            .values(
                status="running",
                started_at=now,
                updated_at=now,
                claim_token_hash=claim_token_hash,
                claim_expires_at=claim_expires_at,
            )
            .returning(self.model)
        )
        claimed = await self.session.execute(claim_stmt)
        await self.session.flush()
        return claimed.scalar_one_or_none()

    async def finish(
        self,
        task_id: str,
        values: dict,
        *,
        claim_token_hash: str | None,
        result_digest: str,
    ) -> Optional[RemoteExecTaskORM]:
        now = datetime.utcnow()
        values = {
            **values,
            "status": "finished",
            "finished_at": now,
            "updated_at": now,
            "result_digest": result_digest,
        }
        claim_condition = (
            self.model.claim_token_hash == claim_token_hash
            if claim_token_hash is not None
            else self.model.claim_token_hash.is_(None)
        )
        stmt = (
            update(self.model)
            .where(
                self.model.task_id == task_id,
                self.model.status == "running",
                claim_condition,
            )
            .values(**values)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def expire_stale_running(self, *, max_age_seconds: int) -> int:
        now = datetime.utcnow()
        cutoff = now - timedelta(seconds=max_age_seconds)
        stmt = (
            update(self.model)
            .where(self.model.status == "running", self.model.started_at < cutoff)
            .values(
                status="finished",
                exit_code=124,
                error=self.MANAGED_LEGACY_RESULT_TIMEOUT_ERROR,
                finished_at=now,
                updated_at=now,
            )
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return int(result.rowcount or 0)

    async def expire_overdue_running(self, *, grace_seconds: int = 30) -> int:
        now = datetime.utcnow()
        result = await self.session.execute(
            select(self.model).where(
                self.model.status == "running",
                self.model.started_at.is_not(None),
            )
        )
        overdue_ids = [
            task.id
            for task in result.scalars().all()
            if task.started_at + timedelta(seconds=task.timeout_seconds + grace_seconds) < now
        ]
        if not overdue_ids:
            return 0
        stmt = (
            update(self.model)
            .where(
                self.model.id.in_(overdue_ids),
                self.model.status == "running",
            )
            .values(
                status="finished",
                exit_code=124,
                error=self.MANAGED_LEGACY_RESULT_TIMEOUT_ERROR,
                finished_at=now,
                updated_at=now,
            )
        )
        expired = await self.session.execute(stmt)
        await self.session.flush()
        return int(expired.rowcount or 0)
