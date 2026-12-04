"""Atomic persistence operations for active network probes."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.network_probe import (
    NetworkPathTransitionORM,
    NetworkProbeBudgetORM,
    NetworkProbeSampleORM,
    NetworkProbeTaskORM,
)


class NetworkProbeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def add(self, item) -> None:
        self.session.add(item)

    async def flush(self) -> None:
        await self.session.flush()

    async def lock_budget_window(self, source_node_id: str) -> None:
        """Serialize first-window creation across PostgreSQL API replicas."""
        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": f"vpsaggregation:network-probe-budget:{source_node_id}"},
            )

    async def lock_probe_submission(self, task_id: str) -> None:
        """Serialize result insertion for one task across PostgreSQL replicas."""
        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": f"vpsaggregation:network-probe-submit:{task_id}"},
            )

    async def task(self, task_id: str):
        return (
            await self.session.execute(
                select(NetworkProbeTaskORM).where(NetworkProbeTaskORM.task_id == task_id)
            )
        ).scalar_one_or_none()

    async def task_for_update(self, task_id: str):
        return (
            await self.session.execute(
                select(NetworkProbeTaskORM)
                .where(NetworkProbeTaskORM.task_id == task_id)
                .with_for_update()
            )
        ).scalar_one_or_none()

    async def task_by_idempotency(self, idempotency_key: str):
        return (
            await self.session.execute(
                select(NetworkProbeTaskORM).where(
                    NetworkProbeTaskORM.idempotency_key == idempotency_key
                )
            )
        ).scalar_one_or_none()

    async def active_budget(self, source_node_id: str, now: datetime):
        return (
            await self.session.execute(
                select(NetworkProbeBudgetORM)
                .where(
                    NetworkProbeBudgetORM.source_node_id == source_node_id,
                    NetworkProbeBudgetORM.window_started_at <= now,
                    NetworkProbeBudgetORM.window_ends_at > now,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()

    async def spend_budget(self, budget_id: str, cost: int, now: datetime) -> bool:
        result = await self.session.execute(
            update(NetworkProbeBudgetORM)
            .where(
                NetworkProbeBudgetORM.budget_id == budget_id,
                NetworkProbeBudgetORM.window_ends_at > now,
                NetworkProbeBudgetORM.used_cost + cost <= NetworkProbeBudgetORM.max_cost,
            )
            .values(
                used_cost=NetworkProbeBudgetORM.used_cost + cost,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def claim_candidate(self, source_node_id: str, now: datetime):
        return (
            await self.session.execute(
                select(NetworkProbeTaskORM)
                .where(
                    NetworkProbeTaskORM.source_node_id == source_node_id,
                    NetworkProbeTaskORM.expires_at > now,
                    NetworkProbeTaskORM.attempts < NetworkProbeTaskORM.max_attempts,
                    or_(
                        NetworkProbeTaskORM.state == "queued",
                        (
                            (NetworkProbeTaskORM.state == "claimed")
                            & (NetworkProbeTaskORM.claim_expires_at <= now)
                        ),
                    ),
                )
                .order_by(NetworkProbeTaskORM.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def claim_task(
        self,
        task_id: str,
        *,
        now: datetime,
        claim_expires_at: datetime,
        claim_token_hash: str,
    ) -> bool:
        result = await self.session.execute(
            update(NetworkProbeTaskORM)
            .where(
                NetworkProbeTaskORM.task_id == task_id,
                NetworkProbeTaskORM.expires_at > now,
                NetworkProbeTaskORM.attempts < NetworkProbeTaskORM.max_attempts,
                or_(
                    NetworkProbeTaskORM.state == "queued",
                    (
                        (NetworkProbeTaskORM.state == "claimed")
                        & (NetworkProbeTaskORM.claim_expires_at <= now)
                    ),
                ),
            )
            .values(
                state="claimed",
                claim_token_hash=claim_token_hash,
                claim_expires_at=claim_expires_at,
                claimed_at=now,
                attempts=NetworkProbeTaskORM.attempts + 1,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def expire_tasks(self, source_node_id: str, now: datetime) -> None:
        await self.session.execute(
            update(NetworkProbeTaskORM)
            .where(
                NetworkProbeTaskORM.source_node_id == source_node_id,
                NetworkProbeTaskORM.state.in_(("queued", "claimed")),
                NetworkProbeTaskORM.expires_at <= now,
            )
            .values(state="expired", claim_token_hash=None, claim_expires_at=None)
            .execution_options(synchronize_session=False)
        )

    async def invalidate_task(self, task_id: str, error_code: str) -> None:
        await self.session.execute(
            update(NetworkProbeTaskORM)
            .where(
                NetworkProbeTaskORM.task_id == task_id,
                NetworkProbeTaskORM.state.in_(("queued", "claimed")),
            )
            .values(
                state="expired",
                error_code=error_code,
                claim_token_hash=None,
                claim_expires_at=None,
            )
            .execution_options(synchronize_session=False)
        )

    async def sample_for_task(self, task_id: str):
        return (
            await self.session.execute(
                select(NetworkProbeSampleORM).where(NetworkProbeSampleORM.task_id == task_id)
            )
        ).scalar_one_or_none()

    async def latest_sample(self, source_node_id: str, target_node_id: str):
        return (
            await self.session.execute(
                select(NetworkProbeSampleORM)
                .where(
                    NetworkProbeSampleORM.source_node_id == source_node_id,
                    NetworkProbeSampleORM.target_node_id == target_node_id,
                )
                .order_by(NetworkProbeSampleORM.observed_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def samples(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        since: datetime | None,
        until: datetime | None,
        limit: int,
    ):
        stmt = (
            select(NetworkProbeSampleORM)
            .where(
                NetworkProbeSampleORM.source_node_id == source_node_id,
                NetworkProbeSampleORM.target_node_id == target_node_id,
            )
            .order_by(NetworkProbeSampleORM.observed_at.desc())
            .limit(limit)
        )
        if since is not None:
            stmt = stmt.where(NetworkProbeSampleORM.observed_at >= since)
        if until is not None:
            stmt = stmt.where(NetworkProbeSampleORM.observed_at <= until)
        return list((await self.session.execute(stmt)).scalars().all())

    async def transitions(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        since: datetime | None,
        until: datetime | None,
        limit: int,
    ):
        stmt = (
            select(NetworkPathTransitionORM)
            .where(
                NetworkPathTransitionORM.source_node_id == source_node_id,
                NetworkPathTransitionORM.target_node_id == target_node_id,
            )
            .order_by(NetworkPathTransitionORM.observed_at.desc(), NetworkPathTransitionORM.sequence.desc())
            .limit(limit)
        )
        if since is not None:
            stmt = stmt.where(NetworkPathTransitionORM.observed_at >= since)
        if until is not None:
            stmt = stmt.where(NetworkPathTransitionORM.observed_at <= until)
        return list((await self.session.execute(stmt)).scalars().all())
