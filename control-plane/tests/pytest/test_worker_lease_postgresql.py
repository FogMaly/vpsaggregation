"""PostgreSQL evidence that session advisory leases do not swallow commits."""
from __future__ import annotations

import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import worker_lease


def _test_database_url() -> str:
    raw_url = os.environ.get("VPSAGG_TEST_DATABASE_URL", "").strip()
    if not raw_url:
        pytest.skip("set VPSAGG_TEST_DATABASE_URL to run worker lease PostgreSQL tests")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("VPSAGG_TEST_DATABASE_URL must target PostgreSQL")
    if "test" not in (url.database or "").lower():
        pytest.fail("VPSAGG_TEST_DATABASE_URL database name must contain 'test'")
    return url.set(drivername="postgresql+asyncpg").render_as_string(
        hide_password=False
    )


@pytest.mark.database
@pytest.mark.asyncio
async def test_leased_session_commit_is_visible_after_unlock() -> None:
    engine = create_async_engine(_test_database_url(), pool_size=4, max_overflow=0)
    table_name = f"worker_lease_probe_{uuid4().hex}"
    lease_name = f"worker-lease-persistence-{uuid4().hex}"
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f'CREATE TABLE "{table_name}" (value integer NOT NULL)')
            )

        with patch.object(worker_lease, "engine", engine):
            async with worker_lease.leased_session_factory(
                lease_name,
                require_distributed=True,
            ) as factory:
                assert factory is not None
                async with factory() as session:
                    await session.execute(
                        text(f'INSERT INTO "{table_name}" (value) VALUES (1)')
                    )
                    await session.commit()

                # A different connection cannot enter while the session-level
                # advisory lock is still held, even after the data commit.
                async with worker_lease.leased_session_factory(
                    lease_name,
                    require_distributed=True,
                ) as competing_factory:
                    assert competing_factory is None

            async with engine.connect() as connection:
                assert await connection.scalar(
                    text(f'SELECT count(*) FROM "{table_name}"')
                ) == 1

            # Explicit unlock returns the pooled connection without a stale
            # lease; the same key can be acquired immediately afterward.
            async with worker_lease.leased_session_factory(
                lease_name,
                require_distributed=True,
            ) as reacquired_factory:
                assert reacquired_factory is not None
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP TABLE IF EXISTS "{table_name}"'))
        await engine.dispose()
