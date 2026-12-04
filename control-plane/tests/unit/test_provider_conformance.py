from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

import httpx
from pydantic import ValidationError

from app.core.enterprise_overlay_config import NetBirdSettings, TailscaleEnterpriseSettings
from app.services.enterprise_overlay_provider import NetBirdProvider, TailscaleEnterpriseProvider
from app.services.overlay_provider import (
    NETBIRD_CAPABILITIES,
    PROVIDER_CAPABILITY_MATRIX,
    TAILSCALE_ENTERPRISE_CAPABILITIES,
    NodeRevocationModel,
    OverlayCapability,
    OverlayCapabilityError,
    OverlayProvider,
    PolicyControlModel,
    RouteControlModel,
)
from app.services.overlay_service import OverlayResponseError, OverlayUpstreamError


TAILSCALE_TOKEN = "tskey-api-provider-conformance-secret"
NETBIRD_TOKEN = "nbp_provider_conformance_secret"


def tailscale_config(**overrides) -> TailscaleEnterpriseSettings:
    values = {
        "tailnet": "example.com",
        "access_token": TAILSCALE_TOKEN,
        "enrollment_tags": ("tag:vpsaggregation",),
    }
    values.update(overrides)
    return TailscaleEnterpriseSettings(**values)


def netbird_config(**overrides) -> NetBirdSettings:
    values = {
        "access_token": NETBIRD_TOKEN,
        "enrollment_group_ids": ("group-vpsaggregation",),
    }
    values.update(overrides)
    return NetBirdSettings(**values)


def tailscale_device(*, expires: str | None = None) -> dict:
    return {
        "nodeId": "node-1",
        "id": "legacy-1",
        "hostname": "edge-1",
        "name": "edge-1.example.ts.net",
        "user": "operator@example.com",
        "addresses": ["100.64.0.10", "fd7a:115c:a1e0::10"],
        "connectedToControl": True,
        "lastSeen": "2026-07-19T09:00:00Z",
        "created": "2026-07-01T00:00:00Z",
        "expires": expires,
        "tags": ["tag:vpsaggregation"],
        "advertisedRoutes": ["10.20.0.0/24"],
        "enabledRoutes": [],
        "machineKey": "must-not-escape",
        "nodeKey": "must-not-escape",
    }


def netbird_peer() -> dict:
    return {
        "id": "peer-1",
        "name": "edge-1",
        "dns_label": "edge-1.mesh.example",
        "user_id": "oidc-user-1",
        "ip": "100.90.0.10",
        "ipv6": "fd00:4e42:ab12::10",
        "connected": True,
        "last_seen": "2026-07-19T09:00:00Z",
        "created_at": "2026-07-01T00:00:00Z",
        "groups": [{"id": "group-1", "name": "admins"}],
    }


def netbird_route(*, enabled: bool) -> dict:
    return {
        "id": "route-1",
        "description": "site route",
        "network_id": "site-a",
        "enabled": enabled,
        "peer": "peer-1",
        "peer_groups": [],
        "network": "10.30.0.0/24",
        "metric": 100,
        "masquerade": True,
        "groups": ["group-consumers"],
        "keep_route": True,
        "access_control_groups": ["group-consumers"],
        "skip_auto_apply": False,
        "network_type": "IPv4",
    }


class ProviderCapabilityMatrixTests(unittest.TestCase):
    def test_matrix_names_every_capability_and_preserves_semantic_differences(self) -> None:
        self.assertEqual(
            set(PROVIDER_CAPABILITY_MATRIX),
            {"headscale", "tailscale_enterprise", "netbird"},
        )
        for capabilities in PROVIDER_CAPABILITY_MATRIX.values():
            self.assertEqual(
                set(capabilities.as_matrix()),
                {capability.value for capability in OverlayCapability},
            )

        self.assertEqual(
            TAILSCALE_ENTERPRISE_CAPABILITIES.route_model,
            RouteControlModel.APPROVAL_SET,
        )
        self.assertEqual(
            TAILSCALE_ENTERPRISE_CAPABILITIES.policy_model,
            PolicyControlModel.POLICY_FILE,
        )
        self.assertEqual(
            TAILSCALE_ENTERPRISE_CAPABILITIES.node_revocation_model,
            NodeRevocationModel.KEY_EXPIRY,
        )
        self.assertTrue(
            TAILSCALE_ENTERPRISE_CAPABILITIES.supports(OverlayCapability.GRANTS_PUBLISH)
        )

        self.assertEqual(NETBIRD_CAPABILITIES.route_model, RouteControlModel.RESOURCE_TOGGLE)
        self.assertEqual(
            NETBIRD_CAPABILITIES.policy_model,
            PolicyControlModel.RESOURCE_COLLECTION_READ_ONLY,
        )
        self.assertEqual(
            NETBIRD_CAPABILITIES.node_revocation_model,
            NodeRevocationModel.PEER_DELETE,
        )
        self.assertFalse(NETBIRD_CAPABILITIES.supports(OverlayCapability.NODE_EXPIRE))
        self.assertFalse(NETBIRD_CAPABILITIES.supports(OverlayCapability.ROUTE_APPROVAL))
        self.assertFalse(NETBIRD_CAPABILITIES.supports(OverlayCapability.POLICY_PUBLISH))
        self.assertFalse(NETBIRD_CAPABILITIES.supports(OverlayCapability.GRANTS_PUBLISH))

    def test_enterprise_configuration_is_tls_only_and_destination_bounded(self) -> None:
        invalid_tailscale = (
            {"api_url": "https://proxy.example/api/v2"},
            {"tailnet": "../../other-tailnet"},
            {"verify_tls": False},
            {"access_token": "too-short"},
            {"enrollment_tags": ()},
            {"enrollment_tags": ("group:admins",)},
        )
        for override in invalid_tailscale:
            with self.subTest(provider="tailscale", override=override), self.assertRaises(
                ValidationError
            ):
                tailscale_config(**override)

        invalid_netbird = (
            {"api_url": "http://api.netbird.example/api"},
            {"api_url": "https://user:pass@api.netbird.example/api"},
            {"api_url": "https://api.netbird.example/api?token=secret"},
            {"api_url": " https://api.netbird.example/api"},
            {"api_url": "https://api.netbird.example/api\n"},
            {"api_url": "https://api.netbird.example/management"},
            {"management_url": "http://netbird.example"},
            {
                "api_url": "https://selfhosted.example/api",
                "management_url": "https://other.example",
            },
            {"verify_tls": False},
            {"access_token": "too-short"},
        )
        for override in invalid_netbird:
            with self.subTest(provider="netbird", override=override), self.assertRaises(
                ValidationError
            ):
                netbird_config(**override)


class TailscaleEnterpriseConformanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_response_body_is_bounded_while_streaming(self) -> None:
        provider = TailscaleEnterpriseProvider(
            tailscale_config(),
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, content=b"x" * 9)
            ),
        )
        provider.MAX_RESPONSE_BYTES = 8
        with self.assertRaises(OverlayResponseError):
            await provider.list_nodes()

    async def test_node_list_filters_key_material_and_node_expiry_has_readback(self) -> None:
        requests: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], f"Bearer {TAILSCALE_TOKEN}")
            requests.append((request.method, request.url.path))
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": [tailscale_device()]})
            if request.method == "POST" and request.url.path.endswith("/device/node-1/expire"):
                return httpx.Response(200)
            if request.method == "GET" and request.url.path.endswith("/device/node-1"):
                return httpx.Response(
                    200,
                    json=tailscale_device(expires="2026-07-19T09:59:00Z"),
                )
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        provider = TailscaleEnterpriseProvider(
            tailscale_config(),
            transport=httpx.MockTransport(handler),
            now=lambda: datetime(2026, 7, 19, 10, 0, tzinfo=timezone.utc),
        )
        self.assertIsInstance(provider, OverlayProvider)
        nodes = await provider.list_nodes()
        self.assertEqual(nodes[0].id, "node-1")
        self.assertEqual(nodes[0].ip_addresses, ["100.64.0.10", "fd7a:115c:a1e0::10"])
        self.assertNotIn("must-not-escape", repr(nodes[0]))

        await provider.expire_node("node-1")
        self.assertEqual(
            requests,
            [
                ("GET", "/api/v2/tailnet/example.com/devices"),
                ("POST", "/api/v2/device/node-1/expire"),
                ("GET", "/api/v2/device/node-1"),
            ],
        )

    async def test_route_allow_and_deny_replace_the_enabled_set_with_readback(self) -> None:
        enabled_routes = ["10.10.0.0/24"]
        posted: list[list[str]] = []

        def payload() -> dict:
            return {
                "advertisedRoutes": ["10.10.0.0/24", "10.20.0.0/24"],
                "enabledRoutes": list(enabled_routes),
            }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=payload())
            if request.method == "POST":
                body = json.loads(request.content)
                self.assertEqual(set(body), {"routes"})
                enabled_routes[:] = body["routes"]
                posted.append(list(body["routes"]))
                return httpx.Response(200, json=payload())
            raise AssertionError("unexpected method")

        provider = TailscaleEnterpriseProvider(
            tailscale_config(), transport=httpx.MockTransport(handler)
        )
        observed = await provider.set_route_approval(
            "node-1", "10.20.0.0/24", enabled=True
        )
        self.assertEqual(set(observed), {"10.10.0.0/24", "10.20.0.0/24"})
        observed = await provider.set_route_approval(
            "node-1", "10.10.0.0/24", enabled=False
        )
        self.assertEqual(observed, ["10.20.0.0/24"])
        self.assertEqual(
            posted,
            [
                ["10.10.0.0/24", "10.20.0.0/24"],
                ["10.20.0.0/24"],
            ],
        )

    async def test_route_mutation_response_or_readback_mismatch_fails_closed(self) -> None:
        call = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call
            call += 1
            if call == 1:
                return httpx.Response(
                    200,
                    json={
                        "advertisedRoutes": ["10.20.0.0/24"],
                        "enabledRoutes": [],
                    },
                )
            return httpx.Response(
                200,
                json={"advertisedRoutes": ["10.20.0.0/24"], "enabledRoutes": []},
            )

        provider = TailscaleEnterpriseProvider(
            tailscale_config(), transport=httpx.MockTransport(handler)
        )
        with self.assertRaises(OverlayUpstreamError):
            await provider.set_route_approval("node-1", "10.20.0.0/24", enabled=True)
        self.assertEqual(call, 2)

    async def test_grants_policy_uses_validate_etag_publish_and_exact_readback(self) -> None:
        desired = {
            "groups": {"group:ops": ["operator@example.com"]},
            "grants": [
                {
                    "src": ["group:ops"],
                    "dst": ["tag:database"],
                    "ip": ["tcp:5432"],
                }
            ],
        }
        active_policy: dict = {"acls": []}
        requests: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal active_policy
            requests.append((request.method, request.url.path))
            if request.url.path.endswith("/acl/validate"):
                self.assertEqual(json.loads(request.content), desired)
                return httpx.Response(200, json={})
            if request.method == "GET" and request.url.path.endswith("/acl"):
                return httpx.Response(200, json=active_policy, headers={"ETag": '"rev-7"'})
            if request.method == "POST" and request.url.path.endswith("/acl"):
                self.assertEqual(request.headers["If-Match"], '"rev-7"')
                active_policy = json.loads(request.content)
                return httpx.Response(200, json=active_policy)
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        provider = TailscaleEnterpriseProvider(
            tailscale_config(), transport=httpx.MockTransport(handler)
        )
        observed = await provider.publish_policy(desired)
        self.assertEqual(observed, desired)
        self.assertEqual(
            requests,
            [
                ("POST", "/api/v2/tailnet/example.com/acl/validate"),
                ("GET", "/api/v2/tailnet/example.com/acl"),
                ("POST", "/api/v2/tailnet/example.com/acl"),
                ("GET", "/api/v2/tailnet/example.com/acl"),
            ],
        )

    async def test_policy_publish_refuses_to_write_without_etag(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.method)
            if request.url.path.endswith("/validate"):
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"acls": []})

        provider = TailscaleEnterpriseProvider(
            tailscale_config(), transport=httpx.MockTransport(handler)
        )
        with self.assertRaises(OverlayResponseError):
            await provider.publish_policy({"acls": []})
        self.assertEqual(calls, ["POST", "GET"])

    async def test_enrollment_create_and_revoke_follow_key_contract(self) -> None:
        requests: list[tuple[str, str, dict | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            requests.append((request.method, request.url.path, body))
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json={
                        "id": "key-1",
                        "key": "tskey-auth-once-secret",
                        "expires": "2026-07-19T10:15:00Z",
                    },
                )
            if request.method == "DELETE":
                return httpx.Response(200)
            if request.method == "GET":
                return httpx.Response(200, json={"id": "key-1", "invalid": True})
            raise AssertionError("unexpected method")

        provider = TailscaleEnterpriseProvider(
            tailscale_config(), transport=httpx.MockTransport(handler)
        )
        enrollment = await provider.create_node_enrollment()
        self.assertEqual(enrollment.provider_key_id, "key-1")
        create_body = requests[0][2]
        assert create_body is not None
        self.assertEqual(create_body["keyType"], "auth")
        self.assertFalse(create_body["capabilities"]["devices"]["create"]["reusable"])
        self.assertEqual(
            create_body["capabilities"]["devices"]["create"]["tags"],
            ["tag:vpsaggregation"],
        )

        await provider.revoke_enrollment("key-1")
        self.assertEqual(requests[1][0], "DELETE")
        self.assertEqual(requests[2][0], "GET")


class NetBirdConformanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_node_list_and_delete_revoke_are_not_reported_as_key_expiry(self) -> None:
        deleted = False
        requests: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal deleted
            self.assertEqual(request.headers["Authorization"], f"Token {NETBIRD_TOKEN}")
            requests.append((request.method, request.url.path))
            if request.method == "GET" and request.url.path.endswith("/peers"):
                return httpx.Response(200, json=[netbird_peer()])
            if request.method == "DELETE":
                deleted = True
                return httpx.Response(200)
            if request.method == "GET" and request.url.path.endswith("/peers/peer-1"):
                return httpx.Response(404 if deleted else 200, json={} if deleted else netbird_peer())
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        provider = NetBirdProvider(netbird_config(), transport=httpx.MockTransport(handler))
        self.assertIsInstance(provider, OverlayProvider)
        nodes = await provider.list_nodes()
        self.assertEqual(nodes[0].id, "peer-1")
        self.assertEqual(nodes[0].tags, [])
        before_unsupported = len(requests)
        with self.assertRaises(OverlayCapabilityError) as raised:
            await provider.expire_node("peer-1")
        self.assertEqual(raised.exception.capability, OverlayCapability.NODE_EXPIRE)
        self.assertEqual(len(requests), before_unsupported)

        await provider.revoke_node("peer-1")
        self.assertTrue(await provider.node_is_revoked("peer-1"))
        self.assertIn(("DELETE", "/api/peers/peer-1"), requests)

    async def test_existing_route_resource_toggle_preserves_provider_fields_and_reads_back(self) -> None:
        enabled = False
        update_payloads: list[dict] = []

        def current_route() -> dict:
            return netbird_route(enabled=enabled)

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal enabled
            if request.method == "GET" and request.url.path.endswith("/routes"):
                return httpx.Response(200, json=[current_route()])
            if request.method == "PUT":
                payload = json.loads(request.content)
                update_payloads.append(payload)
                self.assertNotIn("id", payload)
                self.assertNotIn("network_type", payload)
                self.assertNotIn("peer_groups", payload)
                enabled = payload["enabled"]
                return httpx.Response(200, json=current_route())
            if request.method == "GET" and request.url.path.endswith("/routes/route-1"):
                return httpx.Response(200, json=current_route())
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        provider = NetBirdProvider(netbird_config(), transport=httpx.MockTransport(handler))
        observed = await provider.set_route_approval(
            "peer-1", "10.30.0.0/24", enabled=True
        )
        self.assertEqual(observed, ["10.30.0.0/24"])
        self.assertEqual(update_payloads[0]["network_id"], "site-a")
        self.assertEqual(update_payloads[0]["groups"], ["group-consumers"])
        self.assertTrue(update_payloads[0]["enabled"])

        observed = await provider.set_route_approval(
            "peer-1", "10.30.0.0/24", enabled=False
        )
        self.assertEqual(observed, [])
        self.assertFalse(update_payloads[1]["enabled"])

    async def test_duplicate_route_resource_fails_closed_before_write(self) -> None:
        writes = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal writes
            if request.method == "GET":
                first = netbird_route(enabled=False)
                second = {**first, "id": "route-2"}
                return httpx.Response(200, json=[first, second])
            writes += 1
            return httpx.Response(200, json={})

        provider = NetBirdProvider(netbird_config(), transport=httpx.MockTransport(handler))
        with self.assertRaises(OverlayResponseError):
            await provider.set_route_approval("peer-1", "10.30.0.0/24", enabled=True)
        self.assertEqual(writes, 0)

    async def test_policy_collection_is_read_only_and_grants_fail_before_network(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "policy-1",
                        "name": "operators",
                        "description": "operator access",
                        "enabled": True,
                        "rules": [],
                        "source_posture_checks": [],
                    }
                ],
            )

        provider = NetBirdProvider(netbird_config(), transport=httpx.MockTransport(handler))
        observed = await provider.read_policy()
        self.assertEqual(observed["policies"][0]["id"], "policy-1")

        with self.assertRaises(OverlayCapabilityError) as policy_error:
            await provider.publish_policy({"policies": []})
        self.assertEqual(policy_error.exception.capability, OverlayCapability.POLICY_PUBLISH)
        with self.assertRaises(OverlayCapabilityError) as grants_error:
            await provider.publish_policy({"grants": []})
        self.assertEqual(grants_error.exception.capability, OverlayCapability.GRANTS_PUBLISH)
        with self.assertRaises(OverlayCapabilityError):
            await provider.validate_policy({"policies": []})
        self.assertEqual(calls, 1)

    async def test_setup_key_create_and_revoke_use_put_with_authoritative_readback(self) -> None:
        revoked = False
        requests: list[tuple[str, str, dict | None]] = []

        def key_payload(*, clear: bool = False) -> dict:
            return {
                "id": "setup-1",
                "key": "NB-SETUP-SECRET" if clear else "NB-SE***",
                "expires": "2026-07-20T10:00:00Z",
                "revoked": revoked,
                "auto_groups": ["group-vpsaggregation"],
            }

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal revoked
            body = json.loads(request.content) if request.content else None
            requests.append((request.method, request.url.path, body))
            if request.method == "POST":
                return httpx.Response(200, json=key_payload(clear=True))
            if request.method == "GET":
                return httpx.Response(200, json=key_payload())
            if request.method == "PUT":
                self.assertEqual(
                    body,
                    {"revoked": True, "auto_groups": ["group-vpsaggregation"]},
                )
                revoked = True
                return httpx.Response(200, json=key_payload())
            raise AssertionError("unexpected method")

        provider = NetBirdProvider(netbird_config(), transport=httpx.MockTransport(handler))
        enrollment = await provider.create_node_enrollment()
        self.assertEqual(enrollment.provider_key_id, "setup-1")
        self.assertEqual(
            requests[0][2],
            {
                "name": "vpsaggregation enrollment",
                "type": "one-off",
                "expires_in": 86400,
                "auto_groups": ["group-vpsaggregation"],
                "usage_limit": 1,
                "ephemeral": False,
            },
        )

        await provider.revoke_enrollment("setup-1")
        self.assertEqual([request[0] for request in requests[1:]], ["GET", "PUT", "GET"])
        self.assertTrue(revoked)
