"""Fault-injection tests for the durable node/identity lifecycle outbox."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.lifecycle import LifecycleMutationORM, LifecycleMutationState, LifecycleOperation
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import ProviderInventoryORM
from app.models.network import NetworkEnrollmentORM, NetworkIdentityORM, NetworkRouteORM
from app.models.node import NodeORM
from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.lifecycle_repo import LifecycleRepository
from app.services.lifecycle_service import (
    LifecycleConflictError,
    LifecycleProviderError,
    LifecycleService,
    expire_overlay_lifecycle_target,
    read_overlay_lifecycle_target,
)


class LifecycleServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.factory()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def seed_node(
        self,
        *,
        node_id: str = "node-a",
        identity: bool = True,
        enrollment: bool = False,
    ) -> None:
        self.session.add(
            NodeORM(
                node_id=node_id,
                name=node_id,
                ip_address="203.0.113.10",
                region="JP",
                status=NodeStatus.ENABLED,
            )
        )
        if identity:
            self.session.add(
                NetworkIdentityORM(
                    identity_id=f"nid-{node_id}",
                    node_id=node_id,
                    provider="headscale",
                    provider_node_id="101",
                    state="bound",
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                )
            )
        if enrollment:
            self.session.add(
                NetworkEnrollmentORM(
                    enrollment_id=f"nenr-{node_id}",
                    node_id=node_id,
                    provider="headscale",
                    provider_key_id="202",
                    binding_token_hash="a" * 64,
                    state="pending",
                    expires_at=datetime.utcnow() + timedelta(minutes=15),
                )
            )
        await self.session.commit()

    async def seed_remote_exec_tasks(self, node_id: str) -> datetime:
        already_finished_at = datetime.utcnow() - timedelta(minutes=5)
        self.session.add_all(
            [
                RemoteExecTaskORM(
                    task_id=f"rex-queued-{node_id}",
                    node_id=node_id,
                    command="hostname",
                    status="queued",
                ),
                RemoteExecTaskORM(
                    task_id=f"rex-running-{node_id}",
                    node_id=node_id,
                    command="uptime",
                    status="running",
                    started_at=datetime.utcnow() - timedelta(seconds=10),
                ),
                RemoteExecTaskORM(
                    task_id=f"rex-finished-{node_id}",
                    node_id=node_id,
                    command="true",
                    status="finished",
                    exit_code=0,
                    error="original result",
                    finished_at=already_finished_at,
                ),
                RemoteExecTaskORM(
                    task_id=f"rex-other-{node_id}",
                    node_id=f"other-{node_id}",
                    command="hostname",
                    status="queued",
                ),
            ]
        )
        await self.session.commit()
        return already_finished_at

    async def seed_data_plane_resources(self, node_id: str) -> None:
        now = datetime.utcnow()
        self.session.add(
            NodeDataPlaneStatusORM(
                node_id=node_id,
                sequence=7,
                release_sha256="a" * 64,
                process_id=123,
                process_started_at_unix=1,
                server_received_at=now,
                modes_json='["provider","consumer"]',
                reported_up=True,
                provider_status="healthy",
                consumer_status="healthy",
                promotion_status="disabled",
                provider_verified_up=True,
                consumer_verified_up=True,
                promotion_verified_up=False,
                provider_verified_at=now,
                consumer_verified_at=now,
            )
        )
        self.session.add(
            ProviderInventoryORM(
                inventory_id=f"inv-{node_id}",
                provider_id=node_id,
                content_hash="sha256:" + "b" * 64,
                status="available",
                protocols="http_range",
                declared_sequence=1,
                declared_release_sha256="a" * 64,
                declared_process_id=123,
                declared_process_started_at_unix=1,
            )
        )
        await self.session.commit()

    def service(self, revoked: dict[str, bool], calls: list[tuple[str, str]]):
        async def readback(_provider: str, kind: str, resource_id: str) -> bool:
            return revoked.get(f"{kind}:{resource_id}", False)

        async def expire(_provider: str, kind: str, resource_id: str) -> None:
            calls.append((kind, resource_id))
            revoked[f"{kind}:{resource_id}"] = True

        return LifecycleService(
            LifecycleRepository(self.session),
            provider_expire=expire,
            provider_readback=readback,
        )

    async def test_pending_and_fail_closed_state_commit_before_provider(self) -> None:
        await self.seed_node(enrollment=True)
        await self.seed_remote_exec_tasks("node-a")
        await self.seed_data_plane_resources("node-a")
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []

        async def readback(_provider: str, kind: str, resource_id: str) -> bool:
            return revoked.get(f"{kind}:{resource_id}", False)

        async def expire(_provider: str, kind: str, resource_id: str) -> None:
            async with self.factory() as observer:
                mutation = await observer.scalar(select(LifecycleMutationORM))
                node = await observer.scalar(select(NodeORM).where(NodeORM.node_id == "node-a"))
                identity = await observer.scalar(select(NetworkIdentityORM))
                enrollment = await observer.scalar(select(NetworkEnrollmentORM))
                remote_tasks = list(
                    (
                        await observer.execute(
                            select(RemoteExecTaskORM).where(
                                RemoteExecTaskORM.node_id == "node-a",
                                RemoteExecTaskORM.task_id.in_(
                                    ("rex-queued-node-a", "rex-running-node-a")
                                ),
                            )
                        )
                    ).scalars()
                )
                # The independently committed pending row is atomically
                # claimed as applying before this provider call.
                self.assertEqual(mutation.status, LifecycleMutationState.APPLYING.value)
                self.assertEqual(str(node.status), NodeStatus.DISABLED.value)
                self.assertEqual(identity.state, "revocation_pending")
                self.assertEqual(enrollment.state, "revoke_pending")
                self.assertEqual(len(remote_tasks), 2)
                self.assertTrue(all(task.status == "finished" for task in remote_tasks))
                self.assertTrue(all(task.finished_at is not None for task in remote_tasks))
                data_plane = await observer.scalar(
                    select(NodeDataPlaneStatusORM).where(
                        NodeDataPlaneStatusORM.node_id == "node-a"
                    )
                )
                inventory = await observer.scalar(
                    select(ProviderInventoryORM).where(
                        ProviderInventoryORM.provider_id == "node-a"
                    )
                )
                self.assertFalse(data_plane.reported_up)
                self.assertFalse(data_plane.provider_verified_up)
                self.assertFalse(data_plane.consumer_verified_up)
                self.assertEqual(data_plane.provider_status, "disabled")
                self.assertIsNotNone(data_plane.stale_at)
                self.assertEqual(inventory.status, "unavailable")
                self.assertEqual(inventory.unavailable_reason, "node_revoked")
                self.assertTrue(
                    all(
                        task.error
                        == "remote execution canceled by node lifecycle: node_disable"
                        for task in remote_tasks
                    )
                )
            calls.append((kind, resource_id))
            revoked[f"{kind}:{resource_id}"] = True

        service = LifecycleService(
            LifecycleRepository(self.session),
            provider_expire=expire,
            provider_readback=readback,
        )
        result = await service.mutate_node(
            "node-a",
            operation=LifecycleOperation.NODE_DISABLE,
            actor="admin_user:alice",
            idempotency_key="disable-node-a-1",
        )

        self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
        self.assertEqual(result.actor, "admin_user:alice")
        self.assertEqual(calls, [("enrollment", "202"), ("identity", "101")])
        identity = await self.session.scalar(select(NetworkIdentityORM))
        enrollment = await self.session.scalar(select(NetworkEnrollmentORM))
        self.assertEqual(identity.state, "revoked")
        self.assertEqual(enrollment.state, "revoked")

    async def test_node_lifecycle_cancels_only_unsettled_remote_exec_tasks(self) -> None:
        for operation in (
            LifecycleOperation.NODE_DISABLE,
            LifecycleOperation.NODE_REJECT,
            LifecycleOperation.NODE_DELETE,
        ):
            with self.subTest(operation=operation.value):
                node_id = f"node-{operation.value}"
                await self.seed_node(node_id=node_id, identity=False)
                already_finished_at = await self.seed_remote_exec_tasks(node_id)

                result = await self.service({}, []).mutate_node(
                    node_id,
                    operation=operation,
                    actor="admin_user:alice",
                    idempotency_key=f"lifecycle-{operation.value}",
                )

                self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
                tasks = {
                    task.task_id: task
                    for task in (
                        await self.session.execute(
                            select(RemoteExecTaskORM).where(
                                RemoteExecTaskORM.task_id.in_(
                                    (
                                        f"rex-queued-{node_id}",
                                        f"rex-running-{node_id}",
                                        f"rex-finished-{node_id}",
                                        f"rex-other-{node_id}",
                                    )
                                )
                            )
                        )
                    ).scalars()
                }
                reason = (
                    "remote execution canceled by node lifecycle: "
                    f"{operation.value}"
                )
                for prefix in ("queued", "running"):
                    task = tasks[f"rex-{prefix}-{node_id}"]
                    self.assertEqual(task.status, "finished")
                    self.assertEqual(task.error, reason)
                    self.assertIsNotNone(task.finished_at)

                settled = tasks[f"rex-finished-{node_id}"]
                self.assertEqual(settled.status, "finished")
                self.assertEqual(settled.error, "original result")
                self.assertEqual(settled.finished_at, already_finished_at)

                unrelated = tasks[f"rex-other-{node_id}"]
                self.assertEqual(unrelated.status, "queued")
                self.assertIsNone(unrelated.finished_at)

    async def test_node_disable_withdraws_provider_route_before_expiring_identity(self) -> None:
        await self.seed_node()
        self.session.add(
            NetworkRouteORM(
                route_id="route-node-a",
                prefix="10.42.0.0/16",
                site_id="site-a",
                advertiser_node_id="node-a",
                state="approved",
            )
        )
        await self.session.commit()
        calls: list[tuple[str, str]] = []

        result = await self.service({}, calls).mutate_node(
            "node-a",
            operation=LifecycleOperation.NODE_DISABLE,
            actor="admin_user:alice",
            idempotency_key="disable-node-a-route",
        )

        self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
        self.assertEqual([kind for kind, _resource in calls], ["route", "identity"])
        route_resource = json.loads(calls[0][1])
        self.assertEqual(
            route_resource,
            {"node_id": "101", "prefix": "10.42.0.0/16"},
        )
        route = await self.session.scalar(
            select(NetworkRouteORM).where(
                NetworkRouteORM.route_id == "route-node-a"
            )
        )
        self.assertIsNotNone(route)
        self.assertEqual(route.state, "withdrawn")

    async def test_overlay_lifecycle_route_adapter_mutates_and_reads_back(self) -> None:
        class Config:
            provider = "headscale"

        class Node:
            id = "101"
            approved_routes = ["10.42.0.0/16"]

        class Overlay:
            config = Config()

            def __init__(self):
                self.approved = ["10.42.0.0/16"]
                self.calls = []

            async def set_route_approval(self, node_id, prefix, *, enabled):
                self.calls.append((node_id, prefix, enabled))
                self.approved = []
                return []

            async def list_nodes(self):
                node = Node()
                node.approved_routes = list(self.approved)
                return [node]

        overlay = Overlay()
        resource = json.dumps(
            {"node_id": "101", "prefix": "10.42.0.0/16"},
            sort_keys=True,
            separators=(",", ":"),
        )
        self.assertFalse(
            await read_overlay_lifecycle_target(
                overlay,
                "headscale",
                "route",
                resource,
            )
        )
        await expire_overlay_lifecycle_target(
            overlay,
            "headscale",
            "route",
            resource,
        )
        self.assertEqual(
            overlay.calls,
            [("101", "10.42.0.0/16", False)],
        )
        self.assertTrue(
            await read_overlay_lifecycle_target(
                overlay,
                "headscale",
                "route",
                resource,
            )
        )

    async def test_provider_failure_is_durable_and_guard_blocks_a_second_request(self) -> None:
        await self.seed_node()

        async def readback(_provider: str, _kind: str, _resource_id: str) -> bool:
            return False

        async def fail(_provider: str, _kind: str, _resource_id: str) -> None:
            raise RuntimeError("upstream unavailable and secret must not leak")

        service = LifecycleService(
            LifecycleRepository(self.session),
            provider_expire=fail,
            provider_readback=readback,
        )
        with self.assertRaises(LifecycleProviderError) as raised:
            await service.mutate_node(
                "node-a",
                operation=LifecycleOperation.NODE_DISABLE,
                actor="admin_user:alice",
                idempotency_key="disable-fails",
            )
        mutation = await self.session.scalar(select(LifecycleMutationORM))
        node = await self.session.scalar(select(NodeORM).where(NodeORM.node_id == "node-a"))
        # Once the expire request starts, its outcome is unknowable on a
        # transport failure and must be reconciled through read-back.
        self.assertEqual(
            mutation.status, LifecycleMutationState.RECONCILIATION_REQUIRED.value
        )
        self.assertNotIn("secret", mutation.error_message or "")
        self.assertEqual(str(node.status), NodeStatus.DISABLED.value)
        self.assertEqual(raised.exception.mutation_id, mutation.mutation_id)
        with self.assertRaises(LifecycleConflictError):
            await service.mutate_node(
                "node-a",
                operation=LifecycleOperation.NODE_DELETE,
                actor="admin_user:bob",
                idempotency_key="delete-while-failed",
            )

    async def test_provider_read_failure_before_mutation_is_retryable_failed(self) -> None:
        await self.seed_node()
        calls: list[tuple[str, str]] = []

        async def readback(_provider: str, _kind: str, _resource_id: str) -> bool:
            raise RuntimeError("read unavailable")

        async def expire(_provider: str, kind: str, resource_id: str) -> None:
            calls.append((kind, resource_id))

        service = LifecycleService(
            LifecycleRepository(self.session),
            provider_expire=expire,
            provider_readback=readback,
        )
        with self.assertRaises(LifecycleProviderError):
            await service.mutate_node(
                "node-a",
                operation=LifecycleOperation.NODE_DISABLE,
                actor="admin_user:alice",
                idempotency_key="read-failure",
            )
        mutation = await self.session.scalar(select(LifecycleMutationORM))
        self.assertEqual(mutation.status, LifecycleMutationState.FAILED.value)
        self.assertEqual(calls, [])

    async def test_active_lease_prevents_two_replicas_from_calling_provider(self) -> None:
        await self.seed_node()
        calls: list[tuple[str, str]] = []
        service = self.service({}, calls)
        mutation = await service._prepare(
            resource_type="node",
            resource_id="node-a",
            operation=LifecycleOperation.NODE_DISABLE,
            actor="admin_user:alice",
            idempotency_key="concurrent-claim",
        )
        now = datetime.utcnow()
        claimed = await service.repo.claim_mutation(
            mutation.mutation_id,
            lease_token="first-replica",
            now=now,
            lease_expires_at=now + timedelta(minutes=5),
        )
        await service.repo.commit()
        self.assertTrue(claimed)
        with self.assertRaises(LifecycleConflictError):
            await service._run(mutation.mutation_id)
        self.assertEqual(calls, [])

    async def test_provider_success_checkpoint_failure_reconciles_without_replay(self) -> None:
        await self.seed_node()
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []
        service = self.service(revoked, calls)
        original_commit = service.repo.commit
        commit_count = 0

        async def fail_target_checkpoint_once() -> None:
            nonlocal commit_count
            commit_count += 1
            if commit_count == 3:
                raise RuntimeError("injected checkpoint failure")
            await original_commit()

        service.repo.commit = fail_target_checkpoint_once  # type: ignore[method-assign]
        with self.assertRaises(LifecycleProviderError):
            await service.mutate_node(
                "node-a",
                operation=LifecycleOperation.NODE_DISABLE,
                actor="admin_user:alice",
                idempotency_key="checkpoint-failure",
            )
        mutation = await self.session.scalar(select(LifecycleMutationORM))
        self.assertEqual(mutation.status, LifecycleMutationState.RECONCILIATION_REQUIRED.value)
        self.assertEqual(calls, [("identity", "101")])

        service.repo.commit = original_commit  # type: ignore[method-assign]
        reconciled = await service.reconcile(mutation.mutation_id, actor="admin_user:bob")
        self.assertEqual(reconciled.status, LifecycleMutationState.COMPLETED)
        self.assertEqual(calls, [("identity", "101")])

    async def test_final_local_commit_failure_keeps_node_disabled_and_does_not_replay(self) -> None:
        await self.seed_node()
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []
        service = self.service(revoked, calls)
        original_commit = service.repo.commit
        commit_count = 0

        async def fail_completion_once() -> None:
            nonlocal commit_count
            commit_count += 1
            if commit_count == 4:
                raise RuntimeError("injected final commit failure")
            await original_commit()

        service.repo.commit = fail_completion_once  # type: ignore[method-assign]
        with self.assertRaises(LifecycleProviderError):
            await service.mutate_node(
                "node-a",
                operation=LifecycleOperation.NODE_DISABLE,
                actor="admin_user:alice",
                idempotency_key="completion-failure",
            )
        mutation = await self.session.scalar(select(LifecycleMutationORM))
        node = await self.session.scalar(select(NodeORM).where(NodeORM.node_id == "node-a"))
        identity = await self.session.scalar(select(NetworkIdentityORM))
        self.assertEqual(mutation.status, LifecycleMutationState.RECONCILIATION_REQUIRED.value)
        self.assertEqual(str(node.status), NodeStatus.DISABLED.value)
        self.assertEqual(identity.state, "revocation_pending")
        self.assertEqual(calls, [("identity", "101")])

        service.repo.commit = original_commit  # type: ignore[method-assign]
        result = await service.reconcile(mutation.mutation_id, actor="admin_user:bob")
        self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
        self.assertEqual(calls, [("identity", "101")])

    async def test_node_delete_covers_enrollment_and_identity_and_outbox_survives(self) -> None:
        await self.seed_node(enrollment=True)
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []
        service = self.service(revoked, calls)
        result = await service.mutate_node(
            "node-a",
            operation=LifecycleOperation.NODE_DELETE,
            actor="admin_user:alice",
            idempotency_key="delete-node-a",
        )
        self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
        self.assertIsNone(
            await self.session.scalar(select(NodeORM).where(NodeORM.node_id == "node-a"))
        )
        self.assertIsNotNone(
            await self.session.scalar(
                select(LifecycleMutationORM).where(
                    LifecycleMutationORM.mutation_id == result.mutation_id
                )
            )
        )
        repeated = await service.mutate_node(
            "node-a",
            operation=LifecycleOperation.NODE_DELETE,
            actor="admin_user:alice",
            idempotency_key="delete-node-a",
        )
        self.assertEqual(repeated.mutation_id, result.mutation_id)
        self.assertEqual(calls, [("enrollment", "202"), ("identity", "101")])

    async def test_direct_identity_revoke_is_idempotent(self) -> None:
        await self.seed_node()
        already_finished_at = await self.seed_remote_exec_tasks("node-a")
        await self.seed_data_plane_resources("node-a")
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []

        async def readback(_provider: str, kind: str, resource_id: str) -> bool:
            return revoked.get(f"{kind}:{resource_id}", False)

        async def expire(_provider: str, kind: str, resource_id: str) -> None:
            async with self.factory() as observer:
                tasks = list(
                    (
                        await observer.execute(
                            select(RemoteExecTaskORM).where(
                                RemoteExecTaskORM.node_id == "node-a",
                                RemoteExecTaskORM.task_id.in_(
                                    ("rex-queued-node-a", "rex-running-node-a")
                                ),
                            )
                        )
                    ).scalars()
                )
                self.assertEqual(len(tasks), 2)
                self.assertTrue(all(task.status == "finished" for task in tasks))
                self.assertTrue(all(task.finished_at is not None for task in tasks))
                self.assertTrue(
                    all(
                        task.error
                        == "remote execution canceled by node lifecycle: identity_revoke"
                        for task in tasks
                    )
                )
            calls.append((kind, resource_id))
            revoked[f"{kind}:{resource_id}"] = True

        service = LifecycleService(
            LifecycleRepository(self.session),
            provider_expire=expire,
            provider_readback=readback,
        )
        first = await service.revoke_identity(
            "nid-node-a",
            actor="admin_user:alice",
            idempotency_key="revoke-nid-a",
        )
        repeated = await service.revoke_identity(
            "nid-node-a",
            actor="admin_user:mallory",
            idempotency_key="revoke-nid-a",
        )
        self.assertEqual(repeated.mutation_id, first.mutation_id)
        self.assertEqual(repeated.actor, "admin_user:alice")
        self.assertEqual(calls, [("identity", "101")])
        tasks = {
            task.task_id: task
            for task in (
                await self.session.execute(
                    select(RemoteExecTaskORM).where(
                        RemoteExecTaskORM.task_id.in_(
                            (
                                "rex-queued-node-a",
                                "rex-running-node-a",
                                "rex-finished-node-a",
                                "rex-other-node-a",
                            )
                        )
                    )
                )
            ).scalars()
        }
        reason = "remote execution canceled by node lifecycle: identity_revoke"
        for prefix in ("queued", "running"):
            task = tasks[f"rex-{prefix}-node-a"]
            self.assertEqual(task.status, "finished")
            self.assertEqual(task.error, reason)
            self.assertIsNotNone(task.finished_at)
        self.assertEqual(tasks["rex-finished-node-a"].error, "original result")
        self.assertEqual(
            tasks["rex-finished-node-a"].finished_at,
            already_finished_at,
        )
        self.assertEqual(tasks["rex-other-node-a"].status, "queued")
        data_plane = await self.session.scalar(
            select(NodeDataPlaneStatusORM).where(
                NodeDataPlaneStatusORM.node_id == "node-a"
            )
        )
        inventory = await self.session.scalar(
            select(ProviderInventoryORM).where(
                ProviderInventoryORM.provider_id == "node-a"
            )
        )
        self.assertFalse(data_plane.reported_up)
        self.assertFalse(data_plane.provider_verified_up)
        self.assertFalse(data_plane.consumer_verified_up)
        self.assertEqual(data_plane.provider_status, "disabled")
        self.assertIsNotNone(data_plane.stale_at)
        self.assertEqual(inventory.status, "unavailable")
        self.assertEqual(inventory.unavailable_reason, "overlay_identity_revoked")

    async def test_direct_identity_revoke_also_revokes_bound_enrollment(self) -> None:
        await self.seed_node()
        self.session.add(
            NetworkEnrollmentORM(
                enrollment_id="nenr-bound-node-a",
                node_id="node-a",
                provider="headscale",
                provider_key_id="202",
                binding_token_hash="b" * 64,
                state="bound",
                identity_id="nid-node-a",
                expires_at=datetime.utcnow() + timedelta(minutes=15),
                completed_at=datetime.utcnow(),
            )
        )
        await self.session.commit()
        revoked: dict[str, bool] = {}
        calls: list[tuple[str, str]] = []

        result = await self.service(revoked, calls).revoke_identity(
            "nid-node-a",
            actor="admin_user:alice",
            idempotency_key="revoke-bound-nid-a",
        )

        self.assertEqual(result.status, LifecycleMutationState.COMPLETED)
        self.assertEqual(calls, [("enrollment", "202"), ("identity", "101")])
        enrollment = await self.session.scalar(
            select(NetworkEnrollmentORM).where(
                NetworkEnrollmentORM.enrollment_id == "nenr-bound-node-a"
            )
        )
        self.assertIsNotNone(enrollment)
        self.assertEqual(enrollment.state, "revoked")
        identity = await self.session.scalar(
            select(NetworkIdentityORM).where(
                NetworkIdentityORM.identity_id == "nid-node-a"
            )
        )
        self.assertIsNotNone(identity)
        self.assertEqual(identity.state, "revoked")

    async def test_reconciliation_scan_selects_stale_rows_and_excludes_live_leases(self) -> None:
        await self.seed_node()
        mutation = await self.service({}, [])._prepare(
            resource_type="identity",
            resource_id="nid-node-a",
            operation=LifecycleOperation.IDENTITY_REVOKE,
            actor="admin_user:alice",
            idempotency_key="stale-lifecycle-scan",
        )
        row = await self.session.scalar(
            select(LifecycleMutationORM).where(
                LifecycleMutationORM.mutation_id == mutation.mutation_id
            )
        )
        assert row is not None
        row.updated_at = datetime.utcnow() - timedelta(minutes=10)
        await self.session.commit()
        repository = LifecycleRepository(self.session)
        ids = await repository.reconcilable_mutation_ids(
            now=datetime.utcnow(),
            stale_before=datetime.utcnow() - timedelta(seconds=30),
            limit=10,
        )
        self.assertEqual(ids, [mutation.mutation_id])

        row.lease_token = "live-replica"
        row.lease_expires_at = datetime.utcnow() + timedelta(minutes=5)
        await self.session.commit()
        self.assertEqual(
            await repository.reconcilable_mutation_ids(
                now=datetime.utcnow(),
                stale_before=datetime.utcnow() - timedelta(seconds=30),
                limit=10,
            ),
            [],
        )

    async def test_node_disable_revokes_bound_enrollment(self) -> None:
        await self.seed_node()
        self.session.add(
            NetworkEnrollmentORM(
                enrollment_id="nenr-bound-node-a",
                node_id="node-a",
                provider="headscale",
                provider_key_id="202",
                binding_token_hash="c" * 64,
                state="bound",
                identity_id="nid-node-a",
                expires_at=datetime.utcnow() + timedelta(minutes=15),
                completed_at=datetime.utcnow(),
            )
        )
        await self.session.commit()
        calls: list[tuple[str, str]] = []

        await self.service({}, calls).mutate_node(
            "node-a",
            operation=LifecycleOperation.NODE_DISABLE,
            actor="admin_user:alice",
            idempotency_key="disable-bound-enrollment",
        )

        self.assertEqual(calls, [("enrollment", "202"), ("identity", "101")])
