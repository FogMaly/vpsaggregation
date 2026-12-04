from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.api.routes.network_domain import (
    get_network_domain_iam_service,
    get_network_domain_service,
    router,
)
from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
from app.core.config import settings
from app.core.db import Base
from app.core.network_domain_config import NetworkDomainAutomationSettings
from app.core.overlay_config import OverlaySettings
from app.core.rbac import permissions_for_role
from app.models.network_domain import (
    NetworkDomainActivationApply,
    NetworkDomainConfigORM,
    NetworkDomainState,
)
from app.repositories.network_domain_repo import NetworkDomainRepository
from app.services.cloudflare_dns_provider import CloudflareDNSRecord
from app.services.network_domain_service import (
    NetworkDomainActivationError,
    NetworkDomainService,
)


ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    ROOT / "alembic" / "versions" / "20260722_0042_network_domain_activations.py"
)
spec = importlib.util.spec_from_file_location("migration_20260722_0042", MIGRATION_PATH)
assert spec and spec.loader
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class _Cipher:
    def decrypt(self, value: str) -> str:
        assert value == "encrypted-cloudflare-token"
        return "provider-token-never-exposed"


class _Provider:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.match = True

    async def zone_id(self, zone: str) -> str:
        assert zone == "example.com"
        return "zone-id"

    async def records(self, zone_id: str, *, name: str, record_type: str):
        assert zone_id == "zone-id"
        assert name == "mesh.example.com"
        if record_type == "AAAA":
            return []
        assert record_type == "A"
        self.calls.append("dns")
        return [
            CloudflareDNSRecord(
                record_id="record-id",
                name=name,
                record_type="A",
                content="8.8.8.8" if self.match else "1.1.1.1",
                proxied=False,
                ttl=1,
            )
        ]


class _CommitFailRepository(NetworkDomainRepository):
    def __init__(self, session, *, fail_on: int) -> None:
        super().__init__(session)
        self.commit_count = 0
        self.fail_on = fail_on

    async def commit(self) -> None:
        self.commit_count += 1
        if self.commit_count == self.fail_on:
            raise RuntimeError("injected database commit failure")
        await super().commit()


class NetworkDomainActivationServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(
            NetworkDomainConfigORM(
                id=1,
                desired_domain="mesh.example.com",
                dns_provider="cloudflare",
                state=NetworkDomainState.DRAFT.value,
                revision=7,
                last_preflight_json="{}",
                dns_credential_ciphertext="encrypted-cloudflare-token",
                dns_credential_digest="0" * 64,
                dns_credential_hint="...safe",
                dns_credential_zone="example.com",
                credential_saved_at=datetime.utcnow(),
                credential_saved_by="admin_user:1:owner",
                created_by="admin_user:1:owner",
                updated_by="admin_user:1:owner",
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
        )
        await self.session.commit()
        self.calls: list[str] = []
        self.provider = _Provider(self.calls)

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    def service(self, repository: NetworkDomainRepository | None = None):
        async def tls_probe(domain: str, addresses: list[str]):
            self.calls.append("tls")
            self.assertEqual(domain, "mesh.example.com")
            self.assertEqual(addresses, ["8.8.8.8"])
            return True, "certificate valid"

        async def headscale_probe(domain: str):
            self.calls.append("headscale")
            self.assertEqual(domain, "mesh.example.com")
            return 2

        return NetworkDomainService(
            repository or NetworkDomainRepository(self.session),
            config=NetworkDomainAutomationSettings(
                _env_file=None,
                automation_enabled=True,
                expected_target_ips=["8.8.8.8"],
                preflight_timeout_seconds=1,
            ),
            overlay=OverlaySettings(
                _env_file=None,
                provider="headscale",
                headscale_url="https://mesh.example.com",
                headscale_login_url="https://mesh.example.com",
                headscale_api_key="headscale-secret",
                timeout_seconds=1,
            ),
            tls_probe=tls_probe,
            credential_cipher=_Cipher(),
            dns_provider_factory=lambda _token: self.provider,
            headscale_probe=headscale_probe,
        )

    async def test_activation_is_ordered_redacted_and_idempotent(self) -> None:
        service = self.service()
        _resource, contract = await service.activation_approval_contract()
        response = await service.activate(
            NetworkDomainActivationApply(idempotency_key="activate-once-001"),
            actor="admin_user:1:owner",
            approved_contract=contract,
        )
        self.assertEqual(self.calls, ["dns", "tls", "headscale"])
        self.assertEqual((response.state, response.stage), ("completed", "completed"))

        status = await service.status()
        serialized = status.model_dump_json()
        self.assertEqual(status.state, "active")
        self.assertEqual(status.activation_blockers, [])
        self.assertNotIn("provider-token-never-exposed", serialized)
        self.assertNotIn("headscale-secret", serialized)
        self.assertNotIn("evidence_json", serialized)
        self.assertNotIn("admin_user:1:owner", serialized)

        repeated = await service.activate(
            NetworkDomainActivationApply(idempotency_key="activate-once-001"),
            actor="admin_user:1:owner",
            approved_contract=contract,
        )
        self.assertEqual(repeated.activation_id, response.activation_id)
        self.assertEqual(self.calls, ["dns", "tls", "headscale"])

    async def test_transient_headscale_timeout_retries_inside_one_activation(self) -> None:
        service = self.service()
        service.ACTIVATION_HEADSCALE_RETRY_DELAY_SECONDS = 0
        headscale_attempts = 0

        async def transient_headscale(domain: str) -> int:
            nonlocal headscale_attempts
            self.calls.append("headscale")
            self.assertEqual(domain, "mesh.example.com")
            headscale_attempts += 1
            if headscale_attempts == 1:
                raise NetworkDomainActivationError(
                    "headscale_timeout",
                    "transient timeout",
                )
            return 2

        service._headscale_probe = transient_headscale
        _resource, contract = await service.activation_approval_contract()
        response = await service.activate(
            NetworkDomainActivationApply(idempotency_key="activate-headscale-retry-001"),
            actor="admin_user:1:owner",
            approved_contract=contract,
        )

        self.assertEqual((response.state, response.attempts), ("completed", 1))
        self.assertEqual(
            self.calls,
            ["dns", "tls", "headscale", "headscale"],
        )

    async def test_dns_mismatch_stops_before_tls_and_reconcile_restarts_from_dns(self) -> None:
        self.provider.match = False
        service = self.service()
        _resource, contract = await service.activation_approval_contract()
        with self.assertRaises(NetworkDomainActivationError) as raised:
            await service.activate(
                NetworkDomainActivationApply(idempotency_key="activate-retry-001"),
                actor="admin_user:1:owner",
                approved_contract=contract,
            )
        self.assertEqual(raised.exception.code, "dns_readback_mismatch")
        self.assertEqual(self.calls, ["dns"])
        status = await service.status()
        self.assertEqual(status.activation.state, "reconciliation_required")

        self.provider.match = True
        _resource, retry_contract = await service.reconciliation_approval_contract(
            status.activation.activation_id
        )
        completed = await service.reconcile_activation(
            status.activation.activation_id,
            actor="admin_user:1:owner",
            approved_contract=retry_contract,
        )
        self.assertEqual(completed.state, "completed")
        self.assertEqual(self.calls, ["dns", "dns", "tls", "headscale"])
        self.assertEqual(completed.attempts, 2)

    async def test_provider_success_database_failure_is_durably_reconcilable(self) -> None:
        repository = _CommitFailRepository(self.session, fail_on=3)
        service = self.service(repository)
        _resource, contract = await service.activation_approval_contract()
        with self.assertRaises(NetworkDomainActivationError) as raised:
            await service.activate(
                NetworkDomainActivationApply(idempotency_key="activate-db-fail-001"),
                actor="admin_user:1:owner",
                approved_contract=contract,
            )
        self.assertEqual(raised.exception.code, "database_commit_failed")
        self.assertEqual(self.calls, ["dns"])
        status = await service.status()
        self.assertEqual(status.state, "reconciliation_required")
        self.assertEqual(status.activation.state, "reconciliation_required")
        self.assertEqual(status.activation.error_code, "database_commit_failed")

        _resource, retry_contract = await service.reconciliation_approval_contract(
            status.activation.activation_id
        )
        completed = await service.reconcile_activation(
            status.activation.activation_id,
            actor="admin_user:1:owner",
            approved_contract=retry_contract,
        )
        self.assertEqual(completed.state, "completed")
        self.assertEqual(self.calls, ["dns", "dns", "tls", "headscale"])


class NetworkDomainActivationRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_route_consumes_exact_contract_before_activation(self) -> None:
        contract = {
            "domain": "mesh.example.com",
            "config_revision": 7,
            "target_ip": "8.8.8.8",
            "dns_record_type": "A",
            "dns_proxied": False,
            "headscale_path": "/api/v1/node",
        }
        response = {
            "activation_id": "nda_" + "a" * 32,
            "domain": "mesh.example.com",
            "config_revision": 7,
            "state": "completed",
            "stage": "completed",
            "error_code": None,
            "attempts": 1,
            "created_at": "2026-07-22T00:00:00",
            "updated_at": "2026-07-22T00:00:01",
            "completed_at": "2026-07-22T00:00:01",
        }
        service = SimpleNamespace(
            activation_approval_contract=AsyncMock(
                return_value=("mesh.example.com", contract)
            ),
            activate=AsyncMock(return_value=response),
        )
        iam = SimpleNamespace(consume_approval=AsyncMock())
        principal = AdminPrincipal(
            actor_id="admin_user:1:owner",
            auth_method="local_password",
            account_id=1,
            username="owner",
            role="platform_admin",
            permissions=permissions_for_role("platform_admin"),
            session_id="session-owner",
            mfa=True,
            step_up=True,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_network_domain_service] = lambda: service
        app.dependency_overrides[get_network_domain_iam_service] = lambda: iam
        app.dependency_overrides[get_authenticated_admin_principal] = lambda: principal
        previous_mode = settings.privileged_access.mode
        previous_owner = settings.privileged_access.owner_username
        settings.privileged_access.mode = "single_owner"
        settings.privileged_access.owner_username = "owner"
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://control.test",
            ) as client:
                http_response = await client.post(
                    "/api/network-domain/activate",
                    headers={"X-Approval-ID": "apr_activation"},
                    json={"idempotency_key": "activation-route-001"},
                )
        finally:
            settings.privileged_access.mode = previous_mode
            settings.privileged_access.owner_username = previous_owner
        self.assertEqual(http_response.status_code, 200, http_response.text)
        iam.consume_approval.assert_awaited_once()
        kwargs = iam.consume_approval.await_args.kwargs
        self.assertEqual(kwargs["action"], "network_domain.activate")
        self.assertEqual(kwargs["resource_id"], "mesh.example.com")
        self.assertEqual(kwargs["payload"], contract)
        service.activate.assert_awaited_once()


class _OversizedStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(11):
            yield b"x" * (1024 * 1024)


class NetworkDomainHeadscaleProbeTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def overlay() -> OverlaySettings:
        return OverlaySettings(
            _env_file=None,
            provider="headscale",
            headscale_url="https://management.internal.example",
            headscale_login_url="https://mesh.example.com",
            headscale_api_key="headscale-secret",
            timeout_seconds=1,
        )

    async def test_authenticated_probe_uses_exact_public_path_without_redirect(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            self.assertEqual(str(request.url), "https://mesh.example.com/api/v1/node")
            self.assertEqual(request.headers["Authorization"], "Bearer headscale-secret")
            return httpx.Response(200, json={"nodes": [{"id": "1"}, {"id": "2"}]})

        service = NetworkDomainService(
            overlay=self.overlay(),
            headscale_transport=httpx.MockTransport(handler),
        )
        self.assertEqual(await service._probe_headscale_nodes("mesh.example.com"), 2)
        self.assertEqual(len(requests), 1)

    async def test_probe_stream_is_bounded_before_json_decode(self) -> None:
        service = NetworkDomainService(
            overlay=self.overlay(),
            headscale_transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, stream=_OversizedStream())
            ),
        )
        with self.assertRaises(NetworkDomainActivationError) as raised:
            await service._probe_headscale_nodes("mesh.example.com")
        self.assertEqual(raised.exception.code, "headscale_response_invalid")


class NetworkDomainActivationMigrationTests(unittest.TestCase):
    def test_0042_is_linear_and_matches_orm_columns(self) -> None:
        self.assertEqual(migration.revision, "20260722_0042")
        self.assertEqual(migration.down_revision, "20260722_0041")
        bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        with (
            patch.object(migration.op, "create_table") as create_table,
            patch.object(migration.op, "create_index"),
            patch.object(migration.op, "get_bind", return_value=bind),
        ):
            migration.upgrade()
        table_args = create_table.call_args.args
        columns = {
            item.name: item
            for item in table_args[1:]
            if hasattr(item, "type") and hasattr(item, "nullable")
        }
        orm_columns = models.NetworkDomainActivationORM.__table__.columns
        self.assertEqual(set(columns), set(orm_columns.keys()))
        for name, column in columns.items():
            self.assertEqual(column.nullable, orm_columns[name].nullable)


if __name__ == "__main__":
    unittest.main()
