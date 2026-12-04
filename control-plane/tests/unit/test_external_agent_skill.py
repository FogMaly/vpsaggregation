"""Forward-facing safety checks for the bundled external Agent client."""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch


SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "skills"
    / "vpsaggregation-ops"
    / "scripts"
    / "vpsagg_read.py"
)
SPEC = importlib.util.spec_from_file_location("vpsagg_skill_client", SCRIPT)
assert SPEC and SPEC.loader
client_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client_module)


class FakeResponse:
    def __init__(self, status: int, payload: bytes):
        self.status = status
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit: int):
        return self.payload[:limit]


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


class ExternalAgentSkillTests(unittest.TestCase):
    def client(self, key: str = "agent-secret"):
        return client_module.ScopedAgentClient(
            "https://control.example.test",
            timeout=2,
            api_version="v1",
            agent_api_key=key,
        )

    def v2_client(self, token: str = "workload-jwt-secret"):
        return client_module.ScopedAgentClient(
            "https://control.example.test",
            timeout=2,
            api_version="v2",
            workload_token=token,
            mtls_mode="service-mesh",
        )

    def test_non_loopback_http_and_redirects_are_refused(self) -> None:
        with self.assertRaises(client_module.ClientError) as raised:
            client_module.normalize_base_url(
                "http://control.example.test", allow_http=False
            )
        self.assertEqual(raised.exception.code, "unsafe_transport")
        handler = client_module.NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(None, None, 302, "redirect", {}, "https://other.test")
        )

    def test_reusable_client_enforces_url_and_http_mode_before_request(self) -> None:
        unsafe_clients = (
            {
                "base_url": "http://control.example.test",
                "api_version": "v1",
                "agent_api_key": "legacy-secret",
            },
            {
                "base_url": "http://control.example.test",
                "api_version": "v1",
                "agent_api_key": "legacy-secret",
                "allow_http": True,
            },
            {
                "base_url": "http://control.example.test",
                "api_version": "v2",
                "workload_token": "workload-secret",
                "mtls_mode": "service-mesh",
            },
            {
                "base_url": "https://user:password@control.example.test",
                "api_version": "v2",
                "workload_token": "workload-secret",
                "mtls_mode": "service-mesh",
            },
        )
        for values in unsafe_clients:
            with self.subTest(base_url=values["base_url"]):
                with patch.object(client_module, "build_opener") as build:
                    with self.assertRaises(client_module.ClientError):
                        client_module.ScopedAgentClient(timeout=2, **values)
                build.assert_not_called()

        opener = FakeOpener(response=FakeResponse(200, b'{"workload_id":"agent-a"}'))
        with patch.object(client_module, "build_opener", return_value=opener):
            client = client_module.ScopedAgentClient(
                "http://mesh.internal",
                timeout=2,
                allow_http=True,
                api_version="v2",
                workload_token="workload-secret",
                mtls_mode="service-mesh",
            )
            result = client.get("/api/agent/v2/identity")
        self.assertEqual(result["workload_id"], "agent-a")
        self.assertEqual(len(opener.requests), 1)

    def test_get_surface_is_path_allowlisted(self) -> None:
        with self.assertRaises(client_module.ClientError) as raised:
            self.client().get("/api/nodes")
        self.assertEqual(raised.exception.code, "client_error")
        with self.assertRaises(client_module.ClientError):
            self.client().get("/api/agent/v1/operations/op-1?next=/admin")

        opener = FakeOpener(response=FakeResponse(200, b"{}"))
        with patch.object(client_module, "build_opener", return_value=opener):
            self.client().get("/api/agent/v1/operations/op-1")
        self.assertEqual(opener.requests[0][0].full_url, "https://control.example.test/api/agent/v1/operations/op-1")

    def test_401_and_response_data_never_echo_agent_key(self) -> None:
        key = "agent-secret"
        error = HTTPError(
            "https://control.example.test/api/agent/v1/health",
            401,
            "Unauthorized",
            {},
            io.BytesIO(json.dumps({"detail": f"bad key {key}"}).encode()),
        )
        with patch.object(client_module, "build_opener", return_value=FakeOpener(error=error)):
            with self.assertRaises(client_module.ClientError) as raised:
                self.client(key).get("/api/agent/v1/health")
        self.assertNotIn(key, raised.exception.message)
        self.assertIn("[REDACTED]", raised.exception.message)

        response = FakeResponse(200, json.dumps({"name": f"host-{key}"}).encode())
        with patch.object(client_module, "build_opener", return_value=FakeOpener(response=response)):
            value = self.client(key).get("/api/agent/v1/nodes")
        self.assertNotIn(key, json.dumps(value))

    def test_snapshot_preserves_partial_results_on_503(self) -> None:
        class PartialClient:
            api_version = "v1"
            api_prefix = "/api/agent/v1"

            def get(self, path, **_kwargs):
                if "/overlay/" in path:
                    raise client_module.ClientError("service_unavailable", "disabled", 503)
                return {"path": path}

        result = client_module._snapshot(PartialClient())
        self.assertTrue(result["health"]["ok"])
        self.assertTrue(result["nodes"]["ok"])
        self.assertFalse(result["overlay"]["health"]["ok"])
        self.assertEqual(result["overlay"]["health"]["status"], 503)

    def test_targeted_network_commands_use_bounded_server_filters(self) -> None:
        parser = client_module.build_parser()
        cases = (
            (
                ["services", "--trust-domain", "corp-prod", "--limit", "37"],
                "/api/agent/v1/network/services",
                {"trust_domain": ["corp-prod"], "limit": ["37"]},
            ),
            (
                ["routes", "--state", "pending", "--limit", "41"],
                "/api/agent/v1/network/routes",
                {"state": ["pending"], "limit": ["41"]},
            ),
            (
                ["identities", "--node-id", "node-a", "--limit", "43"],
                "/api/agent/v1/network/identities",
                {"node_id": ["node-a"], "limit": ["43"]},
            ),
            (
                ["links", "--source-node-id", "node-a", "--limit", "47"],
                "/api/agent/v1/network/links",
                {"source_node_id": ["node-a"], "limit": ["47"]},
            ),
            (
                ["relays", "--limit", "53"],
                "/api/agent/v1/network/relays",
                {"limit": ["53"]},
            ),
            (
                ["policies", "--limit", "59"],
                "/api/agent/v1/network/policies",
                {"limit": ["59"]},
            ),
        )
        for arguments, expected_path, expected_query in cases:
            with self.subTest(command=arguments[0]):
                opener = FakeOpener(response=FakeResponse(200, b"[]"))
                with patch.object(client_module, "build_opener", return_value=opener):
                    result = client_module.run(parser.parse_args(arguments), self.client())
                self.assertEqual(result, [])
                request_url = urlsplit(opener.requests[0][0].full_url)
                self.assertEqual(request_url.path, expected_path)
                self.assertEqual(parse_qs(request_url.query), expected_query)

    def test_targeted_network_arguments_are_schema_bounded(self) -> None:
        parser = client_module.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["services", "--trust-domain", "x" * 65])
        with self.assertRaises(SystemExit):
            parser.parse_args(["routes", "--state", "enabled"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["routes", "--limit", "5001"])

        maximum_domain = ".".join(("a" * 31, "b" * 32))
        parsed = parser.parse_args(["services", "--trust-domain", maximum_domain])
        self.assertEqual(parsed.trust_domain, maximum_domain)
        long_domain = ".".join(("a" * 63, "b" * 63, "example", "internal"))
        with self.assertRaises(SystemExit):
            parser.parse_args(["services", "--trust-domain", long_domain])
        for arguments in (
            ["node", "n" * 65],
            ["node", "unsafe/node"],
            ["operation", "o" * 65],
            ["nodes", "--region", "r" * 65],
        ):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                parser.parse_args(arguments)
        self.assertFalse(
            client_module._is_allowlisted_get_path(
                "/api/agent/v2/nodes/%2Fadmin",
                "v2",
            )
        )

    def test_onboarding_is_a_bounded_node_identity_composite(self) -> None:
        parser = client_module.build_parser()
        args = parser.parse_args(["onboarding", "--node-id", "node-a", "--limit", "17"])
        responses = {
            "/api/agent/v2/nodes/node-a": b'{"node_id":"node-a","status":"healthy"}',
            "/api/agent/v2/network/identities": b'[{"node_id":"node-a","state":"active"}]',
        }

        class CompositeOpener(FakeOpener):
            def open(self, request, timeout):
                self.requests.append((request, timeout))
                path = urlsplit(request.full_url).path
                return FakeResponse(200, responses[path])

        opener = CompositeOpener()
        with patch.object(client_module, "build_opener", return_value=opener):
            result = client_module.run(args, self.v2_client())
        self.assertEqual(result["nodes"]["data"]["node_id"], "node-a")
        self.assertEqual(result["identities"]["data"][0]["node_id"], "node-a")
        self.assertFalse(result["enrollment_credentials"]["exposed"])
        self.assertEqual(len(opener.requests), 2)
        paths = {urlsplit(request.full_url).path for request, _ in opener.requests}
        self.assertEqual(
            paths,
            {"/api/agent/v2/nodes/node-a", "/api/agent/v2/network/identities"},
        )
        identity_request = next(
            request
            for request, _ in opener.requests
            if urlsplit(request.full_url).path.endswith("/network/identities")
        )
        self.assertEqual(parse_qs(urlsplit(identity_request.full_url).query), {"limit": ["17"], "node_id": ["node-a"]})

    def test_exact_route_read_is_v2_only_and_path_allowlisted(self) -> None:
        args = client_module.build_parser().parse_args(["route", "route-0042"])
        opener = FakeOpener(response=FakeResponse(200, b'{"route_id":"route-0042"}'))
        with patch.object(client_module, "build_opener", return_value=opener):
            result = client_module.run(args, self.v2_client())
        self.assertEqual(result["route_id"], "route-0042")
        self.assertEqual(
            opener.requests[0][0].full_url,
            "https://control.example.test/api/agent/v2/network/routes/route-0042",
        )

        legacy_opener = FakeOpener(response=FakeResponse(200, b"{}"))
        with patch.object(client_module, "build_opener", return_value=legacy_opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.run(args, self.client())
        self.assertEqual(raised.exception.code, "unsupported_in_v1")
        self.assertEqual(legacy_opener.requests, [])

    def test_forbidden_targeted_read_does_not_probe_adjacent_surfaces(self) -> None:
        error = HTTPError(
            "https://control.example.test/api/agent/v1/network/services",
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"detail":"Agent credential lacks network:read"}'),
        )
        opener = FakeOpener(error=error)
        args = client_module.build_parser().parse_args(
            ["services", "--trust-domain", "corp-prod", "--limit", "25"]
        )
        with patch.object(client_module, "build_opener", return_value=opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.run(args, self.client())
        self.assertEqual(raised.exception.code, "forbidden")
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(len(opener.requests), 1)
        requested = urlsplit(opener.requests[0][0].full_url)
        self.assertEqual(requested.path, "/api/agent/v1/network/services")
        self.assertEqual(
            parse_qs(requested.query),
            {"trust_domain": ["corp-prod"], "limit": ["25"]},
        )

    def test_invalid_json_is_a_bounded_error(self) -> None:
        response = FakeResponse(200, b"not-json")
        with patch.object(client_module, "build_opener", return_value=FakeOpener(response=response)):
            with self.assertRaises(client_module.ClientError) as raised:
                self.client().get("/api/agent/v1/health")
        self.assertEqual(raised.exception.code, "invalid_response")

    def test_intent_requires_confirmation_and_uses_only_allowlisted_post(self) -> None:
        parser = client_module.build_parser()
        args = parser.parse_args(
            [
                "propose-route",
                "route-1",
                "--state",
                "withdrawn",
                "--reason",
                "Withdraw a conflicting route",
                "--idempotency-key",
                "change-0001",
            ]
        )
        draft_opener = FakeOpener(response=FakeResponse(202, b'{}'))
        with patch.object(client_module, "build_opener", return_value=draft_opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.run(args, self.client())
        self.assertEqual(raised.exception.code, "confirmation_required")
        self.assertEqual(draft_opener.requests, [])

        args.confirm_submit = True
        opener = FakeOpener(response=FakeResponse(202, b'{"operation_id":"aop-1"}'))
        with patch.object(client_module, "build_opener", return_value=opener):
            result = client_module.run(args, self.client())
        self.assertEqual(result["operation_id"], "aop-1")
        request = opener.requests[0][0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.full_url, "https://control.example.test/api/agent/v1/intents")
        self.assertEqual(json.loads(request.data)["target_id"], "route-1")
        with self.assertRaises(client_module.ClientError):
            self.client().post_intent("/api/network/routes", {})

    def test_route_intent_requires_a_stable_route_id(self) -> None:
        parser = client_module.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(
                [
                    "propose-route",
                    "10.42.0.0/16",
                    "--state",
                    "approved",
                    "--reason",
                    "Enable the matching route",
                    "--idempotency-key",
                    "change-0042",
                ]
            )

    def test_policy_file_is_schema_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(
                json.dumps(
                    {
                        "name": "baseline",
                        "groups": {"group:ops": ["operator@example.com"]},
                        "tag_owners": {"tag:web": ["group:ops"]},
                        "rules": [
                            {
                                "subjects": ["group:ops"],
                                "destinations": ["tag:web"],
                                "ports": ["tcp:443"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            loaded = client_module._load_policy(str(path))
            self.assertEqual(loaded["name"], "baseline")
            self.assertEqual(loaded["groups"]["group:ops"], ["operator@example.com"])
            self.assertEqual(loaded["tag_owners"]["tag:web"], ["group:ops"])
            path.write_text(
                json.dumps(
                    {
                        "name": "undefined-tag",
                        "rules": [
                            {
                                "subjects": ["node:a"],
                                "destinations": ["tag:web"],
                                "ports": ["tcp:443"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(client_module.ClientError):
                client_module._load_policy(str(path))
            path.write_text('{"name":"bad","credential":"secret"}', encoding="utf-8")
            with self.assertRaises(client_module.ClientError):
                client_module._load_policy(str(path))

    def test_v2_is_default_and_never_sends_trusted_proxy_assertion(self) -> None:
        args = client_module.build_parser().parse_args(["nodes", "--limit", "7"])
        self.assertEqual(args.api_version, "v2")
        self.assertEqual(args.v2_mtls_mode, "cert-files")
        opener = FakeOpener(response=FakeResponse(200, b"[]"))
        with patch.object(client_module, "build_opener", return_value=opener):
            result = client_module.run(args, self.v2_client())
        self.assertEqual(result, [])
        request = opener.requests[0][0]
        self.assertEqual(
            request.full_url,
            "https://control.example.test/api/agent/v2/nodes?limit=7",
        )
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers["authorization"], "Bearer workload-jwt-secret")
        self.assertNotIn("x-client-cert-sha256", headers)
        self.assertNotIn("x-agent-api-key", headers)

    def test_cert_files_build_verified_context_and_keep_network_guards(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            certificate = Path(directory) / "client.pem"
            private_key = Path(directory) / "client.key"
            ca_bundle = Path(directory) / "ca.pem"
            certificate.write_text("test certificate", encoding="utf-8")
            private_key.write_text("test private key", encoding="utf-8")
            ca_bundle.write_text("test CA", encoding="utf-8")
            context = MagicMock()
            opener = FakeOpener(response=FakeResponse(200, b"[]"))
            with (
                patch.object(
                    client_module.ssl,
                    "create_default_context",
                    return_value=context,
                ) as create_context,
                patch.object(
                    client_module,
                    "build_opener",
                    return_value=opener,
                ) as build,
            ):
                client = client_module.ScopedAgentClient(
                    "https://control.example.test",
                    timeout=2,
                    api_version="v2",
                    workload_token="workload-jwt-secret",
                    certificate_file=str(certificate),
                    private_key_file=str(private_key),
                    ca_file=str(ca_bundle),
                )
                result = client.get("/api/agent/v2/nodes")

            self.assertEqual(result, [])
            create_context.assert_called_once_with(
                purpose=client_module.ssl.Purpose.SERVER_AUTH,
                cafile=str(ca_bundle),
            )
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, client_module.ssl.CERT_REQUIRED)
            context.load_cert_chain.assert_called_once()
            load_call = context.load_cert_chain.call_args.kwargs
            self.assertEqual(load_call["certfile"], str(certificate))
            self.assertEqual(load_call["keyfile"], str(private_key))

            handlers = build.call_args.args
            proxy_handlers = [
                handler
                for handler in handlers
                if isinstance(handler, client_module.ProxyHandler)
            ]
            self.assertEqual(len(proxy_handlers), 1)
            self.assertEqual(proxy_handlers[0].proxies, {})
            self.assertTrue(
                any(
                    isinstance(handler, client_module.NoRedirectHandler)
                    for handler in handlers
                )
            )
            https_handlers = [
                handler
                for handler in handlers
                if isinstance(handler, client_module.HTTPSHandler)
            ]
            self.assertEqual(len(https_handlers), 1)
            self.assertIs(https_handlers[0]._context, context)
            headers = {
                key.lower(): value
                for key, value in opener.requests[0][0].header_items()
            }
            self.assertNotIn("x-client-cert-sha256", headers)

    def test_default_cert_files_missing_certificate_fails_before_opener(self) -> None:
        with patch.object(client_module, "build_opener") as build:
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.ScopedAgentClient(
                    "https://control.example.test",
                    timeout=2,
                    workload_token="workload-jwt-secret",
                )
        self.assertEqual(raised.exception.code, "configuration_error")
        self.assertIn("client certificate", raised.exception.message)
        build.assert_not_called()

    def test_optional_certificate_fingerprint_is_checked_only_locally(self) -> None:
        leaf_der = b"deterministic-test-leaf-der"
        expected = client_module.hashlib.sha256(leaf_der).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            certificate = Path(directory) / "client.pem"
            private_key = Path(directory) / "client.key"
            certificate.write_text(
                "-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n",
                encoding="ascii",
            )
            private_key.write_text("test private key", encoding="utf-8")
            context = MagicMock()
            with (
                patch.object(
                    client_module.ssl,
                    "create_default_context",
                    return_value=context,
                ),
                patch.object(
                    client_module.ssl,
                    "PEM_cert_to_DER_cert",
                    return_value=leaf_der,
                ),
                patch.object(client_module, "build_opener") as build,
            ):
                client_module.ScopedAgentClient(
                    "https://control.example.test",
                    timeout=2,
                    workload_token="workload-jwt-secret",
                    certificate_file=str(certificate),
                    private_key_file=str(private_key),
                    expected_certificate_sha256=expected.upper(),
                )
                with self.assertRaises(client_module.ClientError) as raised:
                    client_module.ScopedAgentClient(
                        "https://control.example.test",
                        timeout=2,
                        workload_token="workload-jwt-secret",
                        certificate_file=str(certificate),
                        private_key_file=str(private_key),
                        expected_certificate_sha256="00" * 32,
                    )
            self.assertEqual(raised.exception.code, "configuration_error")
            context.load_cert_chain.assert_called_once()
            build.assert_not_called()

    def test_service_mesh_is_explicit_and_works_without_local_certificates(self) -> None:
        opener = FakeOpener(response=FakeResponse(200, b'{"workload_id":"agent-a"}'))
        args = client_module.build_parser().parse_args(
            ["--v2-mtls-mode", "service-mesh", "identity"]
        )
        with patch.object(client_module, "build_opener", return_value=opener):
            result = client_module.run(args, self.v2_client())
        self.assertEqual(result["workload_id"], "agent-a")
        self.assertEqual(
            opener.requests[0][0].full_url,
            "https://control.example.test/api/agent/v2/identity",
        )
        headers = {
            key.lower(): value
            for key, value in opener.requests[0][0].header_items()
        }
        self.assertEqual(headers["authorization"], "Bearer workload-jwt-secret")
        self.assertNotIn("x-client-cert-sha256", headers)

        with tempfile.NamedTemporaryFile() as certificate:
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.ScopedAgentClient(
                    "https://control.example.test",
                    timeout=2,
                    api_version="v2",
                    workload_token="workload-jwt-secret",
                    mtls_mode="service-mesh",
                    certificate_file=certificate.name,
                )
        self.assertEqual(raised.exception.code, "configuration_error")

    def test_v2_errors_never_echo_workload_or_private_key_secrets(self) -> None:
        token = "workload-jwt-secret"
        error = HTTPError(
            "https://control.example.test/api/agent/v2/identity",
            401,
            "Unauthorized",
            {},
            io.BytesIO(json.dumps({"detail": f"bad token {token}"}).encode()),
        )
        with patch.object(
            client_module,
            "build_opener",
            return_value=FakeOpener(error=error),
        ):
            with self.assertRaises(client_module.ClientError) as raised:
                self.v2_client(token).get("/api/agent/v2/identity")
        self.assertNotIn(token, raised.exception.message)
        self.assertIn("[REDACTED]", raised.exception.message)

        password = "private-key-password-secret"
        with tempfile.TemporaryDirectory() as directory:
            certificate = Path(directory) / "client.pem"
            private_key = Path(directory) / "client.key"
            certificate.write_text("test certificate", encoding="utf-8")
            private_key.write_text("test private key", encoding="utf-8")
            context = MagicMock()
            context.load_cert_chain.side_effect = client_module.ssl.SSLError(
                f"failed with {password}"
            )
            with patch.object(
                client_module.ssl,
                "create_default_context",
                return_value=context,
            ):
                with self.assertRaises(client_module.ClientError) as raised:
                    client_module.ScopedAgentClient(
                        "https://control.example.test",
                        timeout=2,
                        workload_token=token,
                        certificate_file=str(certificate),
                        private_key_file=str(private_key),
                        private_key_password=password,
                    )
        self.assertNotIn(password, raised.exception.message)

    def test_v2_never_falls_back_to_v1(self) -> None:
        error = HTTPError(
            "https://control.example.test/api/agent/v2/network/routes",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"detail":"invalid workload"}'),
        )
        opener = FakeOpener(error=error)
        args = client_module.build_parser().parse_args(["routes", "--limit", "9"])
        with patch.object(client_module, "build_opener", return_value=opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.run(args, self.v2_client())
        self.assertEqual(raised.exception.status, 401)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(
            urlsplit(opener.requests[0][0].full_url).path,
            "/api/agent/v2/network/routes",
        )

    def test_versions_reject_each_others_paths_and_credentials(self) -> None:
        with self.assertRaises(client_module.ClientError):
            self.v2_client().get("/api/agent/v1/nodes")
        with self.assertRaises(client_module.ClientError):
            self.client().get("/api/agent/v2/nodes")
        with self.assertRaises(client_module.ClientError) as missing_v2:
            client_module.ScopedAgentClient(
                "https://control.example.test",
                timeout=2,
                api_version="v2",
                agent_api_key="legacy-only",
                mtls_mode="service-mesh",
            ).get("/api/agent/v2/nodes")
        self.assertEqual(missing_v2.exception.code, "configuration_error")

        with self.assertRaises(client_module.ClientError) as mixed_v1:
            client_module.ScopedAgentClient(
                "https://control.example.test",
                timeout=2,
                api_version="v1",
                agent_api_key="legacy-key",
                workload_token="must-not-be-configured",
            )
        self.assertEqual(mixed_v1.exception.code, "configuration_error")

    def test_v2_unsupported_surface_fails_locally_without_probe(self) -> None:
        opener = FakeOpener(response=FakeResponse(200, b"{}"))
        args = client_module.build_parser().parse_args(["transfers"])
        with patch.object(client_module, "build_opener", return_value=opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.run(args, self.v2_client())
        self.assertEqual(raised.exception.code, "unsupported_in_v2")
        self.assertEqual(opener.requests, [])

    def test_default_v2_missing_credentials_never_uses_legacy_key(self) -> None:
        opener = FakeOpener(response=FakeResponse(200, b"[]"))
        args = client_module.build_parser().parse_args(["nodes"])
        with patch.object(client_module, "build_opener", return_value=opener):
            with self.assertRaises(client_module.ClientError) as raised:
                client_module.ScopedAgentClient(
                    "https://control.example.test",
                    timeout=2,
                    api_version=args.api_version,
                    agent_api_key="legacy-must-not-be-used",
                    mtls_mode="service-mesh",
                )
        self.assertEqual(raised.exception.code, "configuration_error")
        self.assertEqual(opener.requests, [])

    def test_invalid_timeout_environment_returns_bounded_json(self) -> None:
        for value in ("not-a-number", "nan", "inf"):
            with self.subTest(value=value):
                output = io.StringIO()
                with (
                    patch.dict(
                        client_module.os.environ,
                        {
                            "VPSAGG_CONTROL_URL": "https://control.example.test",
                            "VPSAGG_TIMEOUT_SECONDS": value,
                        },
                        clear=True,
                    ),
                    patch.object(client_module.sys, "argv", [str(SCRIPT), "nodes"]),
                    redirect_stdout(output),
                ):
                    exit_code = client_module.main()
                self.assertEqual(exit_code, 2)
                payload = json.loads(output.getvalue())
                self.assertEqual(payload["error"], "configuration_error")

    def test_all_v2_only_unsupported_commands_make_zero_requests(self) -> None:
        for command in (
            "health",
            "overlay",
            "pools",
            "transfers",
            "ingress",
            "decisions",
            "snapshot",
        ):
            with self.subTest(command=command):
                opener = FakeOpener(response=FakeResponse(200, b"{}"))
                args = client_module.build_parser().parse_args([command])
                with patch.object(client_module, "build_opener", return_value=opener):
                    with self.assertRaises(client_module.ClientError) as raised:
                        client_module.run(args, self.v2_client())
                self.assertEqual(raised.exception.code, "unsupported_in_v2")
                self.assertEqual(opener.requests, [])

    def test_main_preflight_rejects_v2_only_gaps_before_tls_or_cert_read(self) -> None:
        for command in (
            "health",
            "overlay",
            "pools",
            "transfers",
            "ingress",
            "decisions",
            "snapshot",
        ):
            with self.subTest(command=command):
                output = io.StringIO()
                with (
                    patch.dict(
                        client_module.os.environ,
                        {
                            "VPSAGG_CONTROL_URL": "https://control.example.test",
                            "VPSAGG_AGENT_V2_TOKEN": "workload-jwt-secret",
                        },
                        clear=True,
                    ),
                    patch.object(client_module.sys, "argv", [str(SCRIPT), command]),
                    patch.object(client_module, "_build_v2_ssl_context") as tls,
                    patch.object(client_module, "build_opener") as build,
                    patch.object(client_module.socket, "create_connection") as connect,
                    redirect_stdout(output),
                ):
                    exit_code = client_module.main()
                self.assertEqual(exit_code, 2)
                self.assertEqual(
                    json.loads(output.getvalue())["error"], "unsupported_in_v2"
                )
                self.assertNotIn("certificate", output.getvalue().lower())
                tls.assert_not_called()
                build.assert_not_called()
                connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
