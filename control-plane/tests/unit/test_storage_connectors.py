"""Security and protocol tests for storage connector management."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

import httpx
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.api.routes.storage_connectors import (
    get_storage_connector_iam_service,
    get_storage_connector_service,
    router,
)
from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
from app.core.config import settings
from app.core.db import Base
from app.core.http_errors import redacted_request_validation_exception_handler
from app.core.rbac import permissions_for_role
from app.core.storage_credentials import (
    StorageCredentialCipher,
    StorageCredentialDecryptionError,
    StorageCredentialKeyUnavailableError,
)
from app.models.storage_connector import (
    StorageConnectorCreate,
    StorageConnectorCredentials,
    StorageConnectorORM,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.storage_connector_repo import StorageConnectorRepository
from app.services.storage_connector_probe import (
    StorageConnectorAuthenticationError,
    StorageConnectorConfigurationError,
    StorageConnectorEgressDeniedError,
    StorageConnectorProbe,
    StorageConnectorResponseError,
    StorageConnectorTimeoutError,
    StorageConnectorUpstreamError,
    s3_sigv4_headers,
)
from app.services.storage_connector_service import StorageConnectorService


FERNET_KEY = Fernet.generate_key().decode("ascii")
PUBLIC_TEST_IP = "93.184.216.34"


async def public_resolver(hostname: str, port: int) -> list[str]:
    return [PUBLIC_TEST_IP]


def connector(
    *,
    kind: str,
    endpoint_url: str,
    bucket: str | None = None,
    base_path: str | None = None,
    region: str | None = None,
    verify_tls: bool = True,
    egress_allow_cidrs: list[str] | None = None,
    egress_allow_hostnames: list[str] | None = None,
) -> StorageConnectorORM:
    return StorageConnectorORM(
        connector_id="storage_test",
        name="Test connector",
        kind=kind,
        endpoint_url=endpoint_url,
        bucket=bucket,
        base_path=base_path,
        region=region,
        enabled=True,
        verify_tls=verify_tls,
        egress_allow_cidrs_json=json.dumps(egress_allow_cidrs or []),
        egress_allow_hostnames_json=json.dumps(egress_allow_hostnames or []),
        status="unknown",
    )


class StorageCredentialCipherTests(unittest.TestCase):
    def test_round_trip_is_encrypted_and_secret_repr_is_redacted(self) -> None:
        credentials = StorageConnectorCredentials(
            username="nas-user",
            password="dav-password-secret",
            bearer_token="bearer-secret",
        )
        cipher = StorageCredentialCipher(FERNET_KEY)

        encrypted = cipher.encrypt(credentials)
        self.assertIsNotNone(encrypted)
        self.assertNotIn("dav-password-secret", encrypted)
        self.assertNotIn("bearer-secret", repr(credentials))

        decrypted = cipher.decrypt(encrypted)
        self.assertEqual(decrypted.username, "nas-user")
        self.assertEqual(decrypted.password.get_secret_value(), "dav-password-secret")
        self.assertEqual(decrypted.bearer_token.get_secret_value(), "bearer-secret")

    def test_invalid_or_wrong_key_fails_closed(self) -> None:
        credentials = StorageConnectorCredentials(password="never-store-plaintext")
        with self.assertRaises(StorageCredentialKeyUnavailableError):
            StorageCredentialCipher("not-a-fernet-key").encrypt(credentials)

        encrypted = StorageCredentialCipher(FERNET_KEY).encrypt(credentials)
        with self.assertRaises(StorageCredentialDecryptionError):
            StorageCredentialCipher(Fernet.generate_key().decode("ascii")).decrypt(encrypted)

    def test_egress_allowlists_are_canonical_and_exact(self) -> None:
        payload = StorageConnectorCreate(
            name="Policy connector",
            kind="http",
            endpoint_url="https://nas.example",
            egress_allow_cidrs=[
                "fd12:3456::1/64",
                "10.4.5.6/8",
                "10.0.0.0/8",
            ],
            egress_allow_hostnames=[
                "NAS.EXAMPLE.",
                "b\N{LATIN SMALL LETTER U WITH DIAERESIS}cher.example",
                "nas.example",
            ],
        )

        self.assertEqual(
            payload.egress_allow_cidrs,
            ["10.0.0.0/8", "fd12:3456::/64"],
        )
        self.assertEqual(
            payload.egress_allow_hostnames,
            ["nas.example", "xn--bcher-kva.example"],
        )
        with self.assertRaises(ValueError):
            StorageConnectorCreate(
                name="Wildcard policy",
                kind="http",
                endpoint_url="https://nas.example",
                egress_allow_hostnames=["*.example"],
            )
        with self.assertRaises(ValueError):
            StorageConnectorCreate(
                name="IP hostname policy",
                kind="http",
                endpoint_url="https://nas.example",
                egress_allow_hostnames=["10.0.0.1"],
            )


class StorageConnectorProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_hard_local_metadata_and_mapped_targets_are_always_denied(self) -> None:
        transport_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(200)

        for resolved_address in (
            "127.0.0.1",
            "169.254.1.10",
            "224.0.0.1",
            "0.0.0.0",
            "100.100.100.200",
            "::ffff:127.0.0.1",
        ):
            with self.subTest(address=resolved_address):
                resolver_calls = 0

                async def resolver(hostname: str, port: int) -> list[str]:
                    nonlocal resolver_calls
                    resolver_calls += 1
                    return [resolved_address]

                with self.assertRaises(StorageConnectorEgressDeniedError):
                    await StorageConnectorProbe(
                        transport=httpx.MockTransport(handler),
                        resolver=resolver,
                    ).probe(
                        connector(
                            kind="http",
                            endpoint_url="https://private.example/health",
                            egress_allow_cidrs=["0.0.0.0/0", "::/0"],
                            egress_allow_hostnames=["private.example"],
                        ),
                        StorageConnectorCredentials(),
                    )
                self.assertEqual(resolver_calls, 1)

        metadata_resolver_calls = 0

        async def metadata_resolver(hostname: str, port: int) -> list[str]:
            nonlocal metadata_resolver_calls
            metadata_resolver_calls += 1
            return [PUBLIC_TEST_IP]

        with self.assertRaises(StorageConnectorEgressDeniedError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(handler),
                resolver=metadata_resolver,
            ).probe(
                connector(
                    kind="http",
                    endpoint_url="https://metadata.google.internal",
                    egress_allow_cidrs=["0.0.0.0/0"],
                    egress_allow_hostnames=["metadata.google.internal"],
                ),
                StorageConnectorCredentials(),
            )
        self.assertEqual(metadata_resolver_calls, 0)
        self.assertEqual(transport_calls, 0)

    async def test_private_target_requires_matching_hostname_and_cidr(self) -> None:
        transport_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(200)

        async def private_resolver(hostname: str, port: int) -> list[str]:
            return ["10.20.30.40"]

        policies = (
            ([], []),
            (["10.20.0.0/16"], []),
            ([], ["nas.internal"]),
            (["10.30.0.0/16"], ["nas.internal"]),
        )
        for cidrs, hostnames in policies:
            with self.subTest(cidrs=cidrs, hostnames=hostnames):
                with self.assertRaises(StorageConnectorEgressDeniedError):
                    await StorageConnectorProbe(
                        transport=httpx.MockTransport(handler),
                        resolver=private_resolver,
                    ).probe(
                        connector(
                            kind="http",
                            endpoint_url="https://nas.internal/status",
                            egress_allow_cidrs=cidrs,
                            egress_allow_hostnames=hostnames,
                        ),
                        StorageConnectorCredentials(),
                    )

        await StorageConnectorProbe(
            transport=httpx.MockTransport(handler),
            resolver=private_resolver,
        ).probe(
            connector(
                kind="http",
                endpoint_url="https://nas.internal/status",
                egress_allow_cidrs=["10.20.0.0/16"],
                egress_allow_hostnames=["NAS.INTERNAL."],
            ),
            StorageConnectorCredentials(),
        )
        self.assertEqual(transport_calls, 1)

    async def test_mixed_dns_answers_fail_closed_before_transport(self) -> None:
        transport_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(200)

        async def mixed_resolver(hostname: str, port: int) -> list[str]:
            return [PUBLIC_TEST_IP, "127.0.0.1"]

        with self.assertRaises(StorageConnectorEgressDeniedError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(handler),
                resolver=mixed_resolver,
            ).probe(
                connector(kind="http", endpoint_url="https://storage.example"),
                StorageConnectorCredentials(),
            )
        self.assertEqual(transport_calls, 0)

    async def test_dns_is_resolved_once_and_request_is_pinned_with_host_and_sni(self) -> None:
        resolver_calls = 0
        observed: list[httpx.Request] = []

        async def rebinding_resolver(hostname: str, port: int) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return [PUBLIC_TEST_IP] if resolver_calls == 1 else ["127.0.0.1"]

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            return httpx.Response(200)

        await StorageConnectorProbe(
            transport=httpx.MockTransport(handler),
            resolver=rebinding_resolver,
        ).probe(
            connector(
                kind="http",
                endpoint_url="https://Storage.Example:8443/health",
            ),
            StorageConnectorCredentials(),
        )

        self.assertEqual(resolver_calls, 1)
        self.assertEqual(len(observed), 1)
        request = observed[0]
        self.assertEqual(str(request.url), f"https://{PUBLIC_TEST_IP}:8443/health")
        self.assertEqual(request.headers["Host"], "storage.example:8443")
        self.assertEqual(request.extensions["sni_hostname"], "storage.example")

    async def test_production_rejects_http_and_disabled_tls_before_resolution(self) -> None:
        resolver_calls = 0
        transport_calls = 0

        async def resolver(hostname: str, port: int) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return [PUBLIC_TEST_IP]

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(200)

        unsafe_connectors = (
            connector(kind="http", endpoint_url="http://storage.example"),
            connector(
                kind="http",
                endpoint_url="https://storage.example",
                verify_tls=False,
            ),
        )
        for unsafe in unsafe_connectors:
            with self.assertRaises(StorageConnectorConfigurationError):
                await StorageConnectorProbe(
                    transport=httpx.MockTransport(handler),
                    resolver=resolver,
                    environment="production",
                ).probe(unsafe, StorageConnectorCredentials())

        self.assertEqual(resolver_calls, 0)
        self.assertEqual(transport_calls, 0)

    async def test_webdav_propfind_parses_quota_and_uses_depth_zero(self) -> None:
        observed: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            return httpx.Response(
                207,
                headers={"Content-Type": "application/xml"},
                content=(
                    b'<?xml version="1.0"?>'
                    b'<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop>'
                    b'<d:quota-available-bytes>600</d:quota-available-bytes>'
                    b'<d:quota-used-bytes>400</d:quota-used-bytes>'
                    b'</d:prop></d:propstat></d:response></d:multistatus>'
                ),
            )

        probe = StorageConnectorProbe(
            transport=httpx.MockTransport(handler),
            resolver=public_resolver,
        )
        result = await probe.probe(
            connector(
                kind="webdav",
                endpoint_url="https://nas.test/dav",
                base_path="storage",
            ),
            StorageConnectorCredentials(username="nas", password="dav-secret"),
        )

        self.assertEqual(result.capacity_total_bytes, 1000)
        self.assertEqual(result.capacity_available_bytes, 600)
        self.assertEqual(result.capacity_used_bytes, 400)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].method, "PROPFIND")
        self.assertEqual(observed[0].url.path, "/dav/storage")
        self.assertEqual(observed[0].headers["Depth"], "0")
        self.assertTrue(observed[0].headers["Authorization"].startswith("Basic "))

    async def test_s3_bucket_head_uses_path_style_and_stable_sigv4(self) -> None:
        observed: list[httpx.Request] = []
        fixed_now = datetime(2026, 7, 14, 3, 4, 5, tzinfo=timezone.utc)

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            return httpx.Response(200)

        probe = StorageConnectorProbe(
            transport=httpx.MockTransport(handler),
            now=lambda: fixed_now,
            resolver=public_resolver,
        )
        await probe.probe(
            connector(
                kind="s3",
                endpoint_url="https://s3.test/gateway",
                base_path="archive",
                bucket="test-bucket",
                region="eu-west-2",
            ),
            StorageConnectorCredentials(
                access_key_id="AKIDEXAMPLE",
                secret_access_key="secret-example",
            ),
        )

        self.assertEqual(len(observed), 1)
        request = observed[0]
        self.assertEqual(request.method, "HEAD")
        self.assertEqual(request.url.host, PUBLIC_TEST_IP)
        self.assertEqual(request.headers["Host"], "s3.test")
        self.assertEqual(request.extensions["sni_hostname"], "s3.test")
        self.assertEqual(request.url.path, "/gateway/archive/test-bucket")
        self.assertEqual(request.headers["X-Amz-Date"], "20260714T030405Z")
        self.assertEqual(
            request.headers["Authorization"],
            "AWS4-HMAC-SHA256 "
            "Credential=AKIDEXAMPLE/20260714/eu-west-2/s3/aws4_request, "
            "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
            "Signature=8ded6d4930af337196699850658fb4247faa667be8d967613f547d15d9437221",
        )
        self.assertNotIn("secret-example", request.headers["Authorization"])

        independently_built = s3_sigv4_headers(
            url="https://s3.test/gateway/archive/test-bucket",
            region="eu-west-2",
            access_key_id="AKIDEXAMPLE",
            secret_access_key="secret-example",
            now=fixed_now,
        )
        self.assertEqual(independently_built["Authorization"], request.headers["Authorization"])

        idna_headers = s3_sigv4_headers(
            url="https://b\N{LATIN SMALL LETTER U WITH DIAERESIS}cher.example/bucket",
            region="us-east-1",
            access_key_id="AKIDEXAMPLE",
            secret_access_key="secret-example",
            now=fixed_now,
        )
        self.assertEqual(idna_headers["Host"], "xn--bcher-kva.example")

    async def test_redirect_auth_timeout_and_invalid_xml_are_safe_errors(self) -> None:
        calls = 0

        def redirect_handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(302, headers={"Location": "https://attacker.test"})

        with self.assertRaises(StorageConnectorUpstreamError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(redirect_handler),
                resolver=public_resolver,
            ).probe(
                connector(kind="http", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(bearer_token="must-not-leak"),
            )
        self.assertEqual(calls, 1)

        def auth_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="secret upstream details")

        with self.assertRaises(StorageConnectorAuthenticationError) as auth_error:
            await StorageConnectorProbe(
                transport=httpx.MockTransport(auth_handler),
                resolver=public_resolver,
            ).probe(
                connector(kind="http", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(password="must-not-leak", username="user"),
            )
        self.assertNotIn("must-not-leak", repr(auth_error.exception))

        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("contains upstream diagnostics", request=request)

        with self.assertRaises(StorageConnectorTimeoutError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(timeout_handler),
                resolver=public_resolver,
            ).probe(
                connector(kind="http", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(),
            )

        def invalid_xml_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(207, content=b"not-xml")

        with self.assertRaises(StorageConnectorResponseError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(invalid_xml_handler),
                resolver=public_resolver,
            ).probe(
                connector(kind="webdav", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(),
            )

        def entity_xml_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                207,
                content=(
                    b'<!DOCTYPE multistatus [<!ENTITY quota "600">]>'
                    b'<d:multistatus xmlns:d="DAV:">'
                    b'<d:quota-available-bytes>&quota;</d:quota-available-bytes>'
                    b'</d:multistatus>'
                ),
            )

        with self.assertRaises(StorageConnectorResponseError):
            await StorageConnectorProbe(
                transport=httpx.MockTransport(entity_xml_handler),
                resolver=public_resolver,
            ).probe(
                connector(kind="webdav", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(),
            )

        def oversized_xml_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(207, content=b"123456789")

        bounded_probe = StorageConnectorProbe(
            transport=httpx.MockTransport(oversized_xml_handler),
            resolver=public_resolver,
        )
        bounded_probe.MAX_WEBDAV_RESPONSE_BYTES = 8
        with self.assertRaises(StorageConnectorResponseError):
            await bounded_probe.probe(
                connector(kind="webdav", endpoint_url="https://storage.test"),
                StorageConnectorCredentials(),
            )


class StorageConnectorAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_environment = settings.environment
        self.original_admin_keys = settings.api.api_keys
        self.original_node_keys = settings.api.node_api_keys
        settings.environment = "production"
        settings.api.api_keys = "storage-admin-test"
        settings.api.node_api_keys = "storage-node-test"

        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.factory()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()
        settings.environment = self.original_environment
        settings.api.api_keys = self.original_admin_keys
        settings.api.node_api_keys = self.original_node_keys

    def service_for(
        self,
        handler,
        *,
        key: str = FERNET_KEY,
        resolver=public_resolver,
    ) -> StorageConnectorService:
        return StorageConnectorService(
            StorageConnectorRepository(self.session),
            NodeRepository(self.session),
            cipher=StorageCredentialCipher(key),
            probe=StorageConnectorProbe(
                transport=httpx.MockTransport(handler),
                resolver=resolver,
            ),
        )

    @staticmethod
    def app_for(service: StorageConnectorService, *, privileged: bool = True) -> FastAPI:
        class ApprovedIAM:
            async def consume_approval(self, *_args, **_kwargs) -> None:
                return None

        app = FastAPI()
        app.add_exception_handler(
            RequestValidationError,
            redacted_request_validation_exception_handler,
        )
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_storage_connector_service] = lambda: service
        if privileged:
            app.dependency_overrides[get_authenticated_admin_principal] = lambda: AdminPrincipal(
                actor_id="admin_user:1:storage-test",
                auth_method="oidc",
                account_id=1,
                username="storage-test",
                role="platform_admin",
                permissions=permissions_for_role("platform_admin"),
                mfa=True,
                step_up=True,
            )
            app.dependency_overrides[get_storage_connector_iam_service] = lambda: ApprovedIAM()
        return app

    async def request(self, app: FastAPI, method: str, path: str, **kwargs) -> httpx.Response:
        headers = {
            "X-API-Key": "storage-admin-test",
            "X-Approval-ID": "apr_storage_test",
            **kwargs.pop("headers", {}),
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://control.test",
        ) as client:
            return await client.request(method, path, headers=headers, **kwargs)

    async def test_crud_test_and_database_are_redacted(self) -> None:
        outbound_authorization: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            outbound_authorization.append(request.headers["Authorization"])
            return httpx.Response(200)

        service = self.service_for(handler)
        app = self.app_for(service)
        secret = "connector-bearer-secret"
        created = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "NAS HTTP",
                "kind": "http",
                "endpoint_url": "https://nas.test/health",
                "credentials": {"bearer_token": secret},
                "metadata": {"site": "home"},
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        connector_id = body["connector_id"]
        self.assertTrue(body["has_credentials"])
        self.assertNotIn("credentials", body)
        self.assertNotIn(secret, created.text)

        stored = await service.connector_repo.get_by_connector_id(connector_id)
        self.assertIsNotNone(stored)
        self.assertNotIn(secret, stored.credentials_encrypted)
        self.assertEqual(
            service.cipher.decrypt(stored.credentials_encrypted).bearer_token.get_secret_value(),
            secret,
        )

        tested = await self.request(
            app,
            "POST",
            f"/api/storage/connectors/{connector_id}/test",
        )
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(tested.json()["status"], "healthy")
        self.assertNotIn(secret, tested.text)
        self.assertEqual(outbound_authorization, [f"Bearer {secret}"])

        fetched = await self.request(
            app,
            "GET",
            f"/api/storage/connectors/{connector_id}",
        )
        self.assertNotIn(secret, fetched.text)
        self.assertNotIn("credentials_encrypted", fetched.text)

        listed = await self.request(app, "GET", "/api/storage/connectors/")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([item["connector_id"] for item in listed.json()], [connector_id])

        patched = await self.request(
            app,
            "PATCH",
            f"/api/storage/connectors/{connector_id}",
            json={
                "name": "NAS HTTP disabled",
                "enabled": False,
                "credentials": None,
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["status"], "disabled")
        self.assertFalse(patched.json()["has_credentials"])
        stored = await service.connector_repo.get_by_connector_id(connector_id)
        self.assertIsNone(stored.credentials_encrypted)

        deleted = await self.request(
            app,
            "DELETE",
            f"/api/storage/connectors/{connector_id}",
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        missing = await self.request(
            app,
            "GET",
            f"/api/storage/connectors/{connector_id}",
        )
        self.assertEqual(missing.status_code, 404)

    async def test_egress_allowlists_persist_and_updates_reset_probe_state(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        service = self.service_for(handler)
        app = self.app_for(service)
        created = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Private NAS",
                "kind": "http",
                "endpoint_url": "https://nas.internal/health",
                "egress_allow_cidrs": ["10.4.5.6/8", "10.0.0.0/8"],
                "egress_allow_hostnames": ["NAS.INTERNAL.", "nas.internal"],
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        connector_id = created.json()["connector_id"]
        self.assertEqual(created.json()["egress_allow_cidrs"], ["10.0.0.0/8"])
        self.assertEqual(
            created.json()["egress_allow_hostnames"],
            ["nas.internal"],
        )

        stored = await service.connector_repo.get_by_connector_id(connector_id)
        self.assertEqual(stored.egress_allow_cidrs_json, '["10.0.0.0/8"]')
        self.assertEqual(stored.egress_allow_hostnames_json, '["nas.internal"]')

        tested = await self.request(
            app,
            "POST",
            f"/api/storage/connectors/{connector_id}/test",
        )
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(tested.json()["status"], "healthy")

        patched = await self.request(
            app,
            "PATCH",
            f"/api/storage/connectors/{connector_id}",
            json={
                "egress_allow_cidrs": ["192.168.20.5/24"],
                "egress_allow_hostnames": ["Backup.Internal."],
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["status"], "unknown")
        self.assertEqual(
            patched.json()["egress_allow_cidrs"],
            ["192.168.20.0/24"],
        )
        self.assertEqual(
            patched.json()["egress_allow_hostnames"],
            ["backup.internal"],
        )
        stored = await service.connector_repo.get_by_connector_id(connector_id)
        self.assertEqual(stored.egress_allow_cidrs_json, '["192.168.20.0/24"]')
        self.assertEqual(stored.egress_allow_hostnames_json, '["backup.internal"]')

    async def test_egress_denial_is_redacted_and_never_reaches_transport(self) -> None:
        resolver_calls = 0
        transport_calls = 0

        async def private_resolver(hostname: str, port: int) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            return ["10.20.30.40"]

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal transport_calls
            transport_calls += 1
            return httpx.Response(200)

        service = self.service_for(handler, resolver=private_resolver)
        app = self.app_for(service)
        created = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Denied private NAS",
                "kind": "http",
                "endpoint_url": "https://nas.internal/health",
            },
        )
        connector_id = created.json()["connector_id"]

        tested = await self.request(
            app,
            "POST",
            f"/api/storage/connectors/{connector_id}/test",
        )
        self.assertEqual(tested.status_code, 502, tested.text)
        self.assertEqual(tested.json()["error_code"], "egress_denied")
        self.assertEqual(resolver_calls, 1)
        self.assertEqual(transport_calls, 0)
        state = await service.get_connector(connector_id)
        self.assertEqual(state.status.value, "unhealthy")
        self.assertEqual(state.last_error_code, "egress_denied")

    async def test_node_key_cannot_access_admin_connector_routes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        response = await self.request(
            self.app_for(self.service_for(handler), privileged=False),
            "GET",
            "/api/storage/connectors/",
            headers={"X-API-Key": "storage-node-test"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_production_without_key_rejects_secret_and_does_not_store_it(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        service = self.service_for(handler, key="invalid-key")
        response = await self.request(
            self.app_for(service),
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Unsafe connector",
                "kind": "http",
                "endpoint_url": "https://nas.test",
                "credentials": {"password": "plaintext-must-not-store"},
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("plaintext-must-not-store", response.text)
        self.assertEqual(await service.connector_repo.count(), 0)

    async def test_upstream_error_is_mapped_without_leaking_credentials(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="upstream secret diagnostics")

        service = self.service_for(handler)
        app = self.app_for(service)
        secret = "webdav-password-secret"
        created = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "NAS WebDAV",
                "kind": "webdav",
                "endpoint_url": "https://nas.test/dav",
                "credentials": {"username": "nas", "password": secret},
            },
        )
        connector_id = created.json()["connector_id"]

        tested = await self.request(
            app,
            "POST",
            f"/api/storage/connectors/{connector_id}/test",
        )
        self.assertEqual(tested.status_code, 502)
        self.assertEqual(tested.json()["error_code"], "authentication_failed")
        serialized = json.dumps(tested.json())
        self.assertNotIn(secret, serialized)
        self.assertNotIn("upstream secret diagnostics", serialized)

        connector_state = await service.get_connector(connector_id)
        self.assertEqual(connector_state.status.value, "unhealthy")
        self.assertEqual(connector_state.last_error_code, "authentication_failed")

    async def test_validation_errors_never_echo_submitted_secret_values(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        service = self.service_for(handler)
        app = self.app_for(service)
        oversized_secret = "validation-secret-value-" * 400
        invalid_credential = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Invalid credential",
                "kind": "http",
                "endpoint_url": "https://nas.test",
                "credentials": {"password": oversized_secret},
            },
        )
        self.assertEqual(invalid_credential.status_code, 422)
        self.assertNotIn(oversized_secret, invalid_credential.text)
        self.assertNotIn('"input"', invalid_credential.text)

        metadata_secret = "metadata-secret-must-not-leak"
        invalid_metadata = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Invalid metadata",
                "kind": "http",
                "endpoint_url": "https://nas.test",
                "metadata": {"nested": {"password": metadata_secret}},
            },
        )
        self.assertEqual(invalid_metadata.status_code, 422)
        self.assertNotIn(metadata_secret, invalid_metadata.text)
        self.assertNotIn('"input"', invalid_metadata.text)

        encoded_traversal = await self.request(
            app,
            "POST",
            "/api/storage/connectors/",
            json={
                "name": "Invalid traversal",
                "kind": "webdav",
                "endpoint_url": "https://nas.test/dav/%2e%2e/private",
            },
        )
        self.assertEqual(encoded_traversal.status_code, 422)
        self.assertEqual(await service.connector_repo.count(), 0)


if __name__ == "__main__":
    unittest.main()
