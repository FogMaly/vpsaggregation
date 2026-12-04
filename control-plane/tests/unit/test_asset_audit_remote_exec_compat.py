"""Tests for asset-audit-only remote exec compatibility."""
from __future__ import annotations

import unittest
import hashlib
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.config import settings
from app.models.remote_exec import RemoteExecResult
from app.services.remote_exec_service import RemoteExecService


class AssetAuditRemoteExecCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.original_enabled = settings.remote_exec.enabled
        settings.remote_exec.enabled = False

    def tearDown(self) -> None:
        settings.remote_exec.enabled = self.original_enabled

    async def test_claim_when_remote_exec_disabled_only_requests_asset_audit_tasks(self) -> None:
        task = SimpleNamespace(task_id="rex_audit", command="echo audit", timeout_seconds=30)
        task_repo = SimpleNamespace(claim_next=AsyncMock(return_value=task))
        node_repo = SimpleNamespace(get_by_node_id=AsyncMock(return_value=SimpleNamespace(remote_exec_enabled=True)))
        service = RemoteExecService(task_repo, node_repo)

        result = await service.claim_next("node-a")

        self.assertEqual(result.task_id, "rex_audit")
        self.assertRegex(result.claim_token, r"^vpsrex\.v1\.[A-Za-z0-9_-]+$")
        self.assertIsInstance(result.claim_expires_at, datetime)
        task_repo.claim_next.assert_awaited_once()
        claim = task_repo.claim_next.await_args
        self.assertEqual(claim.args, ("node-a",))
        self.assertEqual(claim.kwargs["created_by"], "asset-audit")
        self.assertRegex(claim.kwargs["claim_token_hash"], r"^[0-9a-f]{64}$")
        self.assertIsInstance(claim.kwargs["claim_expires_at"], datetime)

    async def test_node_policy_blocks_claim_even_when_global_exec_is_enabled(self) -> None:
        settings.remote_exec.enabled = True
        task_repo = SimpleNamespace(claim_next=AsyncMock())
        node_repo = SimpleNamespace(get_by_node_id=AsyncMock(return_value=SimpleNamespace(remote_exec_enabled=False)))
        service = RemoteExecService(task_repo, node_repo)

        self.assertIsNone(await service.claim_next("node-a"))
        task_repo.claim_next.assert_not_awaited()

    async def test_finish_when_remote_exec_disabled_allows_asset_audit_task(self) -> None:
        existing = SimpleNamespace(task_id="rex_audit", node_id="node-a", created_by="asset-audit")
        finished = SimpleNamespace(
            id=1,
            task_id="rex_audit",
            node_id="node-a",
            command="echo audit",
            status="finished",
            timeout_seconds=30,
            exit_code=0,
            stdout="ok",
            stderr="",
            error=None,
            created_by="asset-audit",
            created_at="2026-01-01T00:00:00",
            started_at=None,
            finished_at=None,
            updated_at="2026-01-01T00:00:00",
        )
        task_repo = SimpleNamespace(
            get_by_task_id=AsyncMock(return_value=existing),
            finish=AsyncMock(return_value=finished),
        )
        service = RemoteExecService(task_repo, SimpleNamespace())

        result = await service.finish_task("rex_audit", RemoteExecResult(exit_code=0))

        self.assertEqual(result.task_id, "rex_audit")
        task_repo.finish.assert_awaited_once()

    async def test_legacy_asset_audit_result_may_omit_new_claim_field(self) -> None:
        stored_hash = hashlib.sha256(b"one-time-claim").hexdigest()
        existing = SimpleNamespace(
            task_id="rex_audit_claimed",
            node_id="node-a",
            created_by="asset-audit",
            claim_token_hash=stored_hash,
            claim_expires_at=None,
            status="running",
        )
        finished = SimpleNamespace(
            id=2,
            task_id="rex_audit_claimed",
            node_id="node-a",
            command="printf audit",
            status="finished",
            timeout_seconds=30,
            exit_code=0,
            stdout="ok",
            stderr="",
            error=None,
            created_by="asset-audit",
            created_at="2026-01-01T00:00:00",
            started_at=None,
            finished_at=None,
            updated_at="2026-01-01T00:00:00",
        )
        task_repo = SimpleNamespace(
            get_by_task_id=AsyncMock(return_value=existing),
            finish=AsyncMock(return_value=finished),
        )
        service = RemoteExecService(task_repo, SimpleNamespace())

        result = await service.finish_task(
            "rex_audit_claimed",
            RemoteExecResult(exit_code=0, stdout_b64="b2s="),
        )

        self.assertEqual(result.task_id, "rex_audit_claimed")
        self.assertEqual(task_repo.finish.await_args.kwargs["claim_token_hash"], stored_hash)

    async def test_regular_result_may_not_omit_claim_field(self) -> None:
        settings.remote_exec.enabled = True
        stored_hash = hashlib.sha256(b"one-time-claim").hexdigest()
        existing = SimpleNamespace(
            task_id="rex_admin_claimed",
            node_id="node-a",
            created_by="owner",
            claim_token_hash=stored_hash,
            claim_expires_at=None,
            status="running",
        )
        task_repo = SimpleNamespace(get_by_task_id=AsyncMock(return_value=existing))
        service = RemoteExecService(task_repo, SimpleNamespace())

        with self.assertRaisesRegex(Exception, "claim is invalid"):
            await service.finish_task(
                "rex_admin_claimed",
                RemoteExecResult(exit_code=0),
            )

    async def test_finish_when_remote_exec_disabled_rejects_regular_task(self) -> None:
        existing = SimpleNamespace(task_id="rex_regular", node_id="node-a", created_by="admin")
        task_repo = SimpleNamespace(get_by_task_id=AsyncMock(return_value=existing))
        service = RemoteExecService(task_repo, SimpleNamespace())

        with self.assertRaises(RuntimeError):
            await service.finish_task("rex_regular", RemoteExecResult(exit_code=0))

    async def test_finish_rejects_oversized_decoded_output(self) -> None:
        existing = SimpleNamespace(task_id="rex_large", node_id="node-a", created_by="asset-audit")
        task_repo = SimpleNamespace(get_by_task_id=AsyncMock(return_value=existing))
        service = RemoteExecService(task_repo, SimpleNamespace())
        oversized = "A" * (RemoteExecResult.MAX_OUTPUT_B64_CHARS + 1)
        with self.assertRaises(ValueError):
            RemoteExecResult(stdout_b64=oversized)

    def test_upgrade_command_has_detached_execution_and_rollback(self) -> None:
        command = RemoteExecService.AGENT_UPGRADE_COMMAND
        self.assertIn("systemd-run", command)
        self.assertIn("vpsagg-agent-upgrade-backup-$run_id.tar.gz", command)
        self.assertIn('tar -xzf "$backup" -C /', command)
        self.assertIn("--token-file", command)
        self.assertNotIn('-t "$NODE_TOKEN"', command)
        self.assertIn("-i 15", command)
        self.assertIn("exec /bin/bash '$runner'", command)

    def test_upgrade_command_retry_budget_is_bounded_before_rollback(self) -> None:
        command = RemoteExecService.AGENT_UPGRADE_COMMAND
        self.assertIn("max_attempts=3", command)
        self.assertIn('while [ "$attempt" -le "$max_attempts" ]', command)
        self.assertIn('retry_delay=$((attempt * 5))', command)
        self.assertIn('if [ "$installed" != "true" ]; then', command)
        self.assertLess(
            command.index("max_attempts=3"),
            command.index('tar -xzf "$backup" -C /'),
        )
        self.assertEqual(command.count('bash "$installer"'), 1)

    def test_asset_audit_matches_process_unique_upgrade_units(self) -> None:
        script = (
            Path(__file__).resolve().parents[2]
            / "scripts"
            / "queue_asset_audit_tasks.py"
        ).read_text(encoding="utf-8")

        self.assertIn(
            r"^vpsagg-agent-upgrade-[0-9]+(-[0-9]+)?\\.service$",
            script,
        )
        self.assertIn('"overlay_prerequisites": {', script)
        self.assertIn("'CONTROL_PLANE_URL'", script)
        self.assertIn("ip_forward=", script)
        self.assertIn("/var/lib/vpsaggregation-overlay-prerequisite", script)
        self.assertIn("vpsagg-overlay-prerequisite-*.service", script)
        self.assertIn("start_new_session=True", script)
        self.assertIn("os.killpg(process.pid, signal.SIGKILL)", script)


if __name__ == "__main__":
    unittest.main()
