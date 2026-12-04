#!/usr/bin/env python3
"""Compare a database with ORM metadata without changing or stamping it."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import models  # noqa: F401
from app.core.db import Base
from app.core.database_transport import asyncpg_engine_configuration


LEGACY_BASELINE_INDEXES = frozenset({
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
})

RESOURCE_POOL_TABLES = frozenset({
    "resource_pools",
    "resource_pool_members",
    "node_capabilities",
})

RESOURCE_POOL_INDEXES = frozenset({
    "ix_resource_pools_enabled",
    "ix_resource_pools_name",
    "ix_resource_pools_pool_id",
    "ix_resource_pools_pool_type",
    "ix_resource_pool_members_enabled",
    "ix_resource_pool_members_node_id",
    "ix_resource_pool_members_pool_id",
    "ix_node_capabilities_capability_type",
    "ix_node_capabilities_enabled",
    "ix_node_capabilities_node_id",
})


def database_url() -> str:
    url = os.environ.get("VPSAGG_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("VPSAGG_MIGRATION_DATABASE_URL is required")
    return url


def compare_schema(connection) -> list[Any]:
    context = MigrationContext.configure(
        connection,
        opts={"compare_type": True, "target_metadata": Base.metadata},
    )
    return list(compare_metadata(context, Base.metadata))


async def run() -> int:
    engine_url, transport_options = asyncpg_engine_configuration(database_url())
    engine = create_async_engine(engine_url, **transport_options)
    try:
        async with engine.connect() as connection:
            differences = await connection.run_sync(compare_schema)
    finally:
        await engine.dispose()

    if not differences:
        print("schema_matches_metadata")
        return 0

    legacy_indexes = {
        difference[1].name
        for difference in differences
        if len(difference) >= 2
        and difference[0] == "remove_index"
        and getattr(difference[1], "name", None) in LEGACY_BASELINE_INDEXES
    }
    if len(legacy_indexes) == len(differences):
        print("schema_matches_legacy_baseline")
        for index_name in sorted(legacy_indexes):
            print(f"legacy_index={index_name}")
        return 0

    added_tables = {
        difference[1].name
        for difference in differences
        if len(difference) >= 2
        and difference[0] == "add_table"
        and getattr(difference[1], "name", None) in RESOURCE_POOL_TABLES
    }
    added_indexes = {
        difference[1].name
        for difference in differences
        if len(difference) >= 2
        and difference[0] == "add_index"
        and getattr(difference[1], "name", None) in RESOURCE_POOL_INDEXES
    }
    recognized_pre_resource_pool_differences = (
        len(legacy_indexes) + len(added_tables) + len(added_indexes)
    )
    if (
        added_tables == RESOURCE_POOL_TABLES
        and added_indexes == RESOURCE_POOL_INDEXES
        and recognized_pre_resource_pool_differences == len(differences)
    ):
        print("schema_matches_pre_resource_pool_baseline")
        for table_name in sorted(added_tables):
            print(f"pending_table={table_name}")
        for index_name in sorted(legacy_indexes):
            print(f"legacy_index={index_name}")
        return 0

    print(f"schema_difference_count={len(differences)}")
    for difference in differences:
        print(repr(difference))
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
