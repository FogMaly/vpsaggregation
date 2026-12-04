"""Tests for expiring stuck remote exec tasks."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.models.remote_exec import RemoteExecTaskORM
from app.models.security_audit import SecurityAuditEntryORM
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import RemoteExecService
from app.workers import RemoteExecTimeoutWorker


class RemoteExecTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_expire_stale_running_tasks_returns_count(self) -> None:
        task_repo = SimpleNamespace(expire_stale_running=AsyncMock(return_value=2))
        service = RemoteExecService(task_repo, SimpleNamespace())

        count = await service.expire_stale_running_tasks(max_age_seconds=300)

        self.assertEqual(count, 2)
        task_repo.expire_stale_running.assert_awaited_once_with(max_age_seconds=300)

    async def test_expire_overdue_running_uses_each_task_timeout(self) -> None:
        now = datetime.utcnow()
        async with self.sessions() as session:
            session.add_all([
                RemoteExecTaskORM(
                    task_id="rex_overdue",
                    node_id="node-a",
                    command="true",
                    status="running",
                    timeout_seconds=30,
                    started_at=now - timedelta(seconds=61),
                ),
                RemoteExecTaskORM(
                    task_id="rex_still_reporting",
                    node_id="node-a",
                    command="true",
                    status="running",
                    timeout_seconds=30,
                    started_at=now - timedelta(seconds=59),
                ),
            ])
            await session.flush()

            expired = await RemoteExecRepository(session).expire_overdue_running(
                grace_seconds=30,
            )
            await session.commit()

            tasks = {
                task.task_id: task
                for task in (await session.execute(select(RemoteExecTaskORM))).scalars()
            }

        self.assertEqual(1, expired)
        self.assertEqual("finished", tasks["rex_overdue"].status)
        self.assertEqual(124, tasks["rex_overdue"].exit_code)
        self.assertEqual("running", tasks["rex_still_reporting"].status)

    async def test_timeout_worker_commits_system_principal_audit(self) -> None:
        now = datetime.utcnow()
        async with self.sessions() as session:
            session.add(
                RemoteExecTaskORM(
                    task_id="rex_worker_audit",
                    node_id="node-a",
                    command="true",
                    status="running",
                    timeout_seconds=30,
                    started_at=now - timedelta(seconds=61),
                )
            )
            await session.commit()

        worker = RemoteExecTimeoutWorker(interval_seconds=30, grace_seconds=30)
        with patch("app.workers.async_session_factory", self.sessions):
            await worker.run_once()

        async with self.sessions() as session:
            task = await session.scalar(
                select(RemoteExecTaskORM).where(
                    RemoteExecTaskORM.task_id == "rex_worker_audit"
                )
            )
            audit = await session.scalar(
                select(SecurityAuditEntryORM).where(
                    SecurityAuditEntryORM.resource_type == "remote_exec_tasks",
                    SecurityAuditEntryORM.resource_id == "rex_worker_audit",
                )
            )

        self.assertIsNotNone(task)
        self.assertEqual(task.status, "finished")
        self.assertIsNotNone(audit)
        self.assertEqual(audit.principal_id, "system:remote-exec-timeout-worker")
        self.assertEqual(audit.auth_method, "control_plane_worker")
        self.assertEqual(json.loads(audit.roles_json), ["system_reconciler"])
        self.assertTrue(audit.request_id.startswith("wrk_rex_timeout_"))
        self.assertEqual(audit.http_method, "POST")
        self.assertEqual(
            audit.http_path,
            "/internal/workers/remote-exec-timeout",
        )

    async def test_timeout_worker_noop_does_not_emit_placeholder_audit(self) -> None:
        async with self.sessions() as session:
            session.add(
                RemoteExecTaskORM(
                    task_id="rex_worker_not_overdue",
                    node_id="node-a",
                    command="true",
                    status="running",
                    timeout_seconds=300,
                    started_at=datetime.utcnow(),
                )
            )
            await session.commit()

        worker = RemoteExecTimeoutWorker(interval_seconds=30, grace_seconds=30)
        with patch("app.workers.async_session_factory", self.sessions):
            await worker.run_once()

        async with self.sessions() as session:
            audit_count = await session.scalar(
                select(func.count()).select_from(SecurityAuditEntryORM)
            )
        self.assertEqual(audit_count, 0)


if __name__ == "__main__":
    unittest.main()
