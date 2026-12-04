from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes.data_plane import require_direct_node_credential
from app.core.config import settings
from app.core.db import Base
from app.core.enums import NodeStatus
from app.core.principal import NodePrincipal
from app.models.data_plane import NodeDataPlaneStatusReport, ProviderInventoryORM
from app.models.node import NodeORM
from app.models.network import NetworkIdentityORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.services.data_plane_status_service import (
    DataPlaneStatusError,
    DataPlaneStatusService,
)


RELEASE = "a" * 64


def report(
    now: datetime,
    *,
    sequence: int = 1,
    provider: str = "healthy",
    consumer: str = "healthy",
    process_started_at_unix: int | None = None,
) -> NodeDataPlaneStatusReport:
    return NodeDataPlaneStatusReport(
        sequence=sequence,
        release_sha256=RELEASE,
        process_id=1234,
        process_started_at_unix=(
            process_started_at_unix
            if process_started_at_unix is not None
            else int((now - timedelta(minutes=1)).replace(tzinfo=timezone.utc).timestamp())
        ),
        observed_at_unix=int(now.replace(tzinfo=timezone.utc).timestamp()),
        modes=["provider", "consumer"],
        reported_up=True,
        provider_status=provider,
        consumer_status=consumer,
        promotion_status="disabled",
    )


class DataPlaneStatusSchemaTests(unittest.TestCase):
    def test_report_forbids_identity_secret_path_and_error_text(self) -> None:
        now = datetime.utcnow()
        base = report(now).model_dump()
        for field, value in (
            ("node_id", "node-a"),
            ("token", "secret"),
            ("path", "/srv/private"),
            ("error", "credential leaked"),
        ):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                NodeDataPlaneStatusReport(**{**base, field: value})

    def test_only_direct_node_credential_can_report(self) -> None:
        accepted = require_direct_node_credential(
            NodePrincipal(node_id="node-a", auth_method="node_token")
        )
        self.assertEqual(accepted.node_id, "node-a")
        for principal in (
            NodePrincipal(node_id=None, is_admin=True, auth_method="admin_session"),
            NodePrincipal(node_id="node-a", auth_method="scoped_node_api_key"),
            NodePrincipal(node_id=None, auth_method="legacy_node_api_key"),
        ):
            with self.subTest(method=principal.auth_method), self.assertRaises(HTTPException) as raised:
                require_direct_node_credential(principal)
            self.assertEqual(raised.exception.status_code, 403)

    def test_component_status_requires_declared_mode(self) -> None:
        base = report(datetime.utcnow()).model_dump()
        for modes, field in (
            (["consumer"], "provider_status"),
            (["provider"], "consumer_status"),
            (["provider", "consumer"], "promotion_status"),
        ):
            values = {
                **base,
                "modes": modes,
                "provider_status": "disabled",
                "consumer_status": "disabled",
                "promotion_status": "disabled",
                field: "healthy",
            }
            with self.subTest(field=field), self.assertRaises(ValidationError):
                NodeDataPlaneStatusReport(**values)

    def test_unix_timestamp_outside_platform_range_is_a_stable_error(self) -> None:
        payload = report(datetime.utcnow())
        payload.process_started_at_unix = (1 << 63) - 1
        service = DataPlaneStatusService(AsyncMock())
        with self.assertRaises(DataPlaneStatusError) as raised:
            service._validate_report_times(payload, now=datetime.utcnow())
        self.assertEqual(raised.exception.code, "timestamp_out_of_range")


class DataPlaneStatusPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        self.session = self.factory()
        self.original_compat = settings.data_plane.legacy_compat_until
        self.original_compat_nodes = settings.data_plane.legacy_compat_node_ids
        settings.data_plane.legacy_compat_until = None
        settings.data_plane.legacy_compat_node_ids = ""
        for node_id in ("provider-a", "consumer-a"):
            self.session.add(
                NodeORM(
                    node_id=node_id,
                    name=node_id,
                    ip_address="100.64.0.1",
                    region="TEST",
                    status=NodeStatus.HEALTHY,
                )
            )
        self.session.add_all(
            [
                NetworkIdentityORM(
                    identity_id="identity-provider-a",
                    node_id="provider-a",
                    provider="headscale",
                    provider_node_id="101",
                    state="bound",
                    addresses_json='["100.64.0.1"]',
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
                NetworkIdentityORM(
                    identity_id="identity-consumer-a",
                    node_id="consumer-a",
                    provider="headscale",
                    provider_node_id="102",
                    state="bound",
                    addresses_json='["100.64.0.2"]',
                    bound_at=datetime.utcnow(),
                    last_seen_at=datetime.utcnow(),
                ),
            ]
        )
        self.session.add(
            ResourcePoolORM(
                pool_id="pool-storage",
                name="Approved storage",
                pool_type="storage",
                enabled=True,
                scheduling_weight=100,
            )
        )
        self.session.add(
            ResourcePoolMemberORM(
                pool_id="pool-storage",
                node_id="provider-a",
                enabled=True,
                allocation_ratio=1.0,
                priority=0,
            )
        )
        await self.session.commit()
        self.repository = DataPlaneStatusRepository(self.session)
        self.service = DataPlaneStatusService(
            self.repository,
            stale_after_seconds=75,
            observed_clock_skew_seconds=300,
        )

    async def asyncTearDown(self) -> None:
        settings.data_plane.legacy_compat_until = self.original_compat
        settings.data_plane.legacy_compat_node_ids = self.original_compat_nodes
        await self.session.close()
        await self.engine.dispose()

    async def test_server_time_sequence_and_exact_stale_boundary(self) -> None:
        now = datetime(2026, 7, 22, 12, 0, 0)
        response = await self.service.receive("provider-a", report(now), now=now)
        self.assertEqual(response.server_received_at, now)
        self.assertTrue(response.consumer_verified_up)
        self.assertFalse(response.provider_verified_up)

        process_started = response.process_started_at_unix
        with self.assertRaises(DataPlaneStatusError) as replay:
            await self.service.receive(
                "provider-a",
                report(
                    now + timedelta(seconds=1),
                    sequence=1,
                    process_started_at_unix=process_started,
                ),
                now=now + timedelta(seconds=1),
            )
        self.assertEqual(replay.exception.code, "sequence_replay_conflict")

        row = await self.repository.get("provider-a")
        self.assertTrue(self.service.is_fresh(row, now=now + timedelta(seconds=74)))
        self.assertFalse(self.service.is_fresh(row, now=now + timedelta(seconds=75)))

    async def test_revoked_identity_cannot_reanimate_data_plane_with_node_token(self) -> None:
        now = datetime(2026, 7, 22, 12, 0, 0)
        await self.service.receive("provider-a", report(now), now=now)
        identity = (
            await self.session.execute(
                select(NetworkIdentityORM).where(
                    NetworkIdentityORM.identity_id == "identity-provider-a"
                )
            )
        ).scalar_one()
        identity.state = "revoked"
        identity.revoked_at = now + timedelta(seconds=1)
        await self.session.flush()

        with self.assertRaises(DataPlaneStatusError) as rejected:
            await self.service.receive(
                "provider-a",
                report(now + timedelta(seconds=2), sequence=2),
                now=now + timedelta(seconds=2),
            )
        self.assertEqual(rejected.exception.code, "network_identity_unbound")

        with self.assertRaises(DataPlaneStatusError) as provider_rejected:
            await self.service.provider_gate("provider-a", now=now + timedelta(seconds=2))
        self.assertEqual(
            provider_rejected.exception.code,
            "provider_network_identity_unbound",
        )

    async def test_missing_status_requires_explicit_absolute_compatibility_window(self) -> None:
        with self.assertRaises(DataPlaneStatusError) as rejected:
            await self.service.consumer_gate("consumer-a")
        self.assertEqual(rejected.exception.code, "consumer_status_missing")

        settings.data_plane.legacy_compat_until = datetime.now(timezone.utc) + timedelta(minutes=1)
        settings.data_plane.legacy_compat_node_ids = "consumer-a"
        self.assertIsNone(await self.service.consumer_gate("consumer-a"))
        settings.data_plane.legacy_compat_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaises(DataPlaneStatusError):
            await self.service.consumer_gate("consumer-a")

    async def test_compatibility_never_satisfies_verified_provider_gate(self) -> None:
        settings.data_plane.legacy_compat_until = datetime.now(timezone.utc) + timedelta(minutes=1)
        settings.data_plane.legacy_compat_node_ids = "provider-a"

        # Compatibility can only bootstrap a current catalog declaration. It
        # must never authorize a transfer or mint a Provider capability.
        self.assertIsNone(
            await self.service.provider_gate("provider-a", require_verified=False)
        )
        with self.assertRaises(DataPlaneStatusError) as rejected:
            await self.service.provider_gate("provider-a", require_verified=True)
        self.assertEqual(rejected.exception.code, "provider_status_missing")

    async def test_provider_verification_takes_status_row_lock(self) -> None:
        now = datetime.utcnow().replace(microsecond=0)
        payload = report(now)
        await self.service.receive("provider-a", payload, now=now)
        original_get = self.repository.get
        calls: list[bool] = []

        async def recording_get(node_id: str, *, for_update: bool = False):
            calls.append(for_update)
            return await original_get(node_id, for_update=for_update)

        self.repository.get = recording_get
        await self.service.verify_provider_inventory(
            "provider-a",
            generation=(RELEASE, 1234, payload.process_started_at_unix),
            declared_sequence=1,
            now=now,
        )
        self.assertTrue(calls[0])


if __name__ == "__main__":
    unittest.main()
