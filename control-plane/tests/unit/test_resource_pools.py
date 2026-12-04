"""Tests for normalized resource pools and node-owned capability APIs."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.api import create_app
from app.api.routes import resource_pools
from app.core.auth import create_jwt_token
from app.core.config import settings
from app.core.node_credentials import NodeCredentialManager
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.principal import NodePrincipal
from app.models.file import ProviderInventoryORM
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.node import NodeORM
from app.models.resource_pool import (
    NodeCapabilityORM,
    NodeCapabilityUpsert,
    ResourcePoolCreate,
    ResourcePoolMemberORM,
    ResourcePoolMemberUpsert,
    ResourcePoolType,
    ResourcePoolUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import (
    NodeCapabilityRepository,
    ResourcePoolMemberRepository,
    ResourcePoolRepository,
)
from app.services.provider_selection_service import ProviderSelectionService
from app.services.resource_pool_service import NodeNotFoundError, ResourcePoolService


class ResourcePoolServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = factory()
        self.node = NodeORM(
            node_id="node-a",
            name="Node A",
            ip_address="203.0.113.10",
            region="GB",
            status=NodeStatus.ACTIVE,
            roles="provider,relay",
            capabilities="http_range,chunked_transfer",
            tags="legacy,important",
        )
        self.session.add(self.node)
        await self.session.flush()

        self.pool_repo = ResourcePoolRepository(self.session)
        self.member_repo = ResourcePoolMemberRepository(self.session)
        self.capability_repo = NodeCapabilityRepository(self.session)
        self.service = ResourcePoolService(
            self.pool_repo,
            self.member_repo,
            self.capability_repo,
            NodeRepository(self.session),
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_pool_membership_and_capability_lifecycle_is_idempotent(self) -> None:
        pool = await self.service.create_pool(
            ResourcePoolCreate(
                name="UK compute",
                pool_type=ResourcePoolType.COMPUTE,
                scheduling_weight=180,
                metadata={"region": "GB"},
            )
        )
        self.assertTrue(pool.pool_id.startswith("pool_"))
        self.assertEqual(pool.pool_type, ResourcePoolType.COMPUTE)
        self.assertEqual(pool.metadata, {"region": "GB"})

        updated_pool = await self.service.update_pool(
            pool.pool_id,
            ResourcePoolUpdate(description="Burst compute", scheduling_weight=200),
        )
        self.assertIsNotNone(updated_pool)
        self.assertEqual(updated_pool.description, "Burst compute")
        self.assertEqual(updated_pool.scheduling_weight, 200)

        member = await self.service.upsert_member(
            pool.pool_id,
            "node-a",
            ResourcePoolMemberUpsert(priority=20, allocation_ratio=0.5),
        )
        self.assertEqual(member.priority, 20)
        member = await self.service.upsert_member(
            pool.pool_id,
            "node-a",
            ResourcePoolMemberUpsert(priority=80, allocation_ratio=0.75, metadata={"tier": "burst"}),
        )
        self.assertEqual(member.priority, 80)
        self.assertEqual(member.metadata, {"tier": "burst"})

        membership_count = await self.session.scalar(
            select(func.count()).select_from(ResourcePoolMemberORM)
        )
        self.assertEqual(membership_count, 1)

        capability = await self.service.upsert_capability(
            "node-a",
            ResourcePoolType.COMPUTE,
            "cpu.cores",
            NodeCapabilityUpsert(
                capacity_value=8,
                available_value=6,
                unit="cores",
                source="agent",
                attributes={"architecture": "amd64"},
                observed_at=datetime(2026, 7, 14, 2, 30, tzinfo=timezone.utc),
            ),
        )
        self.assertEqual(capability.available_value, 6)
        self.assertIsNone(capability.observed_at.tzinfo)
        capability = await self.service.upsert_capability(
            "node-a",
            ResourcePoolType.COMPUTE,
            "cpu.cores",
            NodeCapabilityUpsert(
                capacity_value=8,
                available_value=4,
                unit="cores",
                source="agent",
                attributes={"architecture": "amd64", "load1": 0.5},
            ),
        )
        self.assertEqual(capability.available_value, 4)
        self.assertEqual(capability.attributes["load1"], 0.5)

        capability_count = await self.session.scalar(
            select(func.count()).select_from(NodeCapabilityORM)
        )
        self.assertEqual(capability_count, 1)
        listed = await self.service.list_capabilities(
            "node-a",
            capability_type=ResourcePoolType.COMPUTE,
            enabled=True,
        )
        self.assertEqual([item.capability_key for item in listed], ["cpu.cores"])

        await self.session.refresh(self.node)
        self.assertEqual(self.node.roles, "provider,relay")
        self.assertEqual(self.node.capabilities, "http_range,chunked_transfer")
        self.assertEqual(self.node.tags, "legacy,important")

        self.assertTrue(
            await self.service.remove_capability(
                "node-a",
                ResourcePoolType.COMPUTE,
                "cpu.cores",
            )
        )
        self.assertTrue(await self.service.remove_member(pool.pool_id, "node-a"))
        self.assertTrue(await self.service.delete_pool(pool.pool_id))

    async def test_unknown_node_cannot_be_added_or_report_capabilities(self) -> None:
        pool = await self.service.create_pool(
            ResourcePoolCreate(name="Storage", pool_type=ResourcePoolType.STORAGE)
        )
        with self.assertRaises(NodeNotFoundError):
            await self.service.upsert_member(
                pool.pool_id,
                "missing-node",
                ResourcePoolMemberUpsert(),
            )
        with self.assertRaises(NodeNotFoundError):
            await self.service.upsert_capability(
                "missing-node",
                ResourcePoolType.STORAGE,
                "disk.bytes",
                NodeCapabilityUpsert(capacity_value=1),
            )

    async def test_transfer_provider_selection_honors_enabled_pool_membership(self) -> None:
        self.node.status = NodeStatus.HEALTHY
        node_b = NodeORM(
            node_id="node-b",
            name="Node B",
            ip_address="203.0.113.11",
            region="GB",
            status=NodeStatus.HEALTHY,
        )
        self.session.add(node_b)
        await self.session.flush()

        pool = await self.service.create_pool(
            ResourcePoolCreate(name="Transfer providers", pool_type=ResourcePoolType.STORAGE)
        )
        await self.service.upsert_member(
            pool.pool_id,
            "node-a",
            ResourcePoolMemberUpsert(enabled=True, allocation_ratio=1.0),
        )
        now = datetime.utcnow()
        self.session.add(
            NodeDataPlaneStatusORM(
                node_id="node-a",
                sequence=1,
                release_sha256="a" * 64,
                process_id=123,
                process_started_at_unix=1_700_000_000,
                server_received_at=now,
                modes_json='["provider"]',
                reported_up=True,
                provider_status="healthy",
                consumer_status="disabled",
                promotion_status="disabled",
                provider_verified_up=True,
                consumer_verified_up=False,
                promotion_verified_up=False,
                provider_verified_at=now,
            )
        )
        await self.session.flush()

        inventory = [
            ProviderInventoryORM(
                inventory_id="inv-node-a",
                provider_id="node-a",
                content_hash="sha256:" + "a" * 64,
                protocols="http_range",
                current_load=0.0,
                failure_count=0,
                success_count=0,
                reputation_score=1.0,
                status="available",
                declared_sequence=1,
                declared_release_sha256="a" * 64,
                declared_process_id=123,
                declared_process_started_at_unix=1_700_000_000,
            ),
            ProviderInventoryORM(
                inventory_id="inv-node-b",
                provider_id="node-b",
                content_hash="sha256:" + "a" * 64,
                protocols="http_range",
                current_load=0.0,
                failure_count=0,
                success_count=0,
                reputation_score=1.0,
                status="available",
                declared_sequence=1,
                declared_release_sha256="b" * 64,
                declared_process_id=123,
                declared_process_started_at_unix=1_700_000_000,
            ),
        ]
        selector = ProviderSelectionService(NodeRepository(self.session))
        scored, rejected = await selector.score_inventory_with_rejections(
            inventory,
            constraints={"resource_pool_id": pool.pool_id},
        )

        self.assertEqual([item.inventory.provider_id for item in scored], ["node-a"])
        self.assertEqual(
            [(item.inventory.provider_id, item.reason_code) for item in rejected],
            [("node-b", "resource_pool_mismatch")],
        )

        await self.service.update_pool(pool.pool_id, ResourcePoolUpdate(enabled=False))
        scored, rejected = await selector.score_inventory_with_rejections(
            inventory,
            constraints={"resource_pool_id": pool.pool_id},
        )
        self.assertEqual(scored, [])
        self.assertEqual({item.reason_code for item in rejected}, {"resource_pool_mismatch"})


class ResourcePoolSchemaTests(unittest.TestCase):
    def test_supported_resource_types_and_capacity_validation(self) -> None:
        self.assertEqual(
            {item.value for item in ResourcePoolType},
            {"compute", "storage", "egress", "relay", "custom"},
        )
        with self.assertRaises(ValidationError):
            NodeCapabilityUpsert(capacity_value=10, available_value=11)

    def test_openapi_exposes_admin_and_node_owned_contracts(self) -> None:
        schema = create_app().openapi()
        pool_security = schema["paths"]["/resource-pools/"]["post"]["security"]
        capability_security = schema["paths"][
            "/nodes/{node_id}/capabilities/{capability_type}/{capability_key}"
        ]["put"]["security"]

        self.assertEqual(pool_security, [{"ControlPlaneAPIKey": []}])
        self.assertEqual(capability_security, [{"NodeAccessToken": []}])


class ResourcePoolRouteOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_node_cannot_upsert_another_nodes_capability(self) -> None:
        service = SimpleNamespace(upsert_capability=AsyncMock())
        with self.assertRaises(HTTPException) as raised:
            await resource_pools.upsert_node_capability(
                node_id="node-b",
                capability_type=ResourcePoolType.RELAY,
                capability_key="wireguard",
                payload=NodeCapabilityUpsert(attributes={"reachable": True}),
                principal=NodePrincipal(node_id="node-a"),
                service=service,
            )

        self.assertEqual(raised.exception.status_code, 403)
        service.upsert_capability.assert_not_awaited()


class ResourcePoolAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_environment = settings.environment
        self.original_admin_keys = settings.api.api_keys
        self.original_node_keys = settings.api.node_api_keys
        self.original_node_credential_key = settings.node_credential.hmac_key
        settings.environment = "production"
        settings.api.api_keys = "resource-pool-admin-test"
        settings.api.node_api_keys = "enrollment-test"
        settings.node_credential.hmac_key = SecretStr(
            "resource-pool-node-token-key-123456789"
        )

        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.factory() as session:
            manager = NodeCredentialManager()
            token_a = manager.next_material("node-a")
            token_b = manager.next_material("node-b")
            session.add_all(
                [
                    NodeORM(
                        node_id="node-a",
                        name="Node A",
                        ip_address="203.0.113.10",
                        region="GB",
                        status=NodeStatus.ACTIVE,
                        access_token_hash=token_a.token_hash,
                        access_token_prefix=token_a.token_prefix,
                        access_token_version=token_a.version,
                    ),
                    NodeORM(
                        node_id="node-b",
                        name="Node B",
                        ip_address="203.0.113.11",
                        region="DE",
                        status=NodeStatus.ACTIVE,
                        access_token_hash=token_b.token_hash,
                        access_token_prefix=token_b.token_prefix,
                        access_token_version=token_b.version,
                    ),
                ]
            )
            await session.commit()
        self.node_tokens = {"node-a": token_a.token, "node-b": token_b.token}

        self.app = create_app()

        async def override_db():
            async with self.factory() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        self.app.dependency_overrides[get_db] = override_db
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()
        settings.environment = self.original_environment
        settings.api.api_keys = self.original_admin_keys
        settings.api.node_api_keys = self.original_node_keys
        settings.node_credential.hmac_key = self.original_node_credential_key

    async def test_admin_pool_crud_and_node_owned_capability_api(self) -> None:
        anonymous = await self.client.post(
            "/api/resource-pools/",
            json={"name": "Relay fleet", "pool_type": "relay"},
        )
        self.assertEqual(anonymous.status_code, 401)

        created = await self.client.post(
            "/api/resource-pools/",
            headers={"X-API-Key": "resource-pool-admin-test"},
            json={"name": "Relay fleet", "pool_type": "relay"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        pool_id = created.json()["pool_id"]

        duplicate = await self.client.post(
            "/api/resource-pools/",
            headers={"X-API-Key": "resource-pool-admin-test"},
            json={"name": "Relay fleet", "pool_type": "relay"},
        )
        self.assertEqual(duplicate.status_code, 409)

        member = await self.client.put(
            f"/api/resource-pools/{pool_id}/members/node-a",
            headers={"X-API-Key": "resource-pool-admin-test"},
            json={"priority": 50, "allocation_ratio": 0.5},
        )
        self.assertEqual(member.status_code, 200, member.text)
        self.assertEqual(member.json()["node_id"], "node-a")

        reported = await self.client.put(
            "/api/nodes/node-a/capabilities/relay/wireguard",
            headers={"X-Node-Token": self.node_tokens["node-a"]},
            json={
                "source": "agent",
                "attributes": {"reachable": True, "private_address": "10.0.0.2"},
            },
        )
        self.assertEqual(reported.status_code, 200, reported.text)
        self.assertEqual(reported.json()["capability_key"], "wireguard")

        cross_node = await self.client.put(
            "/api/nodes/node-b/capabilities/relay/wireguard",
            headers={"X-Node-Token": self.node_tokens["node-a"]},
            json={"source": "agent"},
        )
        self.assertEqual(cross_node.status_code, 403)

        listed = await self.client.get(
            "/api/nodes/node-a/capabilities?capability_type=relay",
            headers={"X-Node-Token": self.node_tokens["node-a"]},
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(len(listed.json()), 1)

        browser_token = create_jwt_token("admin", scope="admin_session")
        admin_listed = await self.client.get(
            "/api/nodes/node-a/capabilities?capability_type=relay",
            headers={"Authorization": f"Bearer {browser_token}"},
        )
        self.assertEqual(admin_listed.status_code, 401, admin_listed.text)

        persisted_admin_listed = await self.client.get(
            "/api/nodes/node-a/capabilities?capability_type=relay",
            headers={"X-API-Key": "resource-pool-admin-test"},
        )
        self.assertEqual(persisted_admin_listed.status_code, 200, persisted_admin_listed.text)
        self.assertEqual(len(persisted_admin_listed.json()), 1)


if __name__ == "__main__":
    unittest.main()
