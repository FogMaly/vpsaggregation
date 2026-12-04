from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI
from pydantic import ValidationError

from app.api.routes.overlay import (
    get_overlay_iam_service,
    get_overlay_service,
    router,
)
from app.core.audit_context import (
    clear_mutation_evidence,
    initialize_audit_context,
    mutation_evidence,
    reset_audit_context,
)
from app.core.auth import AdminPrincipal, get_authenticated_admin_principal
from app.core.config import settings
from app.core.overlay_config import OverlaySettings
from app.core.rbac import permissions_for_role
from app.services.overlay_service import (
    OverlayConfigurationError,
    OverlayMutationOutcomeUnknownError,
    OverlayResponseError,
    OverlayService,
    OverlayUpstreamError,
    PreAuthKeyCreationIntent,
)


MANAGEMENT_KEY = "headscale-management-secret"


def overlay_config(
    *,
    provider: str = "headscale",
    url: str = "https://headscale.test/control/",
    api_key: str = MANAGEMENT_KEY,
    timeout_seconds: float = 1.0,
    login_url: str = "https://mesh.test",
    enrollment_user_id: int = 1,
    policy_mode: str = "file",
) -> OverlaySettings:
    return OverlaySettings(
        _env_file=None,
        provider=provider,
        headscale_url=url,
        headscale_api_key=api_key,
        headscale_login_url=login_url,
        enrollment_user_id=enrollment_user_id,
        timeout_seconds=timeout_seconds,
        policy_mode=policy_mode,
    )


class OverlayConfigTests(unittest.TestCase):
    def test_url_rejects_credentials_query_and_unknown_schemes(self) -> None:
        invalid_urls = (
            "ftp://headscale.test",
            "https://admin:secret@headscale.test",
            "https://headscale.test?token=secret",
            "not-a-url",
        )
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValidationError):
                overlay_config(url=url)

    def test_disabled_is_the_default(self) -> None:
        config = OverlaySettings(_env_file=None)
        self.assertEqual(config.provider, "disabled")

    def test_device_login_url_requires_tls_outside_loopback(self) -> None:
        with self.assertRaises(ValidationError):
            overlay_config(login_url="http://headscale.test")
        config = overlay_config(login_url="http://127.0.0.1:8080")
        self.assertEqual(config.headscale_login_url, "http://127.0.0.1:8080")

    def test_private_ca_requires_an_absolute_path_and_tls_verification(self) -> None:
        with self.assertRaises(ValidationError):
            OverlaySettings(
                _env_file=None,
                provider="headscale",
                headscale_url="https://headscale.test",
                headscale_ca_file="relative-ca.pem",
            )
        with self.assertRaises(ValidationError):
            OverlaySettings(
                _env_file=None,
                provider="headscale",
                headscale_url="https://headscale.test",
                headscale_ca_file="/run/secrets/headscale-ca.pem",
                verify_tls=False,
            )

    def test_private_ca_builds_a_verified_ssl_context(self) -> None:
        with tempfile.NamedTemporaryFile() as handle:
            config = overlay_config()
            config.headscale_ca_file = handle.name
            service = OverlayService(config)
            with self.assertRaises(OverlayConfigurationError):
                service._tls_verify()


class OverlayRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.original_environment = settings.environment
        self.original_admin_keys = settings.api.api_keys
        settings.environment = "production"
        settings.api.api_keys = "control-admin-key"

    def tearDown(self) -> None:
        settings.environment = self.original_environment
        settings.api.api_keys = self.original_admin_keys

    @staticmethod
    def app_for(service: OverlayService, *, privileged: bool = False) -> FastAPI:
        class ApprovedIAM:
            async def consume_approval(self, *_args, **_kwargs) -> None:
                return None

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_overlay_service] = lambda: service
        if privileged:
            app.dependency_overrides[get_authenticated_admin_principal] = lambda: AdminPrincipal(
                actor_id="admin_user:1:network-test",
                auth_method="oidc",
                account_id=1,
                username="network-test",
                role="platform_admin",
                permissions=permissions_for_role("platform_admin"),
                mfa=True,
                step_up=True,
            )
            app.dependency_overrides[get_overlay_iam_service] = lambda: ApprovedIAM()
        return app

    async def request(
        self,
        app: FastAPI,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        **kwargs,
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if authenticated:
            headers["X-API-Key"] = "control-admin-key"
            headers.setdefault("X-Approval-ID", "apr_overlay_test")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://control.test",
        ) as client:
            return await client.request(method, path, headers=headers, **kwargs)

    async def test_health_is_admin_only_and_proves_authenticated_control(self) -> None:
        observed_requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            observed_requests.append(request)
            if request.url.host == "mesh.test" and request.url.path == "/health":
                return httpx.Response(200, json={"status": "pass"})
            responses = {
                "/control/api/v1/node": {"nodes": []},
                "/control/api/v1/preauthkey": {"preAuthKeys": []},
                "/control/api/v1/user": {"users": [{"id": "1", "name": "operator"}]},
                "/control/api/v1/policy": {"policy": "{}"},
            }
            return httpx.Response(200, json=responses[request.url.path])

        service = OverlayService(overlay_config(), transport=httpx.MockTransport(handler))
        app = self.app_for(service)

        anonymous = await self.request(app, "GET", "/api/overlay/health", authenticated=False)
        self.assertEqual(anonymous.status_code, 401)
        response = await self.request(app, "GET", "/api/overlay/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"provider": "headscale", "status": "healthy"})
        self.assertEqual(len(observed_requests), 5)
        login_probe = next(
            request for request in observed_requests if request.url.host == "mesh.test"
        )
        self.assertEqual(login_probe.url.path, "/health")
        self.assertNotIn("authorization", login_probe.headers)
        management = [
            request for request in observed_requests if request.url.host == "headscale.test"
        ]
        self.assertEqual(
            {request.url.path for request in management},
            {
                "/control/api/v1/node",
                "/control/api/v1/preauthkey",
                "/control/api/v1/user",
                "/control/api/v1/policy",
            },
        )
        self.assertTrue(
            all(
                request.headers.get("authorization") == f"Bearer {MANAGEMENT_KEY}"
                for request in management
            )
        )

    async def test_list_nodes_filters_headscale_cryptographic_keys(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/control/api/v1/node")
            self.assertEqual(request.headers["Authorization"], f"Bearer {MANAGEMENT_KEY}")
            return httpx.Response(
                200,
                json={
                    "nodes": [
                        {
                            "id": 7,
                            "name": "storage-uk",
                            "givenName": "storage-uk",
                            "user": {"id": "1", "name": "operator"},
                            "ipAddresses": ["100.64.0.7", "fd7a:115c:a1e0::7"],
                            "online": True,
                            "lastSeen": "2026-07-14T02:00:00.685845497Z",
                            "expiry": "2026-07-14T03:00:00.999999999Z",
                            "createdAt": "2026-07-01T00:00:00.123456789+00:00",
                            "tags": ["tag:storage", "tag:relay"],
                            "availableRoutes": ["10.42.0.0/16"],
                            "approvedRoutes": ["10.42.0.0/16"],
                            "subnetRoutes": ["10.42.0.0/16"],
                            "machineKey": "machine-secret",
                            "nodeKey": "node-secret",
                            "discoKey": "disco-secret",
                        }
                    ]
                },
            )

        service = OverlayService(overlay_config(), transport=httpx.MockTransport(handler))
        response = await self.request(self.app_for(service), "GET", "/api/overlay/nodes")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["nodes"][0]["id"], "7")
        self.assertEqual(body["nodes"][0]["user_id"], "1")
        self.assertEqual(body["nodes"][0]["tags"], ["tag:storage", "tag:relay"])
        self.assertEqual(body["nodes"][0]["available_routes"], ["10.42.0.0/16"])
        self.assertEqual(body["nodes"][0]["approved_routes"], ["10.42.0.0/16"])
        self.assertEqual(body["nodes"][0]["subnet_routes"], ["10.42.0.0/16"])
        self.assertEqual(body["nodes"][0]["last_seen"], "2026-07-14T02:00:00.685845Z")
        self.assertEqual(body["nodes"][0]["created_at"], "2026-07-01T00:00:00.123456Z")
        self.assertEqual(body["nodes"][0]["expiry"], "2026-07-14T03:00:00.999999Z")
        serialized = json.dumps(body)
        for secret in ("machine-secret", "node-secret", "disco-secret", MANAGEMENT_KEY):
            self.assertNotIn(secret, serialized)

    async def test_create_preauth_key_is_expiring_and_one_time_by_default(self) -> None:
        outbound: list[dict] = []
        inventory_reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/control/api/v1/preauthkey")
            self.assertEqual(request.headers["Authorization"], f"Bearer {MANAGEMENT_KEY}")
            nonlocal inventory_reads
            if request.method == "GET":
                inventory_reads += 1
                if inventory_reads == 1:
                    return httpx.Response(200, json={"preAuthKeys": []})
                return httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "1",
                                "user": {"id": "1", "name": "tag-admin"},
                                # Headscale omits false boolean fields.
                                "expiration": "2026-07-14T02:15:00Z",
                                "aclTags": ["tag:storage"],
                            }
                        ]
                    },
                )
            self.assertEqual(request.method, "POST")
            outbound.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "preAuthKey": {
                        "id": "1",
                        "key": "tskey-auth-once",
                        "expiration": "2026-07-14T02:15:00Z",
                    }
                },
            )

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
        )
        audit_tokens = initialize_audit_context(
            "POST",
            "/api/overlay/preauth-keys",
        )
        try:
            response = await self.request(
                self.app_for(service, privileged=True),
                "POST",
                "/api/overlay/preauth-keys",
                json={"user_id": 1, "acl_tags": ["tag:storage"]},
            )
            evidence = mutation_evidence()
        finally:
            clear_mutation_evidence()
            reset_audit_context(audit_tokens)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["key"], "tskey-auth-once")
        self.assertNotIn(MANAGEMENT_KEY, response.text)
        self.assertEqual(
            outbound,
            [
                {
                    "user": "1",
                    "reusable": False,
                    "ephemeral": False,
                    "expiration": "2026-07-14T02:15:00Z",
                    "aclTags": ["tag:storage"],
                }
            ],
        )
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].resource_type, "overlay_preauth_key")
        self.assertEqual(evidence[0].resource_id, "1")
        self.assertIsNone(evidence[0].before)
        self.assertEqual(evidence[0].after["acl_tags"], ["tag:storage"])
        self.assertNotIn("key", evidence[0].after)
        self.assertEqual(
            evidence[0].metadata["secret_fields_omitted"],
            ["key"],
        )

    async def test_legacy_node_enrollment_fails_closed_without_consuming_approval(self) -> None:
        provider_calls = 0
        approval_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal provider_calls
            provider_calls += 1
            return httpx.Response(500)

        class TrackingIAM:
            async def consume_approval(self, *_args, **_kwargs) -> None:
                nonlocal approval_calls
                approval_calls += 1

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
        )
        app = self.app_for(service, privileged=True)
        app.dependency_overrides[get_overlay_iam_service] = lambda: TrackingIAM()
        response = await self.request(
            app,
            "POST",
            "/api/overlay/node-enrollment",
            json={"node_id": "node-a"},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(
            response.json()["detail"],
            "Legacy node enrollment is disabled; use /api/device-enrollments",
        )
        self.assertEqual(provider_calls, 0)
        self.assertEqual(approval_calls, 0)

        operation = app.openapi()["paths"]["/api/overlay/node-enrollment"]["post"]
        self.assertTrue(operation["deprecated"])
        self.assertIn("409", operation["responses"])
        self.assertNotIn("201", operation["responses"])

    async def test_preauth_readback_mismatch_is_expired_and_rejected(self) -> None:
        base = {
            "id": "41",
            "user": {"id": "1"},
            "expiration": "2026-07-14T02:15:00Z",
            "aclTags": ["tag:quarantine"],
        }
        mismatches = (
            {**base, "user": {"id": "2"}},
            {**base, "aclTags": ["tag:storage"]},
            {**base, "ephemeral": True},
            {**base, "expiration": "2026-07-14T02:30:00Z"},
        )
        for mismatch in mismatches:
            with self.subTest(mismatch=mismatch):
                inventory_reads = 0
                expire_calls = 0

                def handler(request: httpx.Request) -> httpx.Response:
                    nonlocal inventory_reads, expire_calls
                    if request.url.path.endswith("/preauthkey/expire"):
                        expire_calls += 1
                        return httpx.Response(200, json={})
                    if request.method == "POST":
                        return httpx.Response(
                            200,
                            json={
                                "preAuthKey": {
                                    "id": "41",
                                    "key": "tskey-mismatch-secret",
                                }
                            },
                        )
                    inventory_reads += 1
                    if inventory_reads == 1:
                        return httpx.Response(200, json={"preAuthKeys": []})
                    observed = mismatch
                    if expire_calls:
                        observed = {**mismatch, "used": True}
                    return httpx.Response(200, json={"preAuthKeys": [observed]})

                service = OverlayService(
                    overlay_config(),
                    transport=httpx.MockTransport(handler),
                    now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
                )
                with self.assertRaises(OverlayUpstreamError):
                    await service.create_preauth_key(
                        user_id=1,
                        expiration_seconds=900,
                        acl_tags=("tag:quarantine",),
                    )
                self.assertEqual(expire_calls, 1)

    async def test_preauth_inventory_parses_rfc3339_nanoseconds(self) -> None:
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "45",
                                "user": {"id": "1", "name": "tag-admin"},
                                "expiration": "2026-07-19T19:26:18.685845497Z",
                                "createdAt": "2026-07-19T19:11:18.123456789+00:00",
                                "aclTags": ["tag:quarantine"],
                            }
                        ]
                    },
                )
            ),
        )
        observed = (await service.list_preauth_keys())[0]
        self.assertEqual(observed.expiration.microsecond, 685845)
        assert observed.created_at is not None
        self.assertEqual(observed.created_at.microsecond, 123456)
        self.assertEqual(observed.expiration.tzinfo, timezone.utc)

    async def test_crash_reconciliation_candidate_includes_consumed_one_use_key(self) -> None:
        expiration = datetime(2026, 7, 21, 14, 15, tzinfo=timezone.utc)
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "1",
                                "user": {"id": "2"},
                                "used": False,
                                "expiration": "2026-07-20T00:00:00Z",
                            },
                            {
                                "id": "2",
                                "user": {"id": "2"},
                                "used": True,
                                "expiration": "2026-07-21T14:15:00Z",
                                "aclTags": ["tag:quarantine"],
                            },
                        ]
                    },
                )
            ),
        )
        candidates = await service.preauth_key_creation_candidates(
            PreAuthKeyCreationIntent(
                user_id=2,
                reusable=False,
                ephemeral=False,
                expiration=expiration,
                acl_tags=("tag:quarantine",),
                before_key_ids=("1",),
            )
        )
        self.assertEqual([item.id for item in candidates], ["2"])
        self.assertTrue(candidates[0].used)

    async def test_candidate_created_at_window_excludes_unrelated_exact_matches(self) -> None:
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "2",
                                "user": {"id": "2"},
                                "used": True,
                                "expiration": "2026-07-21T14:15:00Z",
                                "createdAt": "2026-07-21T13:58:59Z",
                                "aclTags": ["tag:quarantine"],
                            },
                            {
                                "id": "3",
                                "user": {"id": "2"},
                                "used": True,
                                "expiration": "2026-07-21T14:15:00Z",
                                "createdAt": "2026-07-21T14:00:01Z",
                                "aclTags": ["tag:quarantine"],
                            },
                            {
                                "id": "4",
                                "user": {"id": "2"},
                                "used": True,
                                "expiration": "2026-07-21T14:15:00Z",
                                "createdAt": "2026-07-21T14:02:01Z",
                                "aclTags": ["tag:quarantine"],
                            },
                        ]
                    },
                )
            ),
        )
        candidates = await service.preauth_key_creation_candidates(
            PreAuthKeyCreationIntent(
                user_id=2,
                reusable=False,
                ephemeral=False,
                expiration=datetime(2026, 7, 21, 14, 15, tzinfo=timezone.utc),
                acl_tags=("tag:quarantine",),
                before_key_ids=(),
                creation_started_at=datetime(
                    2026, 7, 21, 14, 0, tzinfo=timezone.utc
                ),
            )
        )
        self.assertEqual([item.id for item in candidates], ["3"])

    async def test_reusable_preauth_create_requires_reusable_readback(self) -> None:
        reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal reads
            if request.method == "POST":
                payload = json.loads(request.content)
                self.assertTrue(payload["reusable"])
                return httpx.Response(
                    200,
                    json={"preAuthKey": {"id": "46", "key": "tskey-reusable"}},
                )
            reads += 1
            keys = []
            if reads > 1:
                keys = [
                    {
                        "id": "46",
                        "user": {"id": "1"},
                        "reusable": True,
                        "expiration": "2026-07-14T02:15:00Z",
                        "aclTags": [],
                    }
                ]
            return httpx.Response(200, json={"preAuthKeys": keys})

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
        )
        created = await service.create_preauth_key(
            user_id=1,
            expiration_seconds=900,
            reusable=True,
        )
        self.assertTrue(created.reusable)

    async def test_duplicate_authoritative_node_tags_are_rejected(self) -> None:
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "nodes": [
                            {
                                "id": "52",
                                "name": "malformed-tags",
                                "ipAddresses": [],
                                "tags": ["tag:quarantine", "tag:quarantine"],
                            }
                        ]
                    },
                )
            ),
        )
        with self.assertRaises(OverlayResponseError):
            await service.list_nodes()

    async def test_preauth_timeout_inventory_diff_is_cleaned_and_reported_unknown(self) -> None:
        created = False
        expired = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal created, expired
            if request.url.path.endswith("/preauthkey/expire"):
                expired = True
                return httpx.Response(200, json={})
            if request.method == "POST":
                created = True
                raise httpx.ReadTimeout("unknown outcome", request=request)
            if not created:
                return httpx.Response(200, json={"preAuthKeys": []})
            return httpx.Response(
                200,
                json={
                    "preAuthKeys": [
                        {
                            "id": "42",
                            "user": {"id": "1"},
                            "used": expired,
                            "expiration": "2026-07-14T02:15:00Z",
                            "aclTags": ["tag:quarantine"],
                        }
                    ]
                },
            )

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
        )
        with self.assertRaises(OverlayMutationOutcomeUnknownError) as raised:
            await service.create_preauth_key(
                user_id=1,
                expiration_seconds=900,
                acl_tags=("tag:quarantine",),
            )
        self.assertEqual(raised.exception.candidate_ids, ("42",))
        self.assertTrue(raised.exception.cleanup_confirmed)
        self.assertTrue(expired)

    async def test_known_preauth_id_cleanup_failure_keeps_candidate(self) -> None:
        inventory_reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal inventory_reads
            if request.url.path.endswith("/preauthkey/expire"):
                return httpx.Response(503, json={})
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json={"preAuthKey": {"id": "43", "key": "tskey-never-returned"}},
                )
            inventory_reads += 1
            if inventory_reads == 1:
                return httpx.Response(200, json={"preAuthKeys": []})
            return httpx.Response(503, json={})

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
        )
        with self.assertRaises(OverlayMutationOutcomeUnknownError) as raised:
            await service.create_preauth_key(
                user_id=1,
                expiration_seconds=900,
                acl_tags=("tag:quarantine",),
            )
        self.assertEqual(raised.exception.candidate_ids, ("43",))
        self.assertFalse(raised.exception.cleanup_confirmed)
        self.assertNotIn("tskey-never-returned", repr(raised.exception))

    async def test_created_secret_dataclasses_hide_raw_keys_from_repr(self) -> None:
        from app.services.overlay_service import CreatedNodeEnrollment, CreatedPreAuthKey

        created = CreatedPreAuthKey(
            provider="headscale",
            id="44",
            key="tskey-pak-raw-secret",
            user_id=1,
            reusable=False,
            ephemeral=False,
            expiration="2026-07-14T02:15:00Z",
            acl_tags=["tag:quarantine"],
        )
        enrollment = CreatedNodeEnrollment(
            provider="headscale",
            login_server="https://mesh.test",
            auth_key="tskey-enrollment-raw-secret",
            expiration="2026-07-14T02:15:00Z",
            provider_key_id="44",
        )
        self.assertNotIn(created.key, repr(created))
        self.assertNotIn(enrollment.auth_key, repr(enrollment))

    async def test_set_node_tags_requires_exact_inventory_readback(self) -> None:
        reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal reads
            if request.method == "POST":
                self.assertEqual(json.loads(request.content), {"tags": ["tag:storage"]})
                return httpx.Response(200, json={})
            reads += 1
            return httpx.Response(
                200,
                json={
                    "nodes": [
                        {
                            "id": "51",
                            "name": "quarantined-node",
                            "ipAddresses": [],
                            "tags": ["tag:storage" if reads == 1 else "tag:compute"],
                        }
                    ]
                },
            )

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
        )
        observed = await service.set_node_tags_verified("51", ("tag:storage",))
        self.assertEqual(observed.tags, ["tag:storage"])

        with self.assertRaises(OverlayUpstreamError):
            await service.set_node_tags_verified("51", ("tag:storage",))

    async def test_create_payload_uses_strict_validation_and_forbids_extras(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(500)

        app = self.app_for(
            OverlayService(overlay_config(), transport=httpx.MockTransport(handler)),
            privileged=True,
        )
        invalid_payloads = (
            {"user_id": "1"},
            {"user_id": 0},
            {"user_id": 1, "expiration_seconds": "3600"},
            {"user_id": 1, "reusable": "false"},
            {"user_id": 1, "acl_tags": ["storage"]},
            {"user_id": 1, "acl_tags": ["tag:invalid_name"]},
            {"user_id": 1, "acl_tags": ["tag:1invalid"]},
            {"user_id": 1, "acl_tags": ["tag:storage", "tag:storage"]},
            {"user_id": 1, "unexpected": True},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                response = await self.request(
                    app,
                    "POST",
                    "/api/overlay/preauth-keys",
                    json=payload,
                )
                self.assertEqual(response.status_code, 422)
        self.assertEqual(calls, 0)

    async def test_quarantine_tag_is_rejected_before_approval_or_provider_call(self) -> None:
        provider_calls = 0
        approval_calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal provider_calls
            provider_calls += 1
            return httpx.Response(500)

        class TrackingIAM:
            async def consume_approval(self, *_args, **_kwargs) -> None:
                nonlocal approval_calls
                approval_calls += 1

        app = self.app_for(
            OverlayService(
                overlay_config(),
                transport=httpx.MockTransport(handler),
            ),
            privileged=True,
        )
        app.dependency_overrides[get_overlay_iam_service] = lambda: TrackingIAM()
        response = await self.request(
            app,
            "POST",
            "/api/overlay/preauth-keys",
            json={"user_id": 1, "acl_tags": ["tag:quarantine"]},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("tag:quarantine is reserved", response.text)
        self.assertEqual(provider_calls, 0)
        self.assertEqual(approval_calls, 0)

    async def test_disabled_provider_returns_explicit_503(self) -> None:
        service = OverlayService(overlay_config(provider="disabled", url="", api_key=""))
        response = await self.request(self.app_for(service), "GET", "/api/overlay/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "Overlay provider is disabled")

    async def test_timeout_maps_to_504_without_leaking_exception(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout(
                f"timeout while using {MANAGEMENT_KEY}",
                request=request,
            )

        service = OverlayService(overlay_config(), transport=httpx.MockTransport(handler))
        response = await self.request(self.app_for(service), "GET", "/api/overlay/nodes")
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["detail"], "Overlay provider timed out")
        self.assertNotIn(MANAGEMENT_KEY, response.text)

    async def test_upstream_error_body_and_api_key_are_not_exposed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401,
                json={"error": f"bad credential {MANAGEMENT_KEY}"},
            )

        service = OverlayService(overlay_config(), transport=httpx.MockTransport(handler))
        response = await self.request(self.app_for(service), "GET", "/api/overlay/nodes")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "Overlay provider authentication failed")
        self.assertNotIn(MANAGEMENT_KEY, response.text)

    async def test_malformed_upstream_payload_maps_to_safe_502(self) -> None:
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, text="not-json")),
        )
        response = await self.request(self.app_for(service), "GET", "/api/overlay/nodes")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "Overlay provider is unavailable")

    async def test_expire_node_404_requires_verified_absence(self) -> None:
        requests: list[tuple[str, str]] = []

        def absent_handler(request: httpx.Request) -> httpx.Response:
            requests.append((request.method, request.url.path))
            if request.method == "POST":
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"nodes": []})

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(absent_handler),
        )
        await service.expire_node_verified("7")
        self.assertEqual(
            requests,
            [("POST", "/control/api/v1/node/7/expire"), ("GET", "/control/api/v1/node")],
        )

        def present_handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(404, json={})
            return httpx.Response(
                200,
                json={
                    "nodes": [
                        {
                            "id": "7",
                            "name": "still-present",
                            "ipAddresses": [],
                            "online": False,
                            "tags": [],
                        }
                    ]
                },
            )

        present = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(present_handler),
        )
        with self.assertRaises(OverlayUpstreamError):
            await present.expire_node_verified("7")

    async def test_expire_preauth_key_404_requires_used_expired_or_absent_key(self) -> None:
        def absent_handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"preAuthKeys": []})

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(absent_handler),
        )
        await service.expire_preauth_key_verified("8")

        def active_handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(404, json={})
            return httpx.Response(
                200,
                json={
                    "preAuthKeys": [
                        {
                            "id": "8",
                            "user": {"id": "1"},
                            "used": False,
                            "expiration": "2099-01-01T00:00:00Z",
                        }
                    ]
                },
            )

        active = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(active_handler),
        )
        with self.assertRaises(OverlayUpstreamError):
            await active.expire_preauth_key_verified("8")

    async def test_used_reusable_preauth_key_is_still_active_until_expired(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json={
                    "preAuthKeys": [
                        {
                            "id": "81",
                            "user": {"id": "1"},
                            "reusable": True,
                            "used": True,
                            "expiration": "2099-01-01T00:00:00Z",
                        }
                    ]
                },
            )

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
        )
        self.assertFalse(await service.preauth_key_is_expired_or_inactive("81"))
        with self.assertRaises(OverlayUpstreamError):
            await service.expire_preauth_key_verified("81")

    async def test_revoke_enrollment_expires_node_that_consumed_key(self) -> None:
        requests: list[tuple[str, str]] = []
        node_reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal node_reads
            requests.append((request.method, request.url.path))
            if request.url.path.endswith("/preauthkey/expire"):
                return httpx.Response(200, json={})
            if request.url.path.endswith("/preauthkey"):
                return httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "8",
                                "user": {"id": "1"},
                                "used": True,
                                "expiration": "2026-07-14T02:15:00Z",
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/node/9/expire"):
                return httpx.Response(200, json={})
            if request.url.path.endswith("/node"):
                node_reads += 1
                expiry = None if node_reads == 1 else "2026-07-14T01:59:00Z"
                return httpx.Response(
                    200,
                    json={
                        "nodes": [
                            {
                                "id": "9",
                                "name": "raced-node",
                                "ipAddresses": [],
                                "online": False,
                                "tags": [],
                                "expiry": expiry,
                                "preAuthKey": {"id": "8"},
                            }
                        ]
                    },
                )
            return httpx.Response(500)

        async def no_sleep(_delay: float) -> None:
            return None

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
            sleep=no_sleep,
        )
        await service.revoke_enrollment_verified("8")
        self.assertIn(("POST", "/control/api/v1/node/9/expire"), requests)
        self.assertTrue(await service.enrollment_is_revoked("8"))

    async def test_revoke_enrollment_drains_late_arriving_consumed_node(self) -> None:
        node_reads = 0
        node_expired = False
        sleeps: list[float] = []

        async def no_sleep(delay: float) -> None:
            sleeps.append(delay)

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal node_reads, node_expired
            if request.url.path.endswith("/preauthkey/expire"):
                return httpx.Response(200, json={})
            if request.url.path.endswith("/preauthkey"):
                return httpx.Response(
                    200,
                    json={
                        "preAuthKeys": [
                            {
                                "id": "8",
                                "user": {"id": "1"},
                                "used": True,
                                "expiration": "2026-07-14T02:15:00Z",
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/node/10/expire"):
                node_expired = True
                return httpx.Response(200, json={})
            if request.url.path.endswith("/node"):
                node_reads += 1
                nodes = []
                if node_reads >= 3:
                    nodes = [
                        {
                            "id": "10",
                            "name": "late-consumer",
                            "ipAddresses": [],
                            "online": False,
                            "tags": [],
                            "expiry": (
                                "2026-07-14T01:59:00Z" if node_expired else None
                            ),
                            "preAuthKey": {"id": "8"},
                        }
                    ]
                return httpx.Response(200, json={"nodes": nodes})
            return httpx.Response(500)

        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 14, 2, 0, tzinfo=timezone.utc),
            sleep=no_sleep,
        )
        await service.revoke_enrollment_verified("8")
        self.assertTrue(node_expired)
        self.assertGreaterEqual(node_reads, 6)
        self.assertEqual(sleeps, [0.2, 0.2])
        self.assertTrue(await service.enrollment_is_revoked("8"))

    async def test_policy_readback_normalizes_bounded_hujson(self) -> None:
        policy = r'''
        {
          // HuJSON line comments are allowed between JSON tokens.
          "groups": {
            "group:operators": ["operator@",],
          },
          /* Block comments and a final object comma are also valid. */
          "grants": [
            {
              "src": ["group:operators"],
              "dst": ["group:operators"],
              "ip": ["tcp:443",],
              "note": "https://mesh.test/path/*literal*/,}",
            },
          ],
        }
        '''
        service = OverlayService(
            overlay_config(),
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"policy": policy})
            ),
        )

        observed = await service.read_policy()

        self.assertEqual(observed["groups"], {"group:operators": ["operator@"]})
        self.assertEqual(observed["grants"][0]["ip"], ["tcp:443"])
        self.assertEqual(
            observed["grants"][0]["note"],
            "https://mesh.test/path/*literal*/,}",
        )

    async def test_policy_readback_rejects_syntax_outside_hujson(self) -> None:
        malformed = (
            '{unquoted: true}',
            "{'single-quoted': true}",
            '{"duplicate": 1, "duplicate": 2}',
            '{"unterminated": true, /* comment}',
            '{"constant": NaN}',
            '{"overflow": 1e999}',
            '{"empty-array-comma": [,]}',
            '{"double-comma": [1,,]}',
            '{,"empty-object-comma": true}',
        )
        for policy in malformed:
            with self.subTest(policy=policy):
                service = OverlayService(
                    overlay_config(),
                    transport=httpx.MockTransport(
                        lambda request, policy=policy: httpx.Response(
                            200, json={"policy": policy}
                        )
                    ),
                )
                with self.assertRaises(OverlayResponseError):
                    await service.read_policy()

    async def test_policy_readback_rejects_wrong_type_size_and_root(self) -> None:
        payloads = (
            {"policy": {"grants": []}},
            {"policy": '["not-an-object"]'},
            {"policy": '{"value":"' + ("x" * OverlayService.MAX_POLICY_BYTES) + '"}'},
        )
        for payload in payloads:
            with self.subTest(policy_type=type(payload["policy"]).__name__):
                service = OverlayService(
                    overlay_config(),
                    transport=httpx.MockTransport(
                        lambda request, payload=payload: httpx.Response(200, json=payload)
                    ),
                )
                with self.assertRaises(OverlayResponseError):
                    await service.read_policy()

    async def test_policy_readback_rejects_deep_or_excessive_structures(self) -> None:
        class TightlyBoundedOverlayService(OverlayService):
            MAX_POLICY_DEPTH = 2
            MAX_POLICY_VALUES = 4

        policies = (
            '{"too-deep": [["value"]]}',
            '{"too-many": [1, 2, 3]}',
        )
        for policy in policies:
            with self.subTest(policy=policy):
                service = TightlyBoundedOverlayService(
                    overlay_config(),
                    transport=httpx.MockTransport(
                        lambda request, policy=policy: httpx.Response(
                            200, json={"policy": policy}
                        )
                    ),
                )
                with self.assertRaises(OverlayResponseError):
                    await service.read_policy()

    async def test_database_policy_publish_checks_before_put(self) -> None:
        requests: list[tuple[str, str, dict | None]] = []
        artifact = {"grants": [{"src": ["group:ops"], "dst": ["tag:web"], "ip": ["tcp:443"]}]}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content) if request.content else None
            requests.append((request.method, request.url.path, payload))
            if request.method == "GET":
                return httpx.Response(200, json={"policy": json.dumps(artifact)})
            return httpx.Response(200, json={})

        service = OverlayService(
            overlay_config(policy_mode="database"),
            transport=httpx.MockTransport(handler),
        )
        await service.publish_policy(artifact)

        self.assertEqual([item[:2] for item in requests], [
            ("POST", "/control/api/v1/policy/check"),
            ("PUT", "/control/api/v1/policy"),
            ("GET", "/control/api/v1/policy"),
        ])
        self.assertEqual(requests[0][2], requests[1][2])
        assert requests[0][2] is not None
        self.assertIn('"grants"', requests[0][2]["policy"])
        self.assertNotIn(MANAGEMENT_KEY, requests[0][2]["policy"])

    async def test_database_policy_publish_rejects_readback_drift(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"policy": '{"grants": []}'})
            return httpx.Response(200, json={})

        service = OverlayService(
            overlay_config(policy_mode="database"),
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaises(OverlayUpstreamError):
            await service.publish_policy(
                {"grants": [{"src": ["node:a"], "dst": ["node:b"], "ip": ["tcp:443"]}]}
            )

    async def test_file_policy_mode_cannot_be_published_through_api(self) -> None:
        service = OverlayService(overlay_config(policy_mode="file"))
        with self.assertRaises(OverlayConfigurationError):
            await service.publish_policy({"grants": []})


if __name__ == "__main__":
    unittest.main()
