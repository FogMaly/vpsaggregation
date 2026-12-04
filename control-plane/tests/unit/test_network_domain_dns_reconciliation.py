from __future__ import annotations

from datetime import datetime
import json
import unittest
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI
from sqlalchemy import select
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
from app.core.rbac import permissions_for_role
from app.models.network_domain import (
    NetworkDomainConfigORM,
    NetworkDomainDNSMutationORM,
)
from app.repositories.network_domain_repo import NetworkDomainRepository
from app.services.cloudflare_dns_provider import (
    CloudflareDNSProviderError,
    CloudflareDNSRecord,
)
from app.services.iam_service import IAMService
from app.services.network_domain_service import (
    NetworkDomainDNSReconciliationError,
    NetworkDomainService,
)


class _Cipher:
    def decrypt(self, value: str) -> str:
        if value != "encrypted-cloudflare-token":
            raise AssertionError("unexpected ciphertext")
        return "provider-token-never-exposed"


class _Provider:
    def __init__(self) -> None:
        self.by_domain: dict[str, list[CloudflareDNSRecord]] = {}
        self.reads: list[str] = []
        self.writes: list[dict] = []
        self.fail_reads_once: set[str] = set()

    async def zone_id(self, zone: str) -> str:
        if zone != "example.com":
            raise AssertionError("unexpected zone")
        return "zone-id"

    async def records(self, zone_id: str, *, name: str, record_type: str):
        if zone_id != "zone-id" or record_type != "A":
            raise AssertionError("unexpected read-back request")
        self.reads.append(name)
        if name in self.fail_reads_once:
            self.fail_reads_once.remove(name)
            raise CloudflareDNSProviderError("injected read failure")
        return list(self.by_domain.get(name, []))

    async def upsert_dns_only_a(
        self,
        zone_id: str,
        *,
        name: str,
        address: str,
        existing: list[CloudflareDNSRecord],
    ) -> CloudflareDNSRecord:
        if zone_id != "zone-id" or len(existing) > 1:
            raise CloudflareDNSProviderError("ambiguous existing records")
        self.writes.append(
            {
                "name": name,
                "address": address,
                "proxied": False,
                "existing": [item.record_id for item in existing],
            }
        )
        record = CloudflareDNSRecord(
            record_id=existing[0].record_id if existing else f"record-{len(self.writes)}",
            name=name,
            record_type="A",
            content=address,
            proxied=False,
            ttl=1,
        )
        self.by_domain[name] = [record]
        return record


class NetworkDomainDNSReconciliationServiceTests(unittest.IsolatedAsyncioTestCase):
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
                state="dns_pending",
                revision=4,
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
        self.provider = _Provider()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    def service(self, *, automation_enabled: bool = True) -> NetworkDomainService:
        return NetworkDomainService(
            NetworkDomainRepository(self.session),
            config=NetworkDomainAutomationSettings(
                _env_file=None,
                automation_enabled=automation_enabled,
                expected_target_ips=["8.8.8.8"],
                preflight_timeout_seconds=1,
            ),
            credential_cipher=_Cipher(),
            dns_provider_factory=lambda token: (
                self.provider
                if token == "provider-token-never-exposed"
                else (_ for _ in ()).throw(AssertionError("unexpected token"))
            ),
        )

    async def add_mutation(
        self,
        suffix: str,
        *,
        state: str,
        domain: str = "mesh.example.com",
        content: str = "8.8.8.8",
        proxied: bool = False,
    ) -> NetworkDomainDNSMutationORM:
        row = NetworkDomainDNSMutationORM(
            mutation_id=f"ndm_{suffix:0<32}",
            idempotency_key=f"reconcile-{suffix}",
            domain=domain,
            zone="example.com",
            record_type="A",
            desired_content=content,
            desired_proxied=proxied,
            state=state,
            before_json="[]",
            after_json="[]",
            actor="admin_user:1:owner",
            attempts=0,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        self.session.add(row)
        await self.session.commit()
        return row

    @staticmethod
    def record(
        domain: str,
        *,
        content: str = "8.8.8.8",
        proxied: bool = False,
    ) -> CloudflareDNSRecord:
        return CloudflareDNSRecord(
            record_id=f"record-{domain}",
            name=domain,
            record_type="A",
            content=content,
            proxied=proxied,
            ttl=1,
        )

    async def test_matching_readback_completes_without_provider_write(self) -> None:
        mutation = await self.add_mutation("a", state="provider_applied")
        self.provider.by_domain[mutation.domain] = [self.record(mutation.domain)]
        service = self.service()

        resource_id, contract = await service.dns_reconciliation_approval_contract(
            mutation.mutation_id
        )
        self.assertEqual(resource_id, mutation.mutation_id)
        self.assertEqual(
            contract,
            {
                "mutation_id": mutation.mutation_id,
                "domain": "mesh.example.com",
                "zone": "example.com",
                "record_type": "A",
                "content": "8.8.8.8",
                "proxied": False,
            },
        )
        response = await service.reconcile_dns_mutation(
            mutation.mutation_id,
            actor="admin_user:1:owner",
            approved_contract=contract,
        )

        self.assertEqual(response.state, "completed")
        self.assertEqual(response.attempts, 1)
        self.assertEqual(self.provider.writes, [])
        self.assertEqual(self.provider.reads, ["mesh.example.com"])
        self.assertEqual(json.loads(mutation.after_json)[0]["content"], "8.8.8.8")

    async def test_mismatch_replays_original_intent_then_reads_back(self) -> None:
        mutation = await self.add_mutation(
            "b",
            state="reconciliation_required",
            content="9.9.9.9",
        )
        self.provider.by_domain[mutation.domain] = [
            self.record(mutation.domain, content="1.1.1.1", proxied=False)
        ]
        service = self.service()
        _resource_id, contract = await service.dns_reconciliation_approval_contract(
            mutation.mutation_id
        )

        response = await service.reconcile_dns_mutation(
            mutation.mutation_id,
            actor="admin_user:1:owner",
            approved_contract=contract,
        )

        self.assertEqual(response.state, "completed")
        self.assertEqual(
            self.provider.writes,
            [
                {
                    "name": "mesh.example.com",
                    "address": "9.9.9.9",
                    "proxied": False,
                    "existing": ["record-mesh.example.com"],
                }
            ],
        )
        self.assertEqual(self.provider.reads, ["mesh.example.com", "mesh.example.com"])

    async def test_bounded_batch_contains_provider_failure_and_continues(self) -> None:
        failed = await self.add_mutation(
            "c",
            state="pending",
            domain="failed.example.com",
        )
        recovered = await self.add_mutation(
            "d",
            state="reconciliation_required",
            domain="ready.example.com",
        )
        self.provider.fail_reads_once.add(failed.domain)
        self.provider.by_domain[recovered.domain] = [self.record(recovered.domain)]

        report = await self.service().reconcile_dns_mutations(limit=2)

        self.assertEqual(report["selected"], 2)
        self.assertEqual(report["completed"], 1)
        self.assertEqual(report["readback_completed"], 1)
        self.assertEqual(report["reconciliation_required"], 1)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["result_codes"]["provider_readback_failed"], 1)
        self.assertEqual(failed.state, "reconciliation_required")
        self.assertEqual(failed.error_code, "provider_readback_failed")
        self.assertEqual(recovered.state, "completed")

    async def test_wrong_approval_contract_fails_before_provider_access(self) -> None:
        mutation = await self.add_mutation("e", state="pending")
        service = self.service()
        _resource_id, contract = await service.dns_reconciliation_approval_contract(
            mutation.mutation_id
        )
        contract["content"] = "1.1.1.1"

        with self.assertRaises(NetworkDomainDNSReconciliationError) as raised:
            await service.reconcile_dns_mutation(
                mutation.mutation_id,
                actor="admin_user:1:owner",
                approved_contract=contract,
            )

        self.assertEqual(raised.exception.code, "approval_contract_changed")
        self.assertEqual(self.provider.reads, [])
        self.assertEqual(self.provider.writes, [])

    async def test_corrupted_proxied_intent_fails_closed_without_provider_access(self) -> None:
        mutation = await self.add_mutation(
            "9",
            state="reconciliation_required",
            proxied=True,
        )

        report = await self.service().reconcile_dns_mutations(limit=1)

        self.assertEqual(report["selected"], 1)
        self.assertEqual(report["reconciliation_required"], 1)
        self.assertEqual(report["result_codes"], {"invalid_intent": 1})
        self.assertEqual(mutation.state, "reconciliation_required")
        self.assertEqual(mutation.error_code, "invalid_intent")
        self.assertEqual(self.provider.reads, [])
        self.assertEqual(self.provider.writes, [])

    async def test_repository_scan_excludes_terminal_rows_and_honors_limit(self) -> None:
        await self.add_mutation("f", state="failed", domain="terminal.example.com")
        first = await self.add_mutation("1", state="pending", domain="one.example.com")
        await self.add_mutation("2", state="provider_applied", domain="two.example.com")

        rows = await NetworkDomainRepository(self.session).reconcilable_dns_mutations(1)

        self.assertEqual([item.mutation_id for item in rows], [first.mutation_id])


class NetworkDomainDNSReconciliationRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_route_consumes_exact_approval_before_reconciliation(self) -> None:
        mutation_id = f"ndm_{'a' * 32}"
        contract = {
            "mutation_id": mutation_id,
            "domain": "mesh.example.com",
            "zone": "example.com",
            "record_type": "A",
            "content": "8.8.8.8",
            "proxied": False,
        }
        response = {
            "mutation_id": mutation_id,
            "domain": "mesh.example.com",
            "zone": "example.com",
            "desired_content": "8.8.8.8",
            "desired_proxied": False,
            "state": "completed",
            "error_code": None,
            "attempts": 2,
            "created_at": "2026-07-22T00:00:00",
            "updated_at": "2026-07-22T00:01:00",
            "completed_at": "2026-07-22T00:01:00",
        }
        service = AsyncMock()
        service.dns_reconciliation_approval_contract.return_value = (
            mutation_id,
            contract,
        )
        service.reconcile_dns_mutation.return_value = response
        iam = AsyncMock()
        principal = AdminPrincipal(
            actor_id="admin_user:1:owner",
            auth_method="local_password",
            account_id=1,
            username="owner",
            role="platform_admin",
            permissions=permissions_for_role("platform_admin"),
            session_id="owner-session",
            mfa=True,
            step_up=True,
        )
        previous_mode = settings.privileged_access.mode
        previous_owner = settings.privileged_access.owner_username
        settings.privileged_access.mode = "single_owner"
        settings.privileged_access.owner_username = "owner"
        try:
            app = FastAPI()
            app.include_router(router, prefix="/api")
            app.dependency_overrides[get_authenticated_admin_principal] = lambda: principal
            app.dependency_overrides[get_network_domain_service] = lambda: service
            app.dependency_overrides[get_network_domain_iam_service] = lambda: iam
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://control.test",
            ) as client:
                result = await client.post(
                    f"/api/network-domain/dns-mutations/{mutation_id}/reconcile",
                    headers={"X-Approval-ID": "apr_exact_dns_reconcile"},
                )
        finally:
            settings.privileged_access.mode = previous_mode
            settings.privileged_access.owner_username = previous_owner

        self.assertEqual(result.status_code, 200, result.text)
        iam.consume_approval.assert_awaited_once_with(
            "apr_exact_dns_reconcile",
            action="network_domain.dns.reconcile",
            resource_type="network_domain_dns_mutation",
            resource_id=mutation_id,
            payload=contract,
            executor=principal,
        )
        service.reconcile_dns_mutation.assert_awaited_once_with(
            mutation_id,
            actor=principal.actor_id,
            approved_contract=contract,
        )

    def test_dns_reconcile_is_registered_as_network_write_action(self) -> None:
        self.assertIn(
            "network_domain.dns.reconcile",
            IAMService._ACTION_REQUIRED_PERMISSIONS,
        )


if __name__ == "__main__":
    unittest.main()
