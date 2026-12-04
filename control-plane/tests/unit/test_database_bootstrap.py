"""Regression tests for production-safe database startup behavior."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import db
from app.core.config import settings


class DatabaseBootstrapPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.original_environment = settings.environment
        self.original_auto_create = settings.database.auto_create_schema

    def tearDown(self) -> None:
        settings.environment = self.original_environment
        settings.database.auto_create_schema = self.original_auto_create

    def test_production_does_not_auto_create_schema(self) -> None:
        settings.environment = "production"
        settings.database.auto_create_schema = None
        self.assertFalse(db.should_auto_create_schema())

    def test_local_environment_keeps_compatibility_bootstrap(self) -> None:
        settings.environment = "development"
        settings.database.auto_create_schema = None
        self.assertTrue(db.should_auto_create_schema())

    def test_explicit_switch_overrides_environment(self) -> None:
        settings.environment = "production"
        settings.database.auto_create_schema = True
        self.assertTrue(db.should_auto_create_schema())

        settings.environment = "development"
        settings.database.auto_create_schema = False
        self.assertFalse(db.should_auto_create_schema())

    async def test_production_prepare_only_checks_revision(self) -> None:
        settings.environment = "production"
        settings.database.auto_create_schema = None
        with (
            patch.object(db, "init_db", new=AsyncMock()) as init,
            patch.object(db, "check_schema_revision", new=AsyncMock()) as check,
        ):
            await db.prepare_database()

        init.assert_not_awaited()
        check.assert_awaited_once_with()

    async def test_local_prepare_uses_compatibility_bootstrap(self) -> None:
        settings.environment = "test"
        settings.database.auto_create_schema = None
        with (
            patch.object(db, "init_db", new=AsyncMock()) as init,
            patch.object(db, "check_schema_revision", new=AsyncMock()) as check,
        ):
            await db.prepare_database()

        init.assert_awaited_once_with()
        check.assert_not_awaited()

    async def test_init_db_keeps_legacy_indexes_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            test_engine = create_async_engine(
                f"sqlite+aiosqlite:///{Path(tempdir) / 'bootstrap.db'}"
            )
            try:
                with patch.object(db, "engine", test_engine):
                    await db.init_db()
                    async with test_engine.begin() as connection:
                        # Simulate drift created by an older compatibility helper.
                        for index_name in db.LEGACY_COMPATIBILITY_INDEXES:
                            await connection.execute(
                                text(
                                    f'CREATE INDEX "{index_name}" '
                                    "ON provider_inventory(reputation_score)"
                                )
                            )
                    await db.init_db()

                async with test_engine.connect() as connection:
                    rows = await connection.execute(
                        text("SELECT name FROM sqlite_master WHERE type = 'index'")
                    )
                    index_names = {str(row[0]) for row in rows}

                self.assertTrue(
                    set(db.LEGACY_COMPATIBILITY_INDEXES).isdisjoint(index_names)
                )
                self.assertTrue(
                    {
                        "ix_provider_inventory_reputation_score",
                        "ix_provider_reputation_provider_id",
                        "ix_provider_reputation_reputation_score",
                        "ix_transfer_strategies_is_active",
                        "ix_transfer_strategies_strategy_id",
                        "ix_transfer_strategies_version",
                        "ix_transfer_strategy_audit_action",
                        "ix_transfer_strategy_audit_audit_id",
                        "ix_transfer_strategy_audit_previous_strategy_id",
                        "ix_transfer_strategy_audit_strategy_id",
                    }.issubset(index_names)
                )
            finally:
                await test_engine.dispose()


if __name__ == "__main__":
    unittest.main()
