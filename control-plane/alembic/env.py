"""Alembic environment for the async control-plane database."""
from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.db import Base
from app.core.database_transport import asyncpg_engine_configuration
from app import models  # noqa: F401


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def migration_database_url() -> str:
    url = os.environ.get("VPSAGG_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "VPSAGG_MIGRATION_DATABASE_URL is required; migrations never infer a target from .env"
        )
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=migration_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine_url, transport_options = asyncpg_engine_configuration(
        migration_database_url()
    )
    connectable = create_async_engine(
        engine_url,
        poolclass=pool.NullPool,
        **transport_options,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
