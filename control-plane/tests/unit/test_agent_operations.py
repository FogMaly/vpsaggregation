"""External Agent intent, idempotency, and independent approval tests."""
from __future__ import annotations

import unittest
from unittest.mock import patch
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.agent_operation import (
    AgentIntentBudgetORM,
    AgentIntentCreate,
    AgentOperationState,
)
from app.models.network import NetworkIdentityORM, NetworkPolicyRule, NetworkRouteCreate, RouteState
from app.models.node import NodeORM
from app.repositories.agent_operation_repo import AgentOperationRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.agent_operation_service import (
    AgentOperationBudgetExceeded,
    AgentOperationConflict,
    AgentOperationNotFound,
    AgentOperationService,
)
from app.services.network_service import NetworkService


class AgentOperationServiceTests(unittest.IsolatedAsyncioTestCase):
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
            ]
        )
        await self.session.flush()
        self.network = NetworkService(
            NetworkRepository(self.session),
            NodeRepository(self.session),
            allow_unmanaged_route_advertisement=True,
        )
        self.service = AgentOperationService(
            AgentOperationRepository(self.session), self.network
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    @staticmethod
    def diagnosis(*, key: str = "diag-0001", reason: str = "Investigate relay use"):
        return AgentIntentCreate(
            kind="diagnosis",
            parameters={"surfaces": ["links"], "node_ids": ["node-a"]},
            reason=reason,
            idempotency_key=key,
        )

    async def test_idempotency_is_per_agent_and_rejects_payload_reuse(self) -> None:
        first = await self.service.propose("agent-a", self.diagnosis())
        repeated = await self.service.propose("agent-a", self.diagnosis())
        other_agent = await self.service.propose("agent-b", self.diagnosis())

        self.assertEqual(first.operation_id, repeated.operation_id)
        self.assertNotEqual(first.operation_id, other_agent.operation_id)
        with self.assertRaises(AgentOperationConflict):
            await self.service.propose(
                "agent-a", self.diagnosis(reason="Investigate a different network issue")
            )

    async def test_agent_can_only_read_its_own_operation(self) -> None:
        operation = await self.service.propose("agent-a", self.diagnosis())
        fetched = await self.service.get(operation.operation_id, agent_id="agent-a")
        self.assertEqual(fetched.operation_id, operation.operation_id)
        with self.assertRaises(AgentOperationNotFound):
            await self.service.get(operation.operation_id, agent_id="agent-b")

    async def test_hourly_budget_keeps_idempotent_retries_available(self) -> None:
        with patch("app.services.agent_operation_service.agent_api_settings.intents_per_hour", 1):
            first = await self.service.propose("agent-a", self.diagnosis())
            repeated = await self.service.propose("agent-a", self.diagnosis())
            self.assertEqual(first.operation_id, repeated.operation_id)
            with self.assertRaises(AgentOperationBudgetExceeded):
                await self.service.propose(
                    "agent-a",
                    self.diagnosis(key="diag-0002", reason="Investigate another bounded issue"),
                )
        budget = await self.session.scalar(
            select(AgentIntentBudgetORM).where(
                AgentIntentBudgetORM.agent_id == "agent-a"
            )
        )
        self.assertIsNotNone(budget)
        self.assertEqual(budget.used, 1)

    async def test_hourly_budget_is_shared_between_database_sessions(self) -> None:
        with patch("app.services.agent_operation_service.agent_api_settings.intents_per_hour", 1):
            await self.service.propose("agent-shared", self.diagnosis())
            await self.session.commit()

            other_session = async_sessionmaker(self.engine, expire_on_commit=False)()
            try:
                other_service = AgentOperationService(
                    AgentOperationRepository(other_session)
                )
                with self.assertRaises(AgentOperationBudgetExceeded):
                    await other_service.propose(
                        "agent-shared",
                        self.diagnosis(
                            key="diag-0002",
                            reason="Investigate another bounded issue",
                        ),
                    )
            finally:
                await other_session.close()

    async def test_route_change_needs_admin_approval_and_cannot_repeat(self) -> None:
        self.session.add(
            NetworkIdentityORM(
                identity_id="nid-route-a",
                node_id="node-a",
                provider="headscale",
                provider_node_id="401",
                bound_at=datetime.utcnow(),
                last_seen_at=datetime.utcnow(),
            )
        )
        await self.session.flush()

        async def publish(_provider, _provider_node_id, prefix, enabled):
            return [prefix] if enabled else []

        self.network.route_publisher = publish
        route = await self.network.create_route(
            NetworkRouteCreate(
                prefix="10.20.0.0/24",
                site_id="site-a",
                advertiser_node_id="node-a",
            )
        )
        operation = await self.service.propose(
            "agent-a",
            AgentIntentCreate(
                kind="route_change",
                target_id=route.route_id,
                parameters={"state": "approved"},
                reason="Approve the validated site route",
                idempotency_key="route-0001",
            ),
        )
        self.assertEqual(operation.state, AgentOperationState.PENDING)
        approved = await self.service.approve(operation.operation_id, actor="admin-alice")
        self.assertEqual(approved.state, AgentOperationState.COMPLETED)
        self.assertEqual(approved.result["state"], RouteState.APPROVED.value)
        with self.assertRaises(AgentOperationConflict):
            await self.service.approve(operation.operation_id, actor="admin-bob")

    async def test_policy_intent_only_creates_a_candidate(self) -> None:
        payload = {
            "name": "storage-access",
            "groups": {"group:storage-operators": ["alice@"]},
            "tag_owners": {"tag:storage": ["alice@"]},
            "rules": [
                NetworkPolicyRule(
                    subjects=["group:storage-operators"],
                    destinations=["tag:storage"],
                    ports=["tcp:443"],
                ).model_dump(mode="json")
            ],
        }
        operation = await self.service.propose(
            "agent-a",
            AgentIntentCreate(
                kind="policy_propose",
                target_id="storage-access",
                parameters=payload,
                reason="Create a least privilege storage candidate",
                idempotency_key="policy-0001",
            ),
        )
        completed = await self.service.approve(operation.operation_id, actor="admin-alice")
        self.assertEqual(completed.state, AgentOperationState.COMPLETED)
        policies = await self.network.list_policies()
        self.assertEqual(len(policies), 1)
        self.assertEqual(policies[0].state.value, "candidate")

    async def test_execution_failure_is_recorded_without_partial_route_change(self) -> None:
        self.session.add(
            NetworkIdentityORM(
                identity_id="nid-route-a",
                node_id="node-a",
                provider="headscale",
                provider_node_id="402",
                bound_at=datetime.utcnow(),
                last_seen_at=datetime.utcnow(),
            )
        )
        await self.session.flush()

        async def publish(_provider, _provider_node_id, prefix, enabled):
            return [prefix] if enabled else []

        self.network.route_publisher = publish
        first = await self.network.create_route(
            NetworkRouteCreate(
                prefix="10.30.0.0/24",
                site_id="site-a",
                advertiser_node_id="node-a",
            )
        )
        await self.network.approve_route(first.route_id, actor="admin-alice")
        conflict = await self.network.create_route(
            NetworkRouteCreate(
                prefix="10.30.0.128/25",
                site_id="site-b",
                advertiser_node_id="node-b",
            )
        )
        operation = await self.service.propose(
            "agent-a",
            AgentIntentCreate(
                kind="route_change",
                target_id=conflict.route_id,
                parameters={"state": "approved"},
                reason="Approve a route after overlap validation",
                idempotency_key="route-0002",
            ),
        )
        failed = await self.service.approve(operation.operation_id, actor="admin-alice")
        self.assertEqual(failed.state, AgentOperationState.FAILED)
        self.assertEqual(failed.error_code, "NetworkConflictError")
        route = (await self.network.list_routes(limit=10))[0]
        by_id = {item.route_id: item for item in await self.network.list_routes(limit=10)}
        self.assertEqual(by_id[conflict.route_id].state, RouteState.PENDING)

    async def test_cancelled_operation_cannot_be_approved(self) -> None:
        operation = await self.service.propose("agent-a", self.diagnosis())
        cancelled = await self.service.cancel(operation.operation_id, actor="admin-alice")
        self.assertEqual(cancelled.state, AgentOperationState.CANCELLED)
        with self.assertRaises(AgentOperationConflict):
            await self.service.approve(operation.operation_id, actor="admin-bob")
