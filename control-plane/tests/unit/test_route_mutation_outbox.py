"""Durable provider route mutation and reconciliation contracts."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import select

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import (
    NetworkIdentityORM,
    NetworkRouteMutationORM,
    NetworkRouteCreate,
    RouteMutationState,
    RouteState,
)
from app.models.node import NodeORM
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_service import (
    NetworkConflictError,
    NetworkRouteMutationError,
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


class RouteMutationOutboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(
            NodeORM(
                node_id="node-route-a",
                name="Route A",
                ip_address="203.0.113.40",
                region="JP",
                status=NodeStatus.HEALTHY,
            )
        )
        self.session.add(
            NetworkIdentityORM(
                identity_id="nid-route-outbox-a",
                node_id="node-route-a",
                provider="headscale",
                provider_node_id="501",
                bound_at=datetime.utcnow(),
                last_seen_at=datetime.utcnow(),
            )
        )
        await self.session.flush()
        self.service = NetworkService(
            NetworkRepository(self.session),
            NodeRepository(self.session),
            allow_unmanaged_route_advertisement=True,
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def _route(self, prefix: str = "10.50.0.0/24"):
        return await self.service.create_route(
            NetworkRouteCreate(
                prefix=prefix,
                site_id="site-a",
                advertiser_node_id="node-route-a",
            )
        )

    async def test_pending_is_durable_before_publish_and_key_is_idempotent(self) -> None:
        route = await self._route()
        calls = 0

        async def publish(_provider, _provider_node_id, prefix, enabled):
            nonlocal calls
            calls += 1
            other = async_sessionmaker(self.engine, expire_on_commit=False)()
            try:
                rows = await NetworkRepository(other).route_mutations(route_id=route.route_id)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].status, RouteMutationState.PENDING.value)
            finally:
                await other.close()
            return [prefix] if enabled else []

        approved = await self.service.set_route_state(
            route.route_id,
            RouteState.APPROVED,
            actor="operator",
            publisher=publish,
            idempotency_key="route-approve-0001",
        )
        repeated = await self.service.set_route_state(
            route.route_id,
            RouteState.APPROVED,
            actor="operator",
            publisher=publish,
            idempotency_key="route-approve-0001",
        )
        self.assertEqual(approved.state, RouteState.APPROVED)
        self.assertEqual(repeated.state, RouteState.APPROVED)
        self.assertEqual(calls, 1)
        mutations = await self.service.list_route_mutations(route_id=route.route_id)
        self.assertEqual(len(mutations), 1)
        self.assertEqual(mutations[0].status, RouteMutationState.COMPLETED)
        self.assertIsNotNone(mutations[0].provider_revision)

    async def test_provider_failure_requires_readback_without_local_state_change(self) -> None:
        route = await self._route()

        async def publish(_provider, _provider_node_id, _prefix, _enabled):
            raise RuntimeError("provider unavailable")

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=publish,
                idempotency_key="route-provider-fail-0001",
            )
        self.assertIsNotNone(raised.exception.mutation_id)
        current = (await self.service.list_routes(limit=10))[0]
        self.assertEqual(current.state, RouteState.PENDING)
        mutation = await self.service.get_route_mutation(raised.exception.mutation_id or "")
        self.assertEqual(mutation.status, RouteMutationState.RECONCILIATION_REQUIRED)
        self.assertEqual(mutation.error_code, "provider_outcome_unknown")
        with self.assertRaises(NetworkConflictError):
            await self.service.set_route_state(
                route.route_id,
                RouteState.REJECTED,
                actor="operator",
                idempotency_key="route-reject-after-unknown-provider-outcome",
            )

    async def test_lifecycle_withdraw_supersedes_unpublished_approval(self) -> None:
        route = await self._route()
        published = []

        async def publish(_provider, _provider_node_id, prefix, enabled):
            published.append((prefix, enabled))
            return [prefix] if enabled else []

        _route_row, mutation = await self.service._prepare_route_mutation(
            route.route_id,
            RouteState.APPROVED,
            actor="operator",
            publisher=publish,
            idempotency_key="approval-before-node-revoke",
        )
        route_row = await self.service.repo.route(route.route_id, for_update=True)
        route_row.state = RouteState.WITHDRAWN.value
        identity = await self.service.repo.identity_for_provider_node(
            "headscale", "501"
        )
        identity.state = "revocation_pending"
        await self.session.commit()

        settled = await self.service.reconcile_route_mutation(
            mutation.mutation_id,
            actor="system:lifecycle",
            publisher=publish,
            readback=lambda *_args: None,  # type: ignore[arg-type]
        )

        self.assertEqual(settled.status, RouteMutationState.SUPERSEDED)
        self.assertEqual(settled.error_code, "route_authority_revoked")
        self.assertEqual(published, [])
        guard = await self.service.repo.lock_route_mutation(route.route_id)
        self.assertIsNone(guard.active_mutation_id)
        await self.session.commit()
        recovered = await self.service.repo.recover_route_mutation(
            mutation.mutation_id,
            RouteMutationState.RECONCILIATION_REQUIRED.value,
            error_code="stale-recovery-must-not-revive",
            error_message="stale recovery",
            clear_guard=False,
        )
        self.assertTrue(recovered)
        terminal = await self.service.repo.route_mutation(mutation.mutation_id)
        self.assertEqual(terminal.status, RouteMutationState.SUPERSEDED.value)
        self.assertEqual(terminal.error_code, "route_authority_revoked")

    async def test_timeout_after_provider_apply_is_read_back_without_republish(self) -> None:
        route = await self._route()
        approved_routes: set[str] = set()
        publish_calls = 0

        async def timeout_after_apply(_provider, _provider_node_id, prefix, enabled):
            nonlocal publish_calls
            publish_calls += 1
            if enabled:
                approved_routes.add(prefix)
            else:
                approved_routes.discard(prefix)
            raise TimeoutError("response lost after provider applied the route")

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=timeout_after_apply,
                idempotency_key="route-provider-timeout-after-apply",
            )
        mutation_id = raised.exception.mutation_id or ""
        mutation = await self.service.get_route_mutation(mutation_id)
        self.assertEqual(mutation.status, RouteMutationState.RECONCILIATION_REQUIRED)
        self.assertEqual(mutation.error_code, "provider_outcome_unknown")

        async def readback(_provider, _provider_node_id, _prefix):
            return sorted(approved_routes)

        reconciled = await self.service.reconcile_route_mutation(
            mutation_id,
            actor="reconciler",
            publisher=timeout_after_apply,
            readback=readback,
        )

        self.assertEqual(reconciled.status, RouteMutationState.COMPLETED)
        self.assertEqual(publish_calls, 1)
        current = (await self.service.list_routes(limit=10))[0]
        self.assertEqual(current.state, RouteState.APPROVED)

    async def test_unknown_provider_outcome_cannot_replay_without_readback(self) -> None:
        route = await self._route()
        publish_calls = 0

        async def unavailable(_provider, _provider_node_id, _prefix, _enabled):
            nonlocal publish_calls
            publish_calls += 1
            raise RuntimeError("provider transport unavailable")

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=unavailable,
                idempotency_key="route-provider-unknown-no-readback",
            )

        with self.assertRaises(NetworkRouteMutationError) as reconciled:
            await self.service.reconcile_route_mutation(
                raised.exception.mutation_id or "",
                actor="reconciler",
                publisher=unavailable,
                readback=None,
            )

        self.assertEqual(reconciled.exception.error_code, "provider_readback_failed")
        self.assertEqual(publish_calls, 1)

    async def test_reconciliation_row_lease_blocks_duplicate_provider_calls(self) -> None:
        route = await self._route()

        async def unavailable(_provider, _provider_node_id, _prefix, _enabled):
            raise RuntimeError("provider transport unavailable")

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=unavailable,
                idempotency_key="route-lease-block-0001",
            )
        mutation_id = raised.exception.mutation_id or ""
        row = await self.session.scalar(
            select(NetworkRouteMutationORM).where(
                NetworkRouteMutationORM.mutation_id == mutation_id
            )
        )
        assert row is not None
        now = datetime.utcnow()
        claimed = await NetworkRepository(self.session).claim_route_mutation(
            mutation_id,
            lease_token="other-replica",
            now=now,
            lease_expires_at=now + timedelta(minutes=5),
        )
        self.assertTrue(claimed)
        await self.session.commit()

        readback_calls = 0

        async def readback(_provider, _provider_node_id, _prefix):
            nonlocal readback_calls
            readback_calls += 1
            return []

        with self.assertRaises(NetworkConflictError):
            await self.service.reconcile_route_mutation(
                mutation_id,
                actor="second-replica",
                publisher=unavailable,
                readback=readback,
            )
        self.assertEqual(readback_calls, 0)

    async def test_expired_reconciliation_lease_is_reclaimed(self) -> None:
        route = await self._route()
        observed: set[str] = set()

        async def unavailable(_provider, _provider_node_id, prefix, enabled):
            if enabled:
                observed.add(prefix)
            return sorted(observed)

        # First call leaves the durable mutation in reconciliation_required.
        async def fail_once(*args):
            raise RuntimeError("temporary provider outage")

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=fail_once,
                idempotency_key="route-lease-expired-0001",
            )
        mutation_id = raised.exception.mutation_id or ""
        row = await self.session.scalar(
            select(NetworkRouteMutationORM).where(
                NetworkRouteMutationORM.mutation_id == mutation_id
            )
        )
        assert row is not None
        row.lease_token = "dead-replica"
        row.lease_expires_at = datetime.utcnow() - timedelta(seconds=1)
        row.updated_at = datetime.utcnow() - timedelta(minutes=10)
        await self.session.commit()

        async def readback(_provider, _provider_node_id, prefix):
            return sorted(observed)

        result = await self.service.reconcile_route_mutation(
            mutation_id,
            actor="reclaimer",
            publisher=unavailable,
            readback=readback,
        )
        self.assertEqual(result.status, RouteMutationState.COMPLETED)
        self.assertEqual(observed, {route.prefix})

    async def test_readback_mismatch_requires_reconciliation_and_keeps_guard(self) -> None:
        route = await self._route()

        async def mismatch(_provider, _provider_node_id, _prefix, _enabled):
            return []

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=mismatch,
                idempotency_key="route-mismatch-0001",
            )
        mutation = await self.service.get_route_mutation(raised.exception.mutation_id or "")
        self.assertEqual(mutation.status, RouteMutationState.RECONCILIATION_REQUIRED)
        self.assertEqual(mutation.error_code, "provider_readback_mismatch")
        with self.assertRaises(NetworkConflictError):
            await self.service.set_route_state(
                route.route_id,
                RouteState.REJECTED,
                actor="operator",
                idempotency_key="route-reject-while-inflight",
            )

    async def test_provider_success_then_database_failure_does_not_double_publish(self) -> None:
        route = await self._route()
        failing_repo = CommitFailRepository(self.session, fail_on=3)
        self.service.repo = failing_repo
        publish_calls = 0

        async def publish(_provider, _provider_node_id, prefix, enabled):
            nonlocal publish_calls
            publish_calls += 1
            return [prefix] if enabled else []

        with self.assertRaises(NetworkRouteMutationError) as raised:
            await self.service.set_route_state(
                route.route_id,
                RouteState.APPROVED,
                actor="operator",
                publisher=publish,
                idempotency_key="route-db-fail-0001",
            )
        mutation_id = raised.exception.mutation_id
        self.assertIsNotNone(mutation_id)
        self.service.repo = NetworkRepository(self.session)
        mutation = await self.service.get_route_mutation(mutation_id or "")
        self.assertEqual(mutation.status, RouteMutationState.RECONCILIATION_REQUIRED)
        self.assertEqual(mutation.error_code, "database_commit_failed")
        self.assertIsNotNone(mutation.provider_applied_at)
        current = (await self.service.list_routes(limit=10))[0]
        self.assertEqual(current.state, RouteState.PENDING)

        async def readback(_provider, _provider_node_id, prefix):
            return [prefix]

        reconciled = await self.service.reconcile_route_mutation(
            mutation_id or "",
            actor="reconciler",
            publisher=publish,
            readback=readback,
        )
        self.assertEqual(reconciled.status, RouteMutationState.COMPLETED)
        self.assertEqual(publish_calls, 1)
        current = (await self.service.list_routes(limit=10))[0]
        self.assertEqual(current.state, RouteState.APPROVED)

    async def test_approve_withdraw_and_reject_mutations_are_auditable(self) -> None:
        route = await self._route()
        approved_routes: set[str] = set()

        async def publish(_provider, _provider_node_id, prefix, enabled):
            if enabled:
                approved_routes.add(prefix)
            else:
                approved_routes.discard(prefix)
            return sorted(approved_routes)

        for index, state in enumerate(
            (
                RouteState.APPROVED,
                RouteState.WITHDRAWN,
                RouteState.APPROVED,
                RouteState.REJECTED,
            )
        ):
            result = await self.service.set_route_state(
                route.route_id,
                state,
                actor="operator",
                publisher=publish,
                idempotency_key=f"route-lifecycle-{index}",
            )
            self.assertEqual(result.state, state)
        rows = list(reversed(await self.service.list_route_mutations(route_id=route.route_id)))
        self.assertEqual(
            [row.operation for row in rows],
            ["approve", "withdraw", "approve", "reject"],
        )
        self.assertTrue(all(row.status == RouteMutationState.COMPLETED for row in rows))

    async def test_completed_route_drift_creates_fresh_durable_repairs(self) -> None:
        route = await self._route()
        provider_routes: set[str] = set()
        publish_calls = 0

        async def publish(_provider, _provider_node_id, prefix, enabled):
            nonlocal publish_calls
            publish_calls += 1
            if enabled:
                provider_routes.add(prefix)
            else:
                provider_routes.discard(prefix)
            return sorted(provider_routes)

        async def readback(_provider, _provider_node_id, _prefix):
            return sorted(provider_routes)

        await self.service.set_route_state(
            route.route_id,
            RouteState.APPROVED,
            actor="operator",
            publisher=publish,
            idempotency_key="route-initial-approval",
        )
        provider_routes.clear()
        first = await self.service.verify_route_authority(
            route.route_id,
            actor="system:route-authority-reconciler",
            publisher=publish,
            readback=readback,
        )
        self.assertEqual(first["status"], "repaired")
        self.assertEqual(provider_routes, {route.prefix})

        consistent = await self.service.verify_route_authority(
            route.route_id,
            actor="system:route-authority-reconciler",
            publisher=publish,
            readback=readback,
        )
        self.assertEqual(consistent["status"], "consistent")

        # The same external drift may recur. It must create another outbox
        # row instead of treating the earlier completed repair as idempotent.
        provider_routes.clear()
        second = await self.service.verify_route_authority(
            route.route_id,
            actor="system:route-authority-reconciler",
            publisher=publish,
            readback=readback,
        )
        self.assertEqual(second["status"], "repaired")
        rows = await self.service.list_route_mutations(route_id=route.route_id)
        self.assertEqual(len(rows), 3)
        self.assertEqual(publish_calls, 3)
        self.assertNotEqual(first["mutation_id"], second["mutation_id"])
        self.assertTrue(all(row.status == RouteMutationState.COMPLETED for row in rows))


if __name__ == "__main__":
    unittest.main()
