"""Durable provider policy deployment and reconciliation contracts."""
from __future__ import annotations

import unittest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import (
    NetworkPolicyCreate,
    NetworkPolicyDeploymentORM,
    NetworkPolicyRule,
    PolicyDeploymentState,
)
from app.models.node import NodeORM
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_service import (
    NetworkPolicyDeploymentError,
    NetworkService,
)


class CommitFailRepository(NetworkRepository):
    def __init__(self, session, *, fail_on: int) -> None:
        super().__init__(session)
        self.commit_count = 0
        self.fail_on = fail_on

    async def commit(self) -> None:
        self.commit_count += 1
        if self.commit_count == self.fail_on:
            raise RuntimeError("injected commit failure")
        await super().commit()


class PolicyDeploymentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(
            NodeORM(
                node_id="node-a",
                name="Node A",
                ip_address="203.0.113.10",
                region="JP",
                status=NodeStatus.HEALTHY,
            )
        )
        await self.session.flush()
        self.service = NetworkService(
            NetworkRepository(self.session), NodeRepository(self.session)
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def _candidate(self):
        return await self.service.create_policy_candidate(
            NetworkPolicyCreate(
                name="baseline",
                groups={"group:operators": ["alice@"]},
                tag_owners={"tag:controller": ["alice@"]},
                rules=[
                    NetworkPolicyRule(
                        subjects=["group:operators"],
                        destinations=["tag:controller"],
                        ports=["tcp:443"],
                    )
                ],
            ),
            actor="alice",
        )

    async def test_success_requires_readback_and_completes(self) -> None:
        candidate = await self._candidate()
        calls: list[dict] = []

        async def publish(artifact):
            calls.append(artifact)
            return artifact

        result = await self.service.activate_policy(
            candidate.policy_id,
            actor="alice",
            expected_active_revision=None,
            publisher=publish,
            provider="headscale",
            publish_mode="database",
        )
        self.assertEqual(result.state.value, "active")
        self.assertEqual(len(calls), 1)
        rows = await self.service.list_policy_deployments()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, PolicyDeploymentState.COMPLETED)
        self.assertIsNotNone(rows[0].provider_revision)

    async def test_readback_mismatch_is_reconciliation_required(self) -> None:
        candidate = await self._candidate()

        async def publish(_artifact):
            return {"grants": []}

        with self.assertRaises(NetworkPolicyDeploymentError):
            await self.service.activate_policy(
                candidate.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )
        rows = await self.service.list_policy_deployments()
        self.assertEqual(rows[0].status, PolicyDeploymentState.RECONCILIATION_REQUIRED)
        policy = await self.service.list_policies()
        self.assertEqual(policy[0].state.value, "candidate")

    async def test_pending_provider_failure_is_failed_and_retryable(self) -> None:
        candidate = await self._candidate()

        async def publish(_artifact):
            raise RuntimeError("headscale unavailable")

        with self.assertRaises(NetworkPolicyDeploymentError):
            await self.service.activate_policy(
                candidate.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )
        rows = await self.service.list_policy_deployments()
        self.assertEqual(rows[0].status, PolicyDeploymentState.FAILED)
        self.assertEqual(rows[0].error_code, "provider_publish_failed")

    async def test_provider_checkpoint_survives_final_commit_failure(self) -> None:
        # Build a fresh service with a repository that fails on the final
        # policy-state commit (pending and provider_applied checkpoints pass).
        await self.session.close()
        failing_repo = CommitFailRepository(self.session, fail_on=3)
        self.service = NetworkService(failing_repo, NodeRepository(self.session))
        candidate = await self._candidate()

        async def publish(artifact):
            return artifact

        with self.assertRaises(NetworkPolicyDeploymentError) as raised:
            await self.service.activate_policy(
                candidate.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )
        self.assertIsNotNone(raised.exception.deployment_id)
        # A separate read-only query in the same connection sees the durable
        # provider_applied checkpoint, which is what reconciliation consumes.
        rows = await failing_repo.deployments()
        self.assertEqual(rows[0].status, PolicyDeploymentState.PROVIDER_APPLIED.value)

    async def test_guard_rejects_second_inflight_activation(self) -> None:
        first = await self._candidate()
        second = await self.service.create_policy_candidate(
            NetworkPolicyCreate(
                name="baseline",
                groups={"group:operators": ["alice@"]},
                tag_owners={"tag:controller": ["alice@"]},
                rules=[
                    NetworkPolicyRule(
                        subjects=["group:operators"],
                        destinations=["tag:controller"],
                        ports=["tcp:8443"],
                    )
                ],
            ),
            actor="alice",
        )

        async def publish(artifact):
            return artifact

        # Leave the first operation at provider_applied by injecting a final
        # commit failure, then verify another activation cannot race it.
        self.service.repo = CommitFailRepository(self.session, fail_on=3)
        with self.assertRaises(NetworkPolicyDeploymentError):
            await self.service.activate_policy(
                first.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )
        self.service.repo = NetworkRepository(self.session)
        with self.assertRaises(Exception):
            await self.service.activate_policy(
                second.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )

    async def test_reconcile_provider_applied_finalizes_without_second_publish(self) -> None:
        candidate = await self._candidate()
        failing_repo = CommitFailRepository(self.session, fail_on=3)
        self.service.repo = failing_repo
        publish_calls = 0

        async def publish(artifact):
            nonlocal publish_calls
            publish_calls += 1
            return artifact

        with self.assertRaises(NetworkPolicyDeploymentError) as raised:
            await self.service.activate_policy(
                candidate.policy_id,
                actor="alice",
                expected_active_revision=None,
                publisher=publish,
                provider="headscale",
                publish_mode="database",
            )
        deployment_id = raised.exception.deployment_id
        self.assertIsNotNone(deployment_id)
        self.service.repo = NetworkRepository(self.session)
        deployment = await self.service.get_policy_deployment(deployment_id)

        async def readback():
            return candidate.compiled

        reconciled = await self.service.reconcile_policy_deployment(
            deployment_id,
            actor="reconciler",
            publisher=publish,
            readback=readback,
        )
        self.assertEqual(reconciled.status, PolicyDeploymentState.COMPLETED)
        self.assertEqual(publish_calls, 1)

    async def test_database_and_file_modes_fail_closed_without_publisher(self) -> None:
        candidate = await self._candidate()
        for mode in ("database", "file"):
            with self.subTest(mode=mode), self.assertRaises(Exception):
                await self.service.activate_policy(
                    candidate.policy_id,
                    actor="alice",
                    expected_active_revision=None,
                    publish_mode=mode,
                )


if __name__ == "__main__":
    unittest.main()
