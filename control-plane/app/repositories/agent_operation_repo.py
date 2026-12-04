"""Persistence for external Agent intent operations."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_operation import AgentIntentBudgetORM, AgentOperationORM


class AgentOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_id(self, operation_id: str):
        return (
            await self.session.execute(
                select(AgentOperationORM).where(
                    AgentOperationORM.operation_id == operation_id
                )
            )
        ).scalar_one_or_none()

    async def by_idempotency(self, agent_id: str, idempotency_key: str):
        return (
            await self.session.execute(
                select(AgentOperationORM).where(
                    AgentOperationORM.agent_id == agent_id,
                    AgentOperationORM.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()

    async def list(self, *, state: str | None = None, limit: int = 100):
        stmt = select(AgentOperationORM).order_by(AgentOperationORM.requested_at.desc()).limit(limit)
        if state:
            stmt = stmt.where(AgentOperationORM.state == state)
        return list((await self.session.execute(stmt)).scalars().all())

    async def consume_intent_budget(
        self,
        agent_id: str,
        window_start: datetime,
        *,
        limit: int,
        now: datetime,
    ) -> bool:
        """Atomically reserve one hourly intent across all API replicas."""
        table = AgentIntentBudgetORM.__table__
        values = {
            "agent_id": agent_id,
            "window_start": window_start,
            "used": 1,
            "updated_at": now,
        }
        dialect = self.session.get_bind().dialect.name
        if dialect == "postgresql":
            statement = postgresql_insert(table).values(**values)
        elif dialect == "sqlite":
            statement = sqlite_insert(table).values(**values)
        else:
            raise RuntimeError("atomic Agent intent budgets require PostgreSQL or SQLite")
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.agent_id, table.c.window_start],
            set_={"used": table.c.used + 1, "updated_at": now},
            where=table.c.used < limit,
        ).returning(table.c.used)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    async def claim_pending(
        self,
        operation_id: str,
        *,
        state: str,
        actor: str,
        approved_at: datetime | None = None,
        completed_at: datetime | None = None,
    ) -> bool:
        """Atomically transition a pending operation so it cannot be approved twice."""
        values = {
            "state": state,
            "approved_by": actor,
            "approved_at": approved_at,
            "completed_at": completed_at,
        }
        result = await self.session.execute(
            update(AgentOperationORM)
            .where(
                AgentOperationORM.operation_id == operation_id,
                AgentOperationORM.state == "pending",
            )
            .values(**values)
        )
        await self.session.flush()
        return result.rowcount == 1

    def add(self, operation: AgentOperationORM) -> None:
        self.session.add(operation)

    async def flush(self) -> None:
        await self.session.flush()
