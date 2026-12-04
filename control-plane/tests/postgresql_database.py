"""Disposable migrated databases for tests that require fixed business IDs."""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.database_transport import asyncpg_engine_configuration


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]


async def _migrate_database(url: URL) -> None:
    # Alembic imports settings and the model registry. Do not inherit service
    # credentials or deployment settings into this fresh migration process.
    environment = {
        "PATH": os.defpath,
        "VPSAGG_DISABLE_ENV_FILES": "1",
        "CP_ENVIRONMENT": "test",
        "CP_DB_URL": url.render_as_string(hide_password=False),
        "VPSAGG_MIGRATION_DATABASE_URL": url.render_as_string(hide_password=False),
        "CP_API_SECRET_KEY": "isolated-postgresql-test-migration-secret-32-bytes",
        "CP_SECURITY_AUDIT_DESTINATIONS": "local",
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        cwd=CONTROL_PLANE_ROOT,
        env=environment,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        return_code = await asyncio.wait_for(process.wait(), timeout=120)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if return_code:
        raise RuntimeError("isolated PostgreSQL migration failed; output suppressed")


@asynccontextmanager
async def migrated_test_database(test_url: str):
    """Use the explicit test URL only as the connection for database creation.

    Fixed IDs and hard-coded public-schema audit triggers require a fresh
    database, not shared-table cleanup or a modified search_path. The test role
    must have CREATEDB. Never drop a database unless CREATE succeeded here.
    """
    try:
        url = make_url(test_url)
    except Exception:
        raise ValueError("an explicit PostgreSQL test URL is required") from None
    if url.get_backend_name() != "postgresql" or "test" not in (url.database or "").lower():
        raise ValueError("an explicit PostgreSQL database name containing 'test' is required")
    url = url.set(drivername="postgresql+asyncpg")
    admin_url, options = asyncpg_engine_configuration(url)
    admin = create_async_engine(
        admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool, **options
    )
    database_name = "vpsagg_terminalizer_test_" + uuid4().hex
    isolated_url = url.set(database=database_name)
    created = False
    engine: AsyncEngine | None = None
    try:
        try:
            async with admin.connect() as connection:
                await connection.execute(
                    text(f'CREATE DATABASE "{database_name}" TEMPLATE template0')
                )
                created = True
        except Exception:
            raise RuntimeError(
                "cannot create isolated PostgreSQL test database; test role requires CREATEDB"
            ) from None
        await _migrate_database(isolated_url)
        engine_url, engine_options = asyncpg_engine_configuration(isolated_url)
        engine = create_async_engine(
            engine_url, pool_size=5, max_overflow=0, **engine_options
        )
        yield engine
    finally:
        try:
            if engine is not None:
                await engine.dispose()
            if created:
                try:
                    async with admin.connect() as connection:
                        await connection.execute(text(f'DROP DATABASE "{database_name}"'))
                except Exception:
                    raise RuntimeError(
                        "could not remove fixture-owned PostgreSQL test database"
                    ) from None
        finally:
            await admin.dispose()
