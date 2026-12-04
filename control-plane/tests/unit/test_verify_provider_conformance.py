from __future__ import annotations

import json
import unittest

import httpx

from app.core.enterprise_overlay_config import (
    NetBirdSettings,
    TailscaleEnterpriseSettings,
)
from app.services.enterprise_overlay_provider import (
    NetBirdProvider,
    TailscaleEnterpriseProvider,
)
from scripts.verify_provider_conformance import (
    ConformanceOptions,
    ProviderConformanceRunner,
    enrollment_confirmation,
    node_expiry_confirmation,
    render_report,
    route_confirmation,
)


TAILSCALE_TOKEN = "tskey-api-real-runner-must-not-escape"
NETBIRD_TOKEN = "nbp_real_runner_must_not_escape"
ENROLLMENT_SECRET = "tskey-auth-created-must-not-escape"


def tailscale_provider(handler) -> TailscaleEnterpriseProvider:
    return TailscaleEnterpriseProvider(
        TailscaleEnterpriseSettings(
            tailnet="example.com",
            access_token=TAILSCALE_TOKEN,
            enrollment_tags=("tag:vpsaggregation",),
        ),
        transport=httpx.MockTransport(handler),
    )


def tailscale_device() -> dict:
    return {
        "nodeId": "node-1",
        "id": "legacy-1",
        "hostname": "secret-hostname",
        "name": "secret-hostname.example.ts.net",
        "user": "private-user@example.com",
        "addresses": ["100.64.0.10"],
        "connectedToControl": True,
        "lastSeen": "2026-07-19T09:00:00Z",
        "created": "2026-07-01T00:00:00Z",
        "expires": None,
        "tags": ["tag:vpsaggregation"],
        "advertisedRoutes": ["10.20.0.0/24"],
        "enabledRoutes": [],
    }


class ReadOnlyRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_run_uses_only_read_only_adapter_operations(self) -> None:
        requests: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append((request.method, request.url.path))
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": [tailscale_device()]})
            if request.url.path.endswith("/device/node-1/routes"):
                return httpx.Response(
                    200,
                    json={
                        "advertisedRoutes": ["10.20.0.0/24"],
                        "enabledRoutes": [],
                    },
                )
            if request.url.path.endswith("/tailnet/example.com/acl"):
                return httpx.Response(200, json={"acls": []})
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        report = await ProviderConformanceRunner(
            tailscale_provider(handler), disposable_staging=False
        ).run(ConformanceOptions(provider="tailscale_enterprise"))

        self.assertEqual(report["result"], "passed")
        self.assertEqual(report["mode"], "read_only")
        self.assertTrue(requests)
        self.assertEqual({method for method, _path in requests}, {"GET"})
        encoded = render_report(report, (TAILSCALE_TOKEN,))
        for private_value in (
            TAILSCALE_TOKEN,
            "secret-hostname",
            "private-user@example.com",
            "100.64.0.10",
            "10.20.0.0/24",
            "node-1",
        ):
            self.assertNotIn(private_value, encoded)

    async def test_every_mutation_requires_staging_and_its_exact_confirmation(self) -> None:
        scenarios = (
            ConformanceOptions(
                provider="tailscale_enterprise",
                route_node_id="node-1",
                route_prefix="10.20.0.0/24",
            ),
            ConformanceOptions(
                provider="tailscale_enterprise",
                exercise_enrollment=True,
                confirm_enrollment="wrong",
            ),
            ConformanceOptions(
                provider="tailscale_enterprise",
                expire_node_id="node-1",
                confirm_node_expiry="wrong",
            ),
        )
        for options in scenarios:
            requests = 0

            def handler(_request: httpx.Request) -> httpx.Response:
                nonlocal requests
                requests += 1
                raise AssertionError("safety gate must reject before provider I/O")

            with self.subTest(options=options):
                report = await ProviderConformanceRunner(
                    tailscale_provider(handler), disposable_staging=True
                ).run(options)
                self.assertEqual(report["result"], "failed")
                self.assertEqual(requests, 0)

        requests = 0

        def no_staging_handler(_request: httpx.Request) -> httpx.Response:
            nonlocal requests
            requests += 1
            raise AssertionError("staging gate must reject before provider I/O")

        options = ConformanceOptions(
            provider="tailscale_enterprise",
            route_node_id="node-1",
            route_prefix="10.20.0.0/24",
            confirm_route=route_confirmation(
                "tailscale_enterprise", "node-1", "10.20.0.0/24"
            ),
        )
        report = await ProviderConformanceRunner(
            tailscale_provider(no_staging_handler), disposable_staging=False
        ).run(options)
        self.assertEqual(report["result"], "failed")
        self.assertEqual(requests, 0)

    async def test_unsupported_node_expiry_fails_closed_before_netbird_io(self) -> None:
        requests = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal requests
            requests += 1
            raise AssertionError("unsupported operation must not reach provider I/O")

        provider = NetBirdProvider(
            NetBirdSettings(access_token=NETBIRD_TOKEN),
            transport=httpx.MockTransport(handler),
        )
        options = ConformanceOptions(
            provider="netbird",
            expire_node_id="peer-1",
            confirm_node_expiry=node_expiry_confirmation("netbird", "peer-1"),
        )
        report = await ProviderConformanceRunner(
            provider, disposable_staging=True
        ).run(options)

        self.assertEqual(report["result"], "failed")
        self.assertEqual(report["checks"][0]["error_code"], "unsupported_capability")
        self.assertEqual(requests, 0)


class MutationRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_exercise_allows_denies_and_restores_original_state(self) -> None:
        enabled_routes: list[str] = []
        posted: list[list[str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": [tailscale_device()]})
            if request.url.path.endswith("/tailnet/example.com/acl"):
                return httpx.Response(200, json={"acls": []})
            if request.url.path.endswith("/device/node-1/routes"):
                payload = {
                    "advertisedRoutes": ["10.20.0.0/24"],
                    "enabledRoutes": list(enabled_routes),
                }
                if request.method == "POST":
                    enabled_routes[:] = json.loads(request.content)["routes"]
                    posted.append(list(enabled_routes))
                    payload["enabledRoutes"] = list(enabled_routes)
                return httpx.Response(200, json=payload)
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        options = ConformanceOptions(
            provider="tailscale_enterprise",
            route_sample_limit=0,
            route_node_id="node-1",
            route_prefix="10.20.0.0/24",
            confirm_route=route_confirmation(
                "tailscale_enterprise", "node-1", "10.20.0.0/24"
            ),
        )
        report = await ProviderConformanceRunner(
            tailscale_provider(handler), disposable_staging=True
        ).run(options)

        self.assertEqual(report["result"], "passed")
        self.assertEqual(posted, [["10.20.0.0/24"], []])
        self.assertEqual(enabled_routes, [])
        route_check = next(
            check for check in report["checks"] if check["name"] == "route_allow_deny_restore"
        )
        self.assertTrue(route_check["details"]["restore_verified"])

    async def test_failed_route_restore_requires_reconciliation(self) -> None:
        enabled_routes: list[str] = []
        post_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal post_count
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": [tailscale_device()]})
            if request.url.path.endswith("/tailnet/example.com/acl"):
                return httpx.Response(200, json={"acls": []})
            if request.url.path.endswith("/device/node-1/routes"):
                payload = {
                    "advertisedRoutes": ["10.20.0.0/24"],
                    "enabledRoutes": list(enabled_routes),
                }
                if request.method == "POST":
                    post_count += 1
                    if post_count == 2:
                        return httpx.Response(503, json={"error": TAILSCALE_TOKEN})
                    enabled_routes[:] = json.loads(request.content)["routes"]
                    payload["enabledRoutes"] = list(enabled_routes)
                return httpx.Response(200, json=payload)
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        options = ConformanceOptions(
            provider="tailscale_enterprise",
            route_sample_limit=0,
            route_node_id="node-1",
            route_prefix="10.20.0.0/24",
            confirm_route=route_confirmation(
                "tailscale_enterprise", "node-1", "10.20.0.0/24"
            ),
        )
        report = await ProviderConformanceRunner(
            tailscale_provider(handler), disposable_staging=True
        ).run(options)

        self.assertEqual(report["result"], "reconciliation_required")
        self.assertTrue(report["reconciliation_required"])
        self.assertEqual(enabled_routes, ["10.20.0.0/24"])
        self.assertNotIn(TAILSCALE_TOKEN, render_report(report, (TAILSCALE_TOKEN,)))

    async def test_enrollment_create_revoke_report_never_contains_secrets(self) -> None:
        revoked = False
        methods: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal revoked
            methods.append(request.method)
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": []})
            if request.url.path.endswith("/tailnet/example.com/acl"):
                return httpx.Response(200, json={"acls": []})
            if request.url.path.endswith("/tailnet/example.com/keys"):
                return httpx.Response(
                    200,
                    json={
                        "id": "key-private-1",
                        "key": ENROLLMENT_SECRET,
                        "expires": "2026-07-19T10:15:00Z",
                    },
                )
            if request.url.path.endswith("/keys/key-private-1"):
                if request.method == "DELETE":
                    revoked = True
                    return httpx.Response(200)
                return httpx.Response(
                    200, json={"id": "key-private-1", "invalid": revoked}
                )
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        options = ConformanceOptions(
            provider="tailscale_enterprise",
            route_sample_limit=0,
            exercise_enrollment=True,
            confirm_enrollment=enrollment_confirmation("tailscale_enterprise"),
        )
        report = await ProviderConformanceRunner(
            tailscale_provider(handler), disposable_staging=True
        ).run(options)
        encoded = render_report(report, (TAILSCALE_TOKEN, ENROLLMENT_SECRET))

        self.assertEqual(report["result"], "passed")
        self.assertTrue(revoked)
        self.assertIn("POST", methods)
        self.assertIn("DELETE", methods)
        for private_value in (
            TAILSCALE_TOKEN,
            ENROLLMENT_SECRET,
            "key-private-1",
        ):
            self.assertNotIn(private_value, encoded)

    async def test_irreversible_node_expiry_requires_precheck_and_readback(self) -> None:
        expired = False
        expiry_posts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal expired, expiry_posts
            if request.url.path.endswith("/tailnet/example.com/devices"):
                return httpx.Response(200, json={"devices": [tailscale_device()]})
            if request.url.path.endswith("/tailnet/example.com/acl"):
                return httpx.Response(200, json={"acls": []})
            if request.url.path.endswith("/device/node-1/expire"):
                expiry_posts += 1
                expired = True
                return httpx.Response(200)
            if request.url.path.endswith("/device/node-1"):
                payload = tailscale_device()
                payload["expires"] = "2020-01-01T00:00:00Z" if expired else None
                return httpx.Response(200, json=payload)
            raise AssertionError(f"unexpected request {request.method} {request.url}")

        options = ConformanceOptions(
            provider="tailscale_enterprise",
            route_sample_limit=0,
            expire_node_id="node-1",
            confirm_node_expiry=node_expiry_confirmation(
                "tailscale_enterprise", "node-1"
            ),
        )
        report = await ProviderConformanceRunner(
            tailscale_provider(handler), disposable_staging=True
        ).run(options)

        self.assertEqual(report["result"], "passed")
        self.assertTrue(expired)
        self.assertEqual(expiry_posts, 1)


if __name__ == "__main__":
    unittest.main()
