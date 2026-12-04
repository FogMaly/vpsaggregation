"""Crash-safe PostgreSQL advisory leases for singleton background scans."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from app.core.db import async_session_factory, engine


SessionFactory = Callable[[], Any]


@asynccontextmanager
async def leased_session_factory(
    lease_name: str,
    *,
    require_distributed: bool,
) -> AsyncIterator[SessionFactory | None]:
    """Yield sessions pinned to one connection while an advisory lease is held.

    PostgreSQL session advisory locks survive the service's internal commits,
    which is essential for reconciliation workflows that checkpoint before
    and after Provider calls. The lock is explicitly released before the
    connection returns to the pool; on cleanup failure the connection is
    invalidated so a leaked lock cannot poison a pooled connection.

    Local SQLite remains useful for a single-process development instance. It
    deliberately refuses a distributed lease so multi-process deployments do
    not silently run duplicate singleton scans.
    """
    if not lease_name or len(lease_name) > 192:
        raise ValueError("worker lease name must be 1 to 192 characters")
    if engine.dialect.name != "postgresql":
        yield None if require_distributed else async_session_factory
        return

    connection: AsyncConnection
    async with engine.connect() as connection:
        acquired = bool(
            await connection.scalar(
                text(
                    "SELECT pg_try_advisory_lock("
                    "hashtextextended(:lease_name, 0))"
                ),
                {"lease_name": f"vpsaggregation:worker:{lease_name}"},
            )
        )
        if not acquired:
            yield None
            return

        # ``pg_try_advisory_lock`` starts an implicit SQLAlchemy transaction.
        # If a Session is bound while that transaction is still open, its
        # ``commit()`` only closes a nested/joined transaction; the outer
        # connection transaction remains and the cleanup rollback below
        # silently discards every worker mutation.  This is a session-level
        # advisory lock, so committing the acquisition transaction is safe and
        # deliberately leaves the lock held until the explicit unlock.
        if connection.in_transaction():
            await connection.commit()

        factory = async_sessionmaker(
            bind=connection,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        try:
            yield factory
        finally:
            try:
                # Recover from a failed worker transaction before issuing the
                # session-level unlock command.
                if connection.in_transaction():
                    await connection.rollback()
                unlocked = bool(
                    await connection.scalar(
                        text(
                            "SELECT pg_advisory_unlock("
                            "hashtextextended(:lease_name, 0))"
                        ),
                        {"lease_name": f"vpsaggregation:worker:{lease_name}"},
                    )
                )
                if not unlocked:
                    await connection.invalidate()
                elif connection.in_transaction():
                    await connection.rollback()
            except Exception:
                await connection.invalidate()
                raise
