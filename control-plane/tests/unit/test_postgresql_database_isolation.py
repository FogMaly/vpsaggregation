"""Safety boundaries for fixture-owned PostgreSQL databases."""
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from tests import postgresql_database as isolation


class FakeEngine:
    def __init__(self, *, create_error=None):
        self.statements = []
        self.create_error = create_error
        self.dispose = AsyncMock()

    @asynccontextmanager
    async def connect(self):
        yield self

    async def execute(self, statement):
        sql = str(statement)
        self.statements.append(sql)
        if sql.startswith("CREATE DATABASE") and self.create_error:
            raise self.create_error


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["", "invalid", "sqlite:///test.db", "postgresql://localhost/production"])
async def test_requires_explicit_postgresql_test_database(monkeypatch, url):
    create = AsyncMock()
    monkeypatch.setattr(isolation, "create_async_engine", create)
    with pytest.raises(ValueError, match="explicit PostgreSQL"):
        async with isolation.migrated_test_database(url):
            pytest.fail("invalid URL reached fixture body")
    create.assert_not_called()


@pytest.mark.asyncio
async def test_create_failure_never_drops_any_database(monkeypatch):
    engine = FakeEngine(create_error=RuntimeError("sensitive connection details"))
    monkeypatch.setattr(isolation, "create_async_engine", lambda *_args, **_kwargs: engine)
    migration = AsyncMock()
    monkeypatch.setattr(isolation, "_migrate_database", migration)
    with pytest.raises(RuntimeError, match="requires CREATEDB") as failure:
        async with isolation.migrated_test_database("postgresql://localhost/shared_test"):
            pytest.fail("failed creation reached fixture body")
    assert "sensitive" not in str(failure.value)
    assert len(engine.statements) == 1
    assert engine.statements[0].startswith('CREATE DATABASE "vpsagg_terminalizer_test_')
    migration.assert_not_awaited()
    engine.dispose.assert_awaited_once()


@pytest.mark.asyncio
async def test_migration_failure_drops_only_created_database(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(isolation, "create_async_engine", lambda *_args, **_kwargs: engine)
    monkeypatch.setattr(isolation, "_migrate_database", AsyncMock(side_effect=RuntimeError("migration failed")))
    with pytest.raises(RuntimeError, match="migration failed"):
        async with isolation.migrated_test_database("postgresql://localhost/shared_test"):
            pytest.fail("failed migration reached fixture body")
    assert len(engine.statements) == 2
    created_name = engine.statements[0].split('"')[1]
    assert engine.statements[1] == f'DROP DATABASE "{created_name}"'
    assert "shared_test" not in " ".join(engine.statements)
    engine.dispose.assert_awaited_once()


@pytest.mark.asyncio
async def test_fixture_failure_disposes_engine_then_drops_owned_database(monkeypatch):
    admin = FakeEngine()
    engine = FakeEngine()
    engines = iter([admin, engine])
    monkeypatch.setattr(isolation, "create_async_engine", lambda *_args, **_kwargs: next(engines))
    migration = AsyncMock()
    monkeypatch.setattr(isolation, "_migrate_database", migration)
    with pytest.raises(RuntimeError, match="fixture failed"):
        async with isolation.migrated_test_database("postgresql://localhost/shared_test") as created_engine:
            assert created_engine is engine
            raise RuntimeError("fixture failed")
    created_name = admin.statements[0].split('"')[1]
    assert migration.await_args.args[0].database == created_name
    assert admin.statements[1] == f'DROP DATABASE "{created_name}"'
    engine.dispose.assert_awaited_once()
    admin.dispose.assert_awaited_once()
