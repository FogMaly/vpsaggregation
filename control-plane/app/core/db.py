"""
Database connection management using SQLAlchemy 2.0 async.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings
from app.core.database_transport import asyncpg_engine_configuration
from app.core.release import SCHEMA_REVISION


EXPECTED_SCHEMA_REVISIONS = frozenset({SCHEMA_REVISION})
AUTO_CREATE_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing"})
LEGACY_COMPATIBILITY_INDEXES = (
    "idx_provider_inventory_reputation_score",
    "idx_provider_reputation_provider_id",
    "idx_provider_reputation_score",
    "idx_transfer_strategies_active",
    "idx_transfer_strategies_strategy_id",
    "idx_transfer_strategies_version",
    "idx_transfer_strategy_audit_action",
    "idx_transfer_strategy_audit_audit_id",
    "idx_transfer_strategy_audit_previous",
    "idx_transfer_strategy_audit_strategy_id",
)
logger = logging.getLogger(__name__)

_engine_url, _transport_options = asyncpg_engine_configuration(settings.database.url)
_pool_options = (
    {}
    if _engine_url.drivername.startswith("sqlite")
    else {
        "pool_size": settings.database.pool_size,
        "max_overflow": settings.database.max_overflow,
    }
)
engine = create_async_engine(
    _engine_url,
    echo=settings.debug,
    **_pool_options,
    **_transport_options,
)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


async def commit_with_mutation_audit(
    session: AsyncSession,
    *,
    include_unbound: bool = True,
) -> None:
    """Commit one SQLAlchemy transaction (enterprise audit chain stripped)."""
    await session.commit()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            try:
                await session.rollback()
            except Exception:
                logger.exception("database rollback failed while preserving request error")
            raise


@asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    """Create/backfill prototype tables for explicitly enabled local environments."""
    # Import ORM models so they are registered on Base.metadata before create_all.
    from app import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _ensure_node_credential_columns(conn)
        await _ensure_node_capability_columns(conn)
        await _ensure_provider_inventory_columns(conn)
        await _ensure_transfer_strategy_table(conn)
        await _ensure_transfer_strategy_audit_table(conn)
        await _remove_legacy_compatibility_indexes(conn)


async def _ensure_node_credential_columns(conn) -> None:
    """Securely upgrade node tokens for explicitly local compatibility databases."""
    dialect = conn.dialect.name
    definitions = {
        "access_token_hash": "VARCHAR(64)",
        "access_token_prefix": "VARCHAR(16)",
        "access_token_version": "INTEGER NOT NULL DEFAULT 0",
        "access_token_revoked_at": "TIMESTAMP",
        "access_token_legacy_ciphertext": "TEXT",
    }
    if dialect == "postgresql":
        for column, column_type in definitions.items():
            await conn.execute(text(f"ALTER TABLE nodes ADD COLUMN IF NOT EXISTS {column} {column_type}"))
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_nodes_access_token_hash "
                "ON nodes(access_token_hash) WHERE access_token_hash IS NOT NULL"
            )
        )
    elif dialect == "sqlite":
        columns = await conn.execute(text("PRAGMA table_info(nodes)"))
        existing = {row[1] for row in columns}
        for column, column_type in definitions.items():
            if column not in existing:
                await conn.execute(text(f"ALTER TABLE nodes ADD COLUMN {column} {column_type}"))
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_nodes_access_token_hash "
                "ON nodes(access_token_hash) WHERE access_token_hash IS NOT NULL"
            )
        )
    else:
        return

    columns = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'nodes'"
        )
    ) if dialect == "postgresql" else await conn.execute(text("PRAGMA table_info(nodes)"))
    names = {row[0] for row in columns} if dialect == "postgresql" else {row[1] for row in columns}
    if "access_token" not in names:
        return

    from app.core.node_credentials import NodeCredentialManager

    manager = NodeCredentialManager()
    rows = await conn.execute(
        text(
            "SELECT id, access_token FROM nodes "
            "WHERE access_token IS NOT NULL AND access_token <> '' AND access_token_hash IS NULL"
        )
    )
    for row in rows:
        protected = manager.protect_legacy(str(row[1]))
        await conn.execute(
            text(
                "UPDATE nodes SET access_token_hash=:token_hash, "
                "access_token_prefix=:token_prefix, access_token_version=0, "
                "access_token_legacy_ciphertext=:ciphertext, access_token='' WHERE id=:id"
            ),
            {
                "token_hash": protected.token_hash,
                "token_prefix": protected.token_prefix,
                "ciphertext": protected.legacy_ciphertext,
                "id": row[0],
            },
        )


NODE_CAPABILITY_COLUMNS = {
    "remote_exec_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
    "auto_update_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
    "desired_agent_version": "VARCHAR(32)",
    "last_install_status": "VARCHAR(16)",
    "last_install_scheduler": "VARCHAR(32)",
    "last_install_message": "TEXT",
    "last_install_at": "TIMESTAMP",
    "cpu_cores": "INTEGER",
    "cpu_name": "VARCHAR(128)",
    "memory_total_mb": "INTEGER",
    "disk_total_gb": "FLOAT",
    "disk_used_pct": "FLOAT",
    "load1": "FLOAT",
    "load5": "FLOAT",
    "load15": "FLOAT",
    "uptime_seconds": "INTEGER",
    "tcp_connections": "INTEGER",
    "udp_connections": "INTEGER",
    "os_name": "VARCHAR(128)",
    "kernel_version": "VARCHAR(128)",
    "architecture": "VARCHAR(32)",
    "virtualization": "VARCHAR(64)",
    "agent_version": "VARCHAR(32)",
    "roles": "TEXT",
    "capabilities": "TEXT",
}


PROVIDER_INVENTORY_COLUMNS = {
    "failure_count": "INTEGER NOT NULL DEFAULT 0",
    "success_count": "INTEGER NOT NULL DEFAULT 0",
    "reputation_score": "FLOAT NOT NULL DEFAULT 1",
    "last_failure_at": "TIMESTAMP",
    "last_success_at": "TIMESTAMP",
    "cooldown_until": "TIMESTAMP",
    "unavailable_reason": "VARCHAR(64)",
    "unavailable_at": "TIMESTAMP",
    "declared_sequence": "BIGINT",
    "declared_release_sha256": "VARCHAR(64)",
    "declared_process_id": "INTEGER",
    "declared_process_started_at_unix": "BIGINT",
}


async def _ensure_node_capability_columns(conn) -> None:
    """Backfill optional Komari-style node capability columns."""
    dialect = conn.dialect.name
    if dialect == "postgresql":
        for column, column_type in NODE_CAPABILITY_COLUMNS.items():
            await conn.execute(text(f"ALTER TABLE nodes ADD COLUMN IF NOT EXISTS {column} {column_type}"))
        return

    if dialect == "sqlite":
        columns = await conn.execute(text("PRAGMA table_info(nodes)"))
        existing = {row[1] for row in columns}
        for column, column_type in NODE_CAPABILITY_COLUMNS.items():
            if column not in existing:
                await conn.execute(text(f"ALTER TABLE nodes ADD COLUMN {column} {column_type}"))


async def _ensure_provider_inventory_columns(conn) -> None:
    """Backfill provider inventory failure/cooldown/reputation columns."""
    dialect = conn.dialect.name
    if dialect == "postgresql":
        for column, column_type in PROVIDER_INVENTORY_COLUMNS.items():
            await conn.execute(text(f"ALTER TABLE provider_inventory ADD COLUMN IF NOT EXISTS {column} {column_type}"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_provider_inventory_reputation_score ON provider_inventory(reputation_score)"))
        await _ensure_provider_reputation_table(conn)
        return

    if dialect == "sqlite":
        tables = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name='provider_inventory'"))
        if not tables.first():
            return
        columns = await conn.execute(text("PRAGMA table_info(provider_inventory)"))
        existing = {row[1] for row in columns}
        for column, column_type in PROVIDER_INVENTORY_COLUMNS.items():
            if column not in existing:
                await conn.execute(text(f"ALTER TABLE provider_inventory ADD COLUMN {column} {column_type}"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_provider_inventory_reputation_score ON provider_inventory(reputation_score)"))
        await _ensure_provider_reputation_table(conn)


async def _ensure_provider_reputation_table(conn) -> None:
    """Create the provider-level reputation profile table for lightweight installs."""
    dialect = conn.dialect.name
    id_type = "BIGSERIAL PRIMARY KEY" if dialect == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    timestamp_type = "TIMESTAMPTZ" if dialect == "postgresql" else "TIMESTAMP"
    now_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"
    await conn.execute(text(f"""
        CREATE TABLE IF NOT EXISTS provider_reputation (
            id {id_type},
            provider_id VARCHAR(64) UNIQUE NOT NULL,
            success_count INTEGER NOT NULL DEFAULT 0,
            failure_count INTEGER NOT NULL DEFAULT 0,
            reputation_score FLOAT NOT NULL DEFAULT 1,
            last_success_at {timestamp_type},
            last_failure_at {timestamp_type},
            created_at {timestamp_type} NOT NULL DEFAULT {now_expr},
            updated_at {timestamp_type} NOT NULL DEFAULT {now_expr}
        )
    """))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_provider_reputation_provider_id ON provider_reputation(provider_id)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_provider_reputation_reputation_score ON provider_reputation(reputation_score)"))


async def _ensure_transfer_strategy_table(conn) -> None:
    """Create transfer strategy version table for lightweight installs."""
    dialect = conn.dialect.name
    id_type = "BIGSERIAL PRIMARY KEY" if dialect == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    timestamp_type = "TIMESTAMPTZ" if dialect == "postgresql" else "TIMESTAMP"
    now_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"
    bool_type = "BOOLEAN" if dialect == "postgresql" else "BOOLEAN"
    bool_false = "FALSE" if dialect == "postgresql" else "0"
    await conn.execute(text(f"""
        CREATE TABLE IF NOT EXISTS transfer_strategies (
            id {id_type},
            strategy_id VARCHAR(64) UNIQUE NOT NULL,
            name VARCHAR(128) NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            is_active {bool_type} NOT NULL DEFAULT {bool_false},
            weight_health FLOAT NOT NULL DEFAULT 1,
            weight_bandwidth FLOAT NOT NULL DEFAULT 1,
            weight_latency FLOAT NOT NULL DEFAULT 1,
            weight_load FLOAT NOT NULL DEFAULT 1,
            weight_reputation FLOAT NOT NULL DEFAULT 1,
            weight_priority FLOAT NOT NULL DEFAULT 1,
            source_json TEXT,
            notes TEXT,
            created_by VARCHAR(64) NOT NULL DEFAULT 'system',
            created_at {timestamp_type} NOT NULL DEFAULT {now_expr},
            activated_at {timestamp_type}
        )
    """))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_transfer_strategies_strategy_id ON transfer_strategies(strategy_id)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_transfer_strategies_is_active ON transfer_strategies(is_active)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_transfer_strategies_version ON transfer_strategies(version)"))


async def _ensure_transfer_strategy_audit_table(conn) -> None:
    """Create transfer strategy audit table for lightweight installs."""
    dialect = conn.dialect.name
    id_type = "BIGSERIAL PRIMARY KEY" if dialect == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    timestamp_type = "TIMESTAMPTZ" if dialect == "postgresql" else "TIMESTAMP"
    now_expr = "NOW()" if dialect == "postgresql" else "CURRENT_TIMESTAMP"
    await conn.execute(text(f"""
        CREATE TABLE IF NOT EXISTS transfer_strategy_audit (
            id {id_type},
            audit_id VARCHAR(64) UNIQUE NOT NULL,
            action VARCHAR(32) NOT NULL,
            strategy_id VARCHAR(64),
            previous_strategy_id VARCHAR(64),
            actor VARCHAR(64) NOT NULL DEFAULT 'operator',
            detail_json TEXT,
            created_at {timestamp_type} NOT NULL DEFAULT {now_expr}
        )
    """))
    await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_transfer_strategy_audit_audit_id ON transfer_strategy_audit(audit_id)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_transfer_strategy_audit_action ON transfer_strategy_audit(action)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_transfer_strategy_audit_strategy_id ON transfer_strategy_audit(strategy_id)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_transfer_strategy_audit_previous_strategy_id ON transfer_strategy_audit(previous_strategy_id)"))


async def _remove_legacy_compatibility_indexes(conn) -> None:
    """Keep local bootstrap aligned with Alembic revision 0002."""
    if conn.dialect.name not in {"postgresql", "sqlite"}:
        return
    for index_name in LEGACY_COMPATIBILITY_INDEXES:
        await conn.execute(text(f'DROP INDEX IF EXISTS "{index_name}"'))


async def close_db() -> None:
    await engine.dispose()


async def check_db_connection() -> None:
    """Raise when the database cannot serve a minimal query."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


def should_auto_create_schema() -> bool:
    """Resolve the compatibility bootstrap switch without weakening production."""
    configured = settings.database.auto_create_schema
    if configured is not None:
        return configured
    return settings.environment.strip().lower() in AUTO_CREATE_ENVIRONMENTS


async def check_schema_revision() -> None:
    """Require the database to be stamped at the exact Alembic head set."""
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
            revisions = {str(row[0]) for row in rows}
    except Exception as exc:
        raise RuntimeError(
            "Database is not Alembic-managed; run or stamp the control-plane migrations"
        ) from exc

    if revisions != EXPECTED_SCHEMA_REVISIONS:
        expected = ", ".join(sorted(EXPECTED_SCHEMA_REVISIONS))
        actual = ", ".join(sorted(revisions)) or "none"
        raise RuntimeError(
            f"Database schema revision mismatch: expected {expected}, found {actual}"
        )


async def prepare_database() -> None:
    """Prepare local prototypes or verify an explicitly migrated deployment."""
    if should_auto_create_schema():
        await init_db()
        return
    await check_schema_revision()
