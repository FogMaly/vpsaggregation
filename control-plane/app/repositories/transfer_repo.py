"""
Repositories for transfer requests, download plans, and reports.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.transfer import DownloadPlanORM, TransferChunkORM, TransferReportORM, TransferRequestORM
from app.repositories.base import BaseRepository


# A plan in one of these states can still deliver the request (``paused`` is
# handled separately: an administrator holds it regardless of expiry).
LIVE_PLAN_STATUSES = ("active", "running")


class TransferRequestRepository(BaseRepository[TransferRequestORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(TransferRequestORM, session)

    async def get_by_request_id(self, request_id: str) -> Optional[TransferRequestORM]:
        return await self.get_by(request_id=request_id)

    async def get_by_request_id_for_update(self, request_id: str) -> Optional[TransferRequestORM]:
        """Lock one request and re-read its committed state.

        Planning paths load requests before deciding; ``populate_existing``
        makes the locked read replace a stale identity-map copy, so a planner
        that waited on the lock sees the status another transaction committed.
        """
        stmt = (
            select(self.model)
            .where(self.model.request_id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_pending_unless_completed(self, request_id: str) -> Optional[TransferRequestORM]:
        """Return a request to the planner without regressing a finished one."""
        stmt = (
            update(self.model)
            .where(self.model.request_id == request_id, self.model.status != "completed")
            .values(status="pending", updated_at=datetime.utcnow())
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def list_orphaned_planned(
        self,
        content_hash: Optional[str] = None,
        limit: int = 100,
    ) -> List[TransferRequestORM]:
        """Planned requests whose every plan is finished, expired or abandoned.

        Without this, a plan that expires before its consumer reaches it leaves
        the request ``planned`` forever, because the planner only reads
        ``pending`` requests.
        """
        now = datetime.utcnow()
        live_plan = (
            select(DownloadPlanORM.id)
            .where(
                DownloadPlanORM.request_id == self.model.request_id,
                or_(
                    DownloadPlanORM.status == "paused",
                    and_(
                        DownloadPlanORM.status.in_(LIVE_PLAN_STATUSES),
                        or_(DownloadPlanORM.expires_at.is_(None), DownloadPlanORM.expires_at > now),
                    ),
                ),
            )
            .exists()
        )
        stmt = select(self.model).where(
            self.model.status == "planned",
            or_(self.model.expires_at.is_(None), self.model.expires_at > now),
            ~live_plan,
        )
        if content_hash:
            stmt = stmt.where(self.model.content_hash == content_hash)
        stmt = stmt.order_by(self.model.created_at.asc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_idempotency_key(
        self,
        consumer_id: str,
        idempotency_key: str,
    ) -> Optional[TransferRequestORM]:
        return await self.get_by(consumer_id=consumer_id, idempotency_key=idempotency_key)

    async def list_for_consumer(self, consumer_id: str, limit: int = 100) -> List[TransferRequestORM]:
        stmt = (
            select(self.model)
            .where(self.model.consumer_id == consumer_id)
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_recent(self, limit: int = 100) -> List[TransferRequestORM]:
        stmt = select(self.model).order_by(self.model.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_by_status(self) -> dict[str, int]:
        stmt = select(self.model.status, func.count()).group_by(self.model.status)
        result = await self.session.execute(stmt)
        return {status: int(count) for status, count in result.all()}

    async def list_pending_for_content(self, content_hash: str, limit: int = 100) -> List[TransferRequestORM]:
        now = datetime.utcnow()
        stmt = (
            select(self.model)
            .where(
                self.model.content_hash == content_hash,
                self.model.status == "pending",
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
            )
            .order_by(self.model.created_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_pending(self, limit: int = 100) -> List[TransferRequestORM]:
        now = datetime.utcnow()
        stmt = (
            select(self.model)
            .where(
                self.model.status == "pending",
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
            )
            .order_by(self.model.created_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_by_request_id(self, request_id: str, values: dict) -> Optional[TransferRequestORM]:
        stmt = (
            update(self.model)
            .where(self.model.request_id == request_id)
            .values(**values, updated_at=datetime.utcnow())
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()


class DownloadPlanRepository(BaseRepository[DownloadPlanORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(DownloadPlanORM, session)

    async def get_by_plan_id(self, plan_id: str) -> Optional[DownloadPlanORM]:
        return await self.get_by(plan_id=plan_id)

    async def get_by_plan_id_for_update(self, plan_id: str) -> Optional[DownloadPlanORM]:
        """Lock one plan for state transitions in the current transaction."""
        stmt = select(self.model).where(self.model.plan_id == plan_id).with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def retire_expired_for_request(self, request_id: str, *, now: datetime) -> int:
        """Mark plans that can never be claimed again as ``expired``.

        ``claim`` and the claimable listing both require ``expires_at > now``,
        so an expired active/running plan is dead; a running one past expiry
        also has no live lease left to renew.  Retiring them frees the request
        for a fresh plan without leaving two live plans behind.
        """
        stmt = (
            update(self.model)
            .where(
                self.model.request_id == request_id,
                self.model.status.in_(LIVE_PLAN_STATUSES),
                self.model.expires_at.is_not(None),
                self.model.expires_at <= now,
                or_(self.model.lease_expires_at.is_(None), self.model.lease_expires_at <= now),
            )
            .values(status="expired", claimed_by=None, lease_expires_at=None, updated_at=now)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return int(result.rowcount or 0)

    async def live_plan_for_request(self, request_id: str, *, now: datetime) -> Optional[DownloadPlanORM]:
        """Return the plan currently delivering a request, if any."""
        stmt = (
            select(self.model)
            .where(
                self.model.request_id == request_id,
                or_(
                    self.model.status == "paused",
                    and_(
                        self.model.status.in_(LIVE_PLAN_STATUSES),
                        or_(self.model.expires_at.is_(None), self.model.expires_at > now),
                    ),
                ),
            )
            .order_by(self.model.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_for_request(self, request_id: str, limit: int = 20) -> List[DownloadPlanORM]:
        stmt = (
            select(self.model)
            .where(self.model.request_id == request_id)
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_for_consumer(
        self,
        consumer_id: str,
        status: Optional[str] = None,
        limit: int = 100,
        worker_id: Optional[str] = None,
    ) -> List[DownloadPlanORM]:
        now = datetime.utcnow()
        stmt = select(self.model).where(self.model.consumer_id == consumer_id)
        if status == "claimable":
            owned_running = (
                and_(
                    self.model.status == "running",
                    self.model.claimed_by == worker_id,
                )
                if worker_id
                else False
            )
            stmt = stmt.where(
                or_(
                    and_(self.model.status == "active", self.model.claimed_by.is_(None)),
                    and_(
                        self.model.status == "running",
                        or_(self.model.lease_expires_at.is_(None), self.model.lease_expires_at <= now),
                    ),
                    owned_running,
                )
            )
        elif status:
            stmt = stmt.where(self.model.status == status)
        stmt = (
            stmt.where(or_(self.model.expires_at.is_(None), self.model.expires_at > now))
            .order_by(self.model.created_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_by_plan_id(self, plan_id: str, values: dict) -> Optional[DownloadPlanORM]:
        stmt = (
            update(self.model)
            .where(self.model.plan_id == plan_id)
            .values(**values, updated_at=datetime.utcnow())
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def claim(
        self,
        plan_id: str,
        *,
        worker_id: str,
        now: datetime,
        lease_expires_at: datetime,
        plan_expires_at: datetime,
        auth_tokens_json: str,
    ) -> Optional[DownloadPlanORM]:
        renewal = and_(
            self.model.status == "running",
            self.model.claimed_by == worker_id,
            self.model.lease_expires_at.is_not(None),
            self.model.lease_expires_at > now,
        )
        new_attempt = and_(
            self.model.attempt_count < self.model.max_attempts,
            or_(
                and_(self.model.status == "active", self.model.claimed_by.is_(None)),
                and_(
                    self.model.status == "running",
                    or_(self.model.lease_expires_at.is_(None), self.model.lease_expires_at <= now),
                ),
            ),
        )
        stmt = (
            update(self.model)
            .where(
                self.model.plan_id == plan_id,
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
                or_(renewal, new_attempt),
            )
            .values(
                status="running",
                claimed_by=worker_id,
                lease_expires_at=lease_expires_at,
                expires_at=plan_expires_at,
                auth_tokens_json=auth_tokens_json,
                started_at=func.coalesce(self.model.started_at, now),
                attempt_count=case(
                    (renewal, self.model.attempt_count),
                    else_=self.model.attempt_count + 1,
                ),
                updated_at=now,
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def fail_if_retry_budget_exhausted(
        self,
        plan_id: str,
        *,
        now: datetime,
    ) -> Optional[DownloadPlanORM]:
        """Atomically close an unleased plan that can no longer be claimed."""
        available = or_(
            and_(self.model.status == "active", self.model.claimed_by.is_(None)),
            and_(
                self.model.status == "running",
                or_(self.model.lease_expires_at.is_(None), self.model.lease_expires_at <= now),
            ),
        )
        stmt = (
            update(self.model)
            .where(
                self.model.plan_id == plan_id,
                self.model.attempt_count >= self.model.max_attempts,
                available,
            )
            .values(
                status="failed",
                claimed_by=None,
                lease_expires_at=None,
                updated_at=now,
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def list_recent(self, limit: int = 100) -> List[DownloadPlanORM]:
        stmt = select(self.model).order_by(self.model.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_by_status(self) -> dict[str, int]:
        stmt = select(self.model.status, func.count()).group_by(self.model.status)
        result = await self.session.execute(stmt)
        return {status: int(count) for status, count in result.all()}


class TransferChunkRepository(BaseRepository[TransferChunkORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(TransferChunkORM, session)

    async def get_by_chunk_id(self, chunk_id: str) -> Optional[TransferChunkORM]:
        return await self.get_by(chunk_id=chunk_id)

    async def list_for_plan(self, plan_id: str) -> List[TransferChunkORM]:
        stmt = (
            select(self.model)
            .where(self.model.plan_id == plan_id)
            .order_by(self.model.ordinal.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_progress(
        self,
        chunk_id: str,
        *,
        previous_bytes: int,
        values: dict,
    ) -> Optional[TransferChunkORM]:
        now = datetime.utcnow()
        stmt = (
            update(self.model)
            .where(
                self.model.chunk_id == chunk_id,
                self.model.bytes_completed == previous_bytes,
                self.model.status.notin_(["completed"]),
            )
            .values(**values, updated_at=now)
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def progress_for_plan(self, plan_id: str) -> tuple[int, int, int]:
        stmt = select(
            func.coalesce(func.sum(self.model.bytes_completed), 0),
            func.coalesce(func.sum(case((self.model.status == "completed", 1), else_=0)), 0),
            func.count(),
        ).where(self.model.plan_id == plan_id)
        result = await self.session.execute(stmt)
        transferred, completed, total = result.one()
        return int(transferred or 0), int(completed or 0), int(total or 0)

    async def mark_all_completed(self, plan_id: str, completed_at: datetime) -> None:
        await self.session.execute(
            update(self.model)
            .where(self.model.plan_id == plan_id)
            .values(
                status="completed",
                bytes_completed=self.model.length,
                completed_at=completed_at,
                updated_at=completed_at,
            )
        )
        await self.session.flush()


class TransferReportRepository(BaseRepository[TransferReportORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(TransferReportORM, session)

    async def list_for_plan(self, plan_id: str, limit: int = 100) -> List[TransferReportORM]:
        stmt = (
            select(self.model)
            .where(self.model.plan_id == plan_id)
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_for_consumer_with_plans(
        self,
        consumer_id: str,
        *,
        since: datetime,
        limit: int = 500,
    ) -> list[tuple[TransferReportORM, DownloadPlanORM]]:
        """Return bounded terminal evidence used to profile Provider links."""
        stmt = (
            select(self.model, DownloadPlanORM)
            .join(DownloadPlanORM, DownloadPlanORM.plan_id == self.model.plan_id)
            .where(
                self.model.participant_id == consumer_id,
                DownloadPlanORM.consumer_id == consumer_id,
                self.model.created_at >= since,
            )
            .order_by(self.model.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [(report, plan) for report, plan in result.all()]

    async def list_recent(self, limit: int = 100) -> List[TransferReportORM]:
        stmt = select(self.model).order_by(self.model.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def summary(self) -> dict:
        stmt = select(
            func.count(),
            func.coalesce(func.sum(self.model.bytes_transferred), 0),
            func.avg(self.model.avg_mbps),
            func.coalesce(func.sum(case((self.model.success.is_(True), 1), else_=0)), 0),
        )
        result = await self.session.execute(stmt)
        count, bytes_transferred, avg_mbps, success_count = result.one()
        report_count = int(count or 0)
        success_report_count = int(success_count or 0)
        return {
            "report_count": report_count,
            "success_report_count": success_report_count,
            "failed_report_count": max(0, report_count - success_report_count),
            "bytes_transferred": int(bytes_transferred or 0),
            "avg_mbps": float(avg_mbps) if avg_mbps is not None else None,
        }

    async def failures_by_error_code(self, limit: int = 10) -> list[tuple[str, int]]:
        stmt = (
            select(self.model.error_code, func.count())
            .where(self.model.success.is_(False))
            .group_by(self.model.error_code)
            .order_by(func.count().desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [(error_code or "unknown", int(count)) for error_code, count in result.all()]
