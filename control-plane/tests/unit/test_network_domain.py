from __future__ import annotations

from datetime import datetime
import json
from types import SimpleNamespace
import unittest

import httpx
from fastapi import FastAPI
from pydantic import ValidationError

from app.api.routes.network_domain import (
    get_network_domain_preflight_service,
    get_network_domain_service,
    router,
)
from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
from app.core.network_domain_config import NetworkDomainAutomationSettings
from app.core.overlay_config import OverlaySettings
from app.core.rbac import permissions_for_role
from app.models.network_domain import NetworkDomainDraft, normalize_network_domain
from app.services.network_domain_service import NetworkDomainService
from app.core.network_domain_credentials import NetworkDomainCredentialCipher
from app.core.config import settings
from app.services.cloudflare_dns_provider import CloudflareDNSProvider


def config(*, expected: list[str] | None = None, enabled: bool = False):
    return NetworkDomainAutomationSettings(
        _env_file=None,
        automation_enabled=enabled,
        expected_target_ips=expected or [],
        preflight_timeout_seconds=1.0,
    )


class NetworkDomainValidationTests(unittest.TestCase):
    def test_normalizes_one_fqdn(self) -> None:
        self.assertEqual(normalize_network_domain(" Mesh.Example.COM. "), "mesh.example.com")

    def test_rejects_ip_url_unicode_and_invalid_labels(self) -> None:
        values = (
            "203.0.113.8",
            "https://mesh.example.com",
            "网.example.com",
            "-mesh.example.com",
            "localhost",
        )
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_network_domain(value)

    def test_request_forbids_unknown_fields(self) -> None:
        with self.assertRaises(ValidationError):
            NetworkDomainDraft(
                domain="mesh.example.com",
                dns_provider="cloudflare",
                api_token="must-not-be-accepted",
            )

    def test_dns_token_ciphertext_never_contains_plaintext(self) -> None:
        token = "cloudflare-token-value-1234567890"
        encrypted = NetworkDomainCredentialCipher("k" * 48).encrypt(token)
        self.assertTrue(encrypted.startswith("fernet:v1:"))
        self.assertNotIn(token, encrypted)
        self.assertEqual(NetworkDomainCredentialCipher("k" * 48).decrypt(encrypted), token)


class CloudflareDNSProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_dns_only_create_and_readback_are_bounded(self) -> None:
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            self.assertEqual(request.headers["Authorization"], "Bearer token-secret")
            if request.url.path == "/client/v4/zones":
                return httpx.Response(200, json={"success": True, "result": [{"id": "zone-1"}]})
            if request.method == "GET":
                return httpx.Response(200, json={"success": True, "result": []})
            self.assertEqual(request.url.path, "/client/v4/zones/zone-1/dns_records")
            payload = json.loads(request.content)
            self.assertEqual(payload["type"], "A")
            self.assertEqual(payload["content"], "8.8.8.8")
            self.assertIs(payload["proxied"], False)
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "result": {
                        "id": "record-1",
                        "name": "mesh.example.com",
                        "type": "A",
                        "content": "8.8.8.8",
                        "proxied": False,
                        "ttl": 1,
                    },
                },
            )

        provider = CloudflareDNSProvider(
            "token-secret", transport=httpx.MockTransport(handler)
        )
        zone_id = await provider.zone_id("example.com")
        before = await provider.records(zone_id, name="mesh.example.com", record_type="A")
        created = await provider.upsert_dns_only_a(
            zone_id,
            name="mesh.example.com",
            address="8.8.8.8",
            existing=before,
        )
        self.assertEqual(created.record_id, "record-1")
        self.assertFalse(created.proxied)
        self.assertEqual(len(requests), 3)


class NetworkDomainServiceTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def service(*, addresses, tls=(False, "not ready"), expected=None):
        async def resolve(_domain):
            return list(addresses)

        async def probe(_domain, _addresses):
            return tls

        return NetworkDomainService(
            config=config(expected=expected),
            overlay=OverlaySettings(
                _env_file=None,
                provider="headscale",
                headscale_login_url="https://old-mesh.example.net",
            ),
            resolver=resolve,
            tls_probe=probe,
        )

    async def test_unpublished_domain_can_be_saved_as_a_safe_draft(self) -> None:
        result = await self.service(addresses=[]).preflight(
            NetworkDomainDraft(domain="mesh.example.com", dns_provider="cloudflare")
        )
        self.assertTrue(result.ready_for_draft)
        self.assertEqual(
            {item.key: item.status for item in result.checks}["dns_resolves"],
            "pending",
        )

    async def test_private_dns_target_fails_closed(self) -> None:
        result = await self.service(addresses=["127.0.0.1", "10.0.0.8"]).preflight(
            NetworkDomainDraft(domain="mesh.example.com", dns_provider="manual")
        )
        self.assertFalse(result.ready_for_draft)
        checks = {item.key: item for item in result.checks}
        self.assertEqual(checks["public_target"].status, "fail")

    async def test_expected_target_and_tls_are_read_back(self) -> None:
        result = await self.service(
            addresses=["8.8.8.8"],
            tls=(True, "443 ok"),
            expected=["8.8.8.8"],
        ).preflight(NetworkDomainDraft(domain="mesh.example.com", dns_provider="manual"))
        checks = {item.key: item.status for item in result.checks}
        self.assertEqual(checks["target_matches"], "pass")
        self.assertEqual(checks["tls_443"], "pass")

    async def test_public_mismatch_is_remediable_and_does_not_deadlock_draft(self) -> None:
        result = await self.service(
            addresses=["1.1.1.1"],
            expected=["8.8.8.8"],
        ).preflight(NetworkDomainDraft(domain="mesh.example.com", dns_provider="cloudflare"))
        checks = {item.key: item.status for item in result.checks}
        self.assertTrue(result.ready_for_draft)
        self.assertEqual(checks["target_matches"], "pending")

    async def test_status_exposes_login_url_but_not_management_credentials(self) -> None:
        row = SimpleNamespace(
            desired_domain="mesh.example.com",
            dns_provider="cloudflare",
            state="draft",
            revision=2,
            last_preflight_json="{}",
            updated_at=datetime(2026, 7, 19),
        )

        class Repository:
            async def get(self):
                return row

            async def latest_activation(self):
                return None

        service = NetworkDomainService(
            Repository(),
            config=config(),
            overlay=OverlaySettings(
                _env_file=None,
                provider="headscale",
                headscale_url="https://management.example.net/control",
                headscale_login_url="https://old-mesh.example.net",
                headscale_api_key="secret-management-key",
            ),
        )
        status = await service.status()
        serialized = status.model_dump_json()
        self.assertEqual(status.runtime_domain, "old-mesh.example.net")
        self.assertNotIn("management.example.net", serialized)
        self.assertNotIn("secret-management-key", serialized)

    async def test_single_owner_status_does_not_require_second_admin(self) -> None:
        previous = settings.privileged_access.mode
        settings.privileged_access.mode = "single_owner"
        try:
            status = self.service(addresses=[])._status_from_row(None)
        finally:
            settings.privileged_access.mode = previous
        self.assertTrue(any("唯一所有者" in item for item in status.activation_blockers))
        self.assertFalse(any("另一位管理员" in item for item in status.activation_blockers))


class NetworkDomainRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_require_auth_and_return_bounded_data(self) -> None:
        class Service:
            async def status(self):
                return {
                    "runtime_domain": None,
                    "runtime_login_url": None,
                    "desired_domain": None,
                    "dns_provider": None,
                    "state": "not_configured",
                    "revision": None,
                    "last_preflight": None,
                    "automation_available": False,
                    "expected_target_ips": [],
                    "activation_blockers": ["approval required"],
                    "updated_at": None,
                }

        previous_environment = settings.environment
        settings.environment = "production"
        try:
            app = FastAPI()
            app.include_router(router, prefix="/api")
            app.dependency_overrides[get_network_domain_service] = lambda: Service()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://control.test"
            ) as client:
                anonymous = await client.get("/api/network-domain")
            self.assertEqual(anonymous.status_code, 401)

            app.dependency_overrides[get_authenticated_admin_principal] = lambda: AdminPrincipal(
                actor_id="admin_user:1:test",
                auth_method="local_password",
                account_id=1,
                username="test",
                role="platform_admin",
                permissions=permissions_for_role("platform_admin"),
                mfa=False,
                step_up=False,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://control.test"
            ) as client:
                response = await client.get("/api/network-domain")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["state"], "not_configured")
        finally:
            settings.environment = previous_environment


if __name__ == "__main__":
    unittest.main()
