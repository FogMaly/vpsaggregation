"""Node bearer credentials are one-time-disclosed and non-replayable from SQL rows."""
from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.node_credentials import NodeCredentialManager
from app.models.node import NodeCreate
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import ProviderInventoryORM
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.node_service import NodeService


class NodeCredentialServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.repository = NodeRepository(self.session)
        self.manager = NodeCredentialManager("node-credential-test-key-123456789012345")
        self.service = NodeService(
            self.repository,
            EventRepository(self.session),
            credential_manager=self.manager,
        )

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_registration_stores_only_keyed_material_and_returns_token_once(self) -> None:
        registered = await self.service.register_node(
            NodeCreate(
                node_id="node-a",
                name="Node A",
                ip_address="203.0.113.10",
                region="JP",
            )
        )
        row = await self.repository.get_by_node_id("node-a")
        assert row is not None

        self.assertTrue(registered.access_token.startswith("vpsn.v1."))
        self.assertFalse(hasattr(row, "access_token"))
        self.assertEqual(row.access_token_hash, self.manager.token_hash(registered.access_token))
        self.assertEqual(row.access_token_prefix, self.manager.token_prefix(registered.access_token))
        self.assertNotIn(registered.access_token, row.access_token_hash or "")
        self.assertEqual(await self.service.get_node_token("node-a"), "")
        self.assertEqual(
            await self.service.resolve_node_id_by_token(registered.access_token),
            "node-a",
        )

    async def test_reset_invalidates_old_token_and_clears_legacy_ciphertext(self) -> None:
        registered = await self.service.register_node(
            NodeCreate(node_id="node-b", name="Node B", ip_address="", region="--")
        )
        now = datetime.utcnow()
        self.session.add(
            NodeDataPlaneStatusORM(
                node_id="node-b",
                sequence=1,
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
                inventory_id="inv-node-b",
                provider_id="node-b",
                content_hash="sha256:" + "b" * 64,
                status="available",
                declared_sequence=1,
                declared_release_sha256="a" * 64,
                declared_process_id=123,
                declared_process_started_at_unix=1,
            )
        )
        await self.session.flush()
        with patch.object(
            self.repository,
            "get_by_node_id_for_update",
            wraps=self.repository.get_by_node_id_for_update,
        ) as locked_lookup:
            reset = await self.service.reset_node_token("node-b")
        locked_lookup.assert_awaited_once_with("node-b")
        assert reset is not None
        row = await self.repository.get_by_node_id("node-b")
        assert row is not None

        self.assertNotEqual(reset, registered.access_token)
        self.assertEqual(row.access_token_version, 2)
        self.assertIsNone(row.access_token_legacy_ciphertext)
        self.assertIsNone(
            await self.service.resolve_node_id_by_token(registered.access_token)
        )
        self.assertEqual(await self.service.resolve_node_id_by_token(reset), "node-b")
        self.assertEqual(self.manager.recover(row), reset)
        data_plane = await self.session.scalar(
            select(NodeDataPlaneStatusORM).where(
                NodeDataPlaneStatusORM.node_id == "node-b"
            )
        )
        inventory = await self.session.scalar(
            select(ProviderInventoryORM).where(
                ProviderInventoryORM.provider_id == "node-b"
            )
        )
        self.assertFalse(data_plane.reported_up)
        self.assertFalse(data_plane.provider_verified_up)
        self.assertFalse(data_plane.consumer_verified_up)
        self.assertEqual(inventory.status, "unavailable")
        self.assertEqual(inventory.unavailable_reason, "node_token_rotated")

    def test_legacy_protection_is_encrypted_and_integrity_checked(self) -> None:
        raw = "legacy-random-node-token-123456789"
        protected = self.manager.protect_legacy(raw)
        self.assertEqual(protected.version, 0)
        self.assertNotIn(raw, protected.legacy_ciphertext or "")
        row = type(
            "LegacyNode",
            (),
            {
                "node_id": "legacy-node",
                "access_token_hash": protected.token_hash,
                "access_token_version": 0,
                "access_token_revoked_at": None,
                "access_token_legacy_ciphertext": protected.legacy_ciphertext,
            },
        )()
        self.assertTrue(self.manager.verify(row, raw))
        self.assertEqual(self.manager.recover(row), raw)


if __name__ == "__main__":
    unittest.main()
