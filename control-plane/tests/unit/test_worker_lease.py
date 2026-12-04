"""Singleton reconciliation scans use crash-safe PostgreSQL advisory leases."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core import worker_lease


class _Connection:
    def __init__(self, *, acquired: bool) -> None:
        self.acquired = acquired
        self.calls = []
        self.transaction = False
        self.invalidated = False
        self.commit_count = 0
        self.rollback_count = 0

    async def scalar(self, statement, parameters):
        sql = str(statement)
        self.calls.append((sql, parameters))
        self.transaction = True
        if "pg_try_advisory_lock" in sql:
            return self.acquired
        if "pg_advisory_unlock" in sql:
            return True
        raise AssertionError(sql)

    def in_transaction(self) -> bool:
        return self.transaction

    async def rollback(self) -> None:
        self.rollback_count += 1
        self.transaction = False

    async def commit(self) -> None:
        self.commit_count += 1
        self.transaction = False

    async def invalidate(self) -> None:
        self.invalidated = True


class _ConnectContext:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_args):
        return None


class _Engine:
    def __init__(self, *, dialect: str, acquired: bool = True) -> None:
        self.dialect = SimpleNamespace(name=dialect)
        self.connection = _Connection(acquired=acquired)

    def connect(self):
        return _ConnectContext(self.connection)


@pytest.mark.asyncio
async def test_postgresql_lease_is_held_and_explicitly_unlocked() -> None:
    engine = _Engine(dialect="postgresql", acquired=True)
    with patch.object(worker_lease, "engine", engine):
        async with worker_lease.leased_session_factory(
            "identity-scan",
            require_distributed=True,
        ) as factory:
            assert factory is not None
            assert len(engine.connection.calls) == 1
            assert "pg_try_advisory_lock" in engine.connection.calls[0][0]
            assert engine.connection.commit_count == 1
            assert not engine.connection.in_transaction()
        assert len(engine.connection.calls) == 2
        assert "pg_advisory_unlock" in engine.connection.calls[1][0]
        assert engine.connection.rollback_count == 1
        assert not engine.connection.invalidated


@pytest.mark.asyncio
async def test_second_postgresql_replica_skips_when_lease_is_held() -> None:
    engine = _Engine(dialect="postgresql", acquired=False)
    with patch.object(worker_lease, "engine", engine):
        async with worker_lease.leased_session_factory(
            "identity-scan",
            require_distributed=True,
        ) as factory:
            assert factory is None
        assert len(engine.connection.calls) == 1
        assert engine.connection.commit_count == 0


@pytest.mark.asyncio
async def test_non_postgresql_multi_process_fails_closed() -> None:
    engine = _Engine(dialect="sqlite")
    with patch.object(worker_lease, "engine", engine):
        async with worker_lease.leased_session_factory(
            "identity-scan",
            require_distributed=True,
        ) as factory:
            assert factory is None
        assert engine.connection.calls == []
