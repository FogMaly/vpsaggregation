"""Budget, claim, evidence, and explanation tests for active network probes."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import NetworkIdentityORM
from app.models.network_probe import (
    NetworkPathTransitionORM,
    NetworkProbeBudgetORM,
    NetworkProbeResultReport,
    NetworkProbeSampleORM,
    NetworkProbeTaskCreate,
    NetworkProbeTaskORM,
)
from app.models.node import NodeORM
from app.repositories.network_probe_repo import NetworkProbeRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_probe_service import (
    NetworkProbeAuthorization,
    NetworkProbeBudgetExceeded,
    NetworkProbeConflict,
    NetworkProbeNotFound,
    NetworkProbeService,
)


class NetworkProbeServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all(
            [
                NodeORM(
                    node_id="node-a",
                    name="Node A",
                    ip_address="203.0.113.10",
                    region="JP",
                    status=NodeStatus.HEALTHY,
                ),
                NodeORM(
                    node_id="node-b",
                    name="Node B",
                    ip_address="203.0.113.11",
                    region="DE",
                    status=NodeStatus.HEALTHY,
                ),
                NetworkIdentityORM(
                    identity_id="nid-a",
                    node_id="node-a",
                    provider="headscale",
                    provider_node_id="101",
                    addresses_json='["100.64.0.1"]',
                    state="bound",
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
                NetworkIdentityORM(
                    identity_id="nid-b",
                    node_id="node-b",
                    provider="headscale",
                    provider_node_id="102",
                    addresses_json='["100.64.0.2"]',
                    state="bound",
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
            ]
        )
        await self.session.flush()
        self.repo = NetworkProbeRepository(self.session)
        self.service = NetworkProbeService(
            self.repo,
            NetworkRepository(self.session),
            NodeRepository(self.session),
        )
        self.now = datetime.utcnow().replace(microsecond=0)

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def create_task(self, suffix: str = "first"):
        return await self.service.create_task(
            NetworkProbeTaskCreate(
                source_node_id="node-a",
                target_node_id="node-b",
                packet_count=3,
                mtu_probe_sizes=[1200, 1280],
                idempotency_key=f"probe-test-{suffix}",
            ),
            actor="admin:test",
            now=self.now,
        )

    async def test_task_freezes_only_verified_overlay_target_and_budget_is_idempotent(self):
        created = await self.create_task()
        repeated = await self.create_task()
        self.assertEqual(repeated.task_id, created.task_id)
        task = await self.repo.task(created.task_id)
        self.assertEqual(task.target_address, "100.64.0.2")
        self.assertEqual(task.target_provider_node_id, "102")
        self.assertEqual(task.budget_cost, 10)
        self.assertEqual(
            await self.session.scalar(select(func.count()).select_from(NetworkProbeTaskORM)), 1
        )
        budget = await self.session.scalar(select(NetworkProbeBudgetORM))
        self.assertEqual(budget.used_cost, 10)

    async def test_budget_spend_and_claim_are_atomic_conditional_updates(self):
        created = await self.create_task()
        first = await self.service.claim("node-a", now=self.now + timedelta(seconds=1))
        second = await self.service.claim("node-a", now=self.now + timedelta(seconds=1))
        self.assertEqual(first.task_id, created.task_id)
        self.assertIsNone(second)
        self.assertNotIn("node-b", first.model_dump_json())

        budget = await self.session.scalar(select(NetworkProbeBudgetORM))
        self.assertFalse(await self.repo.spend_budget(budget.budget_id, 51, self.now))
        self.assertEqual(budget.used_cost, 10)

    async def test_claim_invalidates_task_when_target_binding_changed(self):
        created = await self.create_task()
        identity = await self.session.scalar(
            select(NetworkIdentityORM).where(NetworkIdentityORM.identity_id == "nid-b")
        )
        identity.state = "revoked"
        await self.session.flush()
        self.assertIsNone(await self.service.claim("node-a", now=self.now + timedelta(seconds=1)))
        task = await self.repo.task(created.task_id)
        self.assertEqual(task.state, "expired")
        self.assertEqual(task.error_code, "identity_not_active")

    async def test_submit_rejects_wrong_claim_and_unapproved_mtu(self):
        created = await self.create_task()
        claim = await self.service.claim("node-a", now=self.now + timedelta(seconds=1))
        base = {
            "observed_at": (self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
            "path_type": "direct",
            "ping_attempts": 3,
            "ping_replies": 3,
            "direct_replies": 3,
            "successful": True,
        }
        with self.assertRaises(NetworkProbeAuthorization):
            await self.service.submit(
                "node-a",
                created.task_id,
                NetworkProbeResultReport(claim_token="wrong-token-is-long-enough-for-schema-123", **base),
                now=self.now + timedelta(seconds=3),
            )
        with self.assertRaises(NetworkProbeConflict):
            await self.service.submit(
                "node-a",
                created.task_id,
                NetworkProbeResultReport(
                    claim_token=claim.claim_token,
                    mtu_successful_sizes=[1400],
                    **base,
                ),
                now=self.now + timedelta(seconds=3),
            )

    async def test_time_series_records_nat_evidence_and_path_switches(self):
        first_created = await self.create_task("relay")
        first_claim = await self.service.claim("node-a", now=self.now + timedelta(seconds=1))
        relay = await self.service.submit(
            "node-a",
            first_created.task_id,
            NetworkProbeResultReport(
                claim_token=first_claim.claim_token,
                observed_at=(self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
                path_type="relay",
                relay_region="fra",
                rtt_ms=80,
                jitter_ms=4,
                packet_loss_pct=0,
                mtu=1280,
                nat_mapping_v4="198.51.100.10:41641",
                mapping_varies_by_destination=True,
                udp_available=True,
                ipv4_available=True,
                ipv6_available=False,
                preferred_relay="fra",
                ping_attempts=3,
                ping_replies=3,
                relay_replies=3,
                mtu_successful_sizes=[1200, 1280],
                path_sequence=["relay", "relay", "relay"],
                successful=True,
            ),
            now=self.now + timedelta(seconds=3),
        )
        self.assertEqual(relay.reason_code, "endpoint_dependent_nat")

        self.now += timedelta(seconds=10)
        second_created = await self.create_task("direct")
        second_claim = await self.service.claim("node-a", now=self.now + timedelta(seconds=1))
        direct = await self.service.submit(
            "node-a",
            second_created.task_id,
            NetworkProbeResultReport(
                claim_token=second_claim.claim_token,
                observed_at=(self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
                path_type="direct",
                endpoint="203.0.113.11:41641",
                rtt_ms=31,
                jitter_ms=2,
                packet_loss_pct=0,
                mtu=1280,
                ping_attempts=3,
                ping_replies=3,
                direct_replies=2,
                relay_replies=1,
                mtu_successful_sizes=[1200, 1280],
                path_sequence=["relay", "direct", "direct"],
                successful=True,
            ),
            now=self.now + timedelta(seconds=3),
        )
        self.assertEqual(direct.reason_code, "nat_traversal_converged")
        repeated = await self.service.submit(
            "node-a",
            second_created.task_id,
            NetworkProbeResultReport(
                claim_token=second_claim.claim_token,
                observed_at=(self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
                path_type="direct",
                ping_attempts=3,
                ping_replies=3,
                direct_replies=3,
                successful=True,
            ),
            now=self.now + timedelta(seconds=4),
        )
        self.assertEqual(repeated.sample_id, direct.sample_id)
        with self.assertRaises(NetworkProbeAuthorization):
            await self.service.submit(
                "node-a",
                second_created.task_id,
                NetworkProbeResultReport(
                    claim_token="wrong-token-is-long-enough-for-schema-123",
                    observed_at=(self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
                    successful=False,
                ),
                now=self.now + timedelta(seconds=4),
            )
        series = await self.service.time_series(
            "node-a", "node-b", since=None, until=None, limit=100
        )
        self.assertEqual([item.path_type.value for item in series.samples], ["relay", "direct"])
        self.assertGreaterEqual(len(series.transitions), 2)
        explanation = await self.service.path_explanation("node-a", "node-b")
        self.assertEqual(explanation.current_path.value, "direct")
        self.assertIn("NAT traversal", explanation.explanation)
        self.assertEqual(
            await self.session.scalar(select(func.count()).select_from(NetworkProbeSampleORM)), 2
        )
        self.assertGreaterEqual(
            await self.session.scalar(select(func.count()).select_from(NetworkPathTransitionORM)), 2
        )

        # A completed task remains idempotent only for its owning node.
        with self.assertRaises(NetworkProbeNotFound):
            await self.service.submit(
                "node-b",
                second_created.task_id,
                NetworkProbeResultReport(
                    claim_token="wrong-token-is-long-enough-for-schema-123",
                    observed_at=(self.now + timedelta(seconds=2)).replace(tzinfo=timezone.utc),
                    successful=False,
                    ping_attempts=0,
                    ping_replies=0,
                ),
                now=self.now + timedelta(seconds=3),
            )

    async def test_expired_task_cannot_be_claimed(self):
        await self.service.create_task(
            NetworkProbeTaskCreate(
                source_node_id="node-a",
                target_node_id="node-b",
                ttl_seconds=30,
                idempotency_key="probe-test-expired",
            ),
            actor="admin:test",
            now=self.now,
        )
        self.assertIsNone(await self.service.claim("node-a", now=self.now + timedelta(seconds=31)))


if __name__ == "__main__":
    unittest.main()
