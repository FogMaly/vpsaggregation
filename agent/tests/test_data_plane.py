from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROL_ROOT = REPO_ROOT / "control-plane"
sys.path.insert(0, str(CONTROL_ROOT))
sys.path.insert(0, str(REPO_ROOT / "agent"))
MODULE_PATH = REPO_ROOT / "agent" / "vpsagg_data_plane.py"
SPEC = importlib.util.spec_from_file_location("vpsagg_data_plane", MODULE_PATH)
data_plane = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = data_plane
SPEC.loader.exec_module(data_plane)


class DataPlaneRuntimeTests(unittest.TestCase):
    def test_publication_status_declares_required_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = replace(self.config(Path(temporary)), modes=frozenset({'provider', 'consumer'}))
            runtime = data_plane.DataPlaneRuntime(config)
            runtime._set_component_status('promotion', 'healthy')
            payload = runtime._next_status_payload()
            self.assertIn('promotion', payload['modes'])
            self.assertEqual(payload['promotion_status'], 'healthy')

    def config(self, root: Path) -> data_plane.DataPlaneConfig:
        return data_plane.DataPlaneConfig(
            control_url="https://control.example/api",
            node_id="node-a",
            node_token="node-secret-value",
            modes=frozenset({"consumer"}),
            overlay_host="",
            provider_port=18080,
            provider_root=root / "shared",
            download_root=root / "downloads",
            state_root=root / "state",
            inventory_interval=60,
            consumer_interval=5,
            provider_timeout=60,
            release_digest="a" * 64,
        )

    def test_consumer_control_success_is_written_without_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))

            def successful_cycle(*_args, **_kwargs):
                runtime.stop_event.set()
                return []

            runtime.status_ack_event.set()
            with patch.object(data_plane, "run_consumer_once", side_effect=successful_cycle):
                runtime._consumer_loop()

            status_path = root / "state" / "consumer-control-status.json"
            payload = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertTrue(payload["success"])
            self.assertEqual(payload["plan_count"], 0)
            self.assertEqual(payload["release_sha256"], "a" * 64)
            self.assertEqual(payload["process_id"], runtime.process_id)
            self.assertEqual(
                payload["process_started_at_unix"],
                runtime.process_started_at_unix,
            )
            self.assertNotIn("node-secret-value", status_path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(status_path.stat().st_mode), 0o600)

    def test_consumer_control_failure_records_only_error_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))
            runtime._set_component_status("consumer", "healthy")

            def failed_cycle(*_args, **_kwargs):
                runtime.stop_event.set()
                raise RuntimeError("response contained node-secret-value")

            runtime.status_ack_event.set()
            with patch.object(data_plane, "run_consumer_once", side_effect=failed_cycle):
                runtime._consumer_loop()

            status_path = root / "state" / "consumer-control-status.json"
            payload = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertFalse(payload["success"])
            self.assertEqual(payload["error_code"], "RuntimeError")
            self.assertEqual(payload["release_sha256"], "a" * 64)
            self.assertEqual(payload["process_id"], runtime.process_id)
            self.assertNotIn("node-secret-value", status_path.read_text(encoding="utf-8"))
            self.assertEqual(runtime.component_status["consumer"], "healthy")

    def test_start_marks_consumer_ready_before_status_and_poll_workers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))

            with patch.object(runtime, "_thread") as start_thread:
                runtime.start()

            self.assertEqual(runtime.component_status["consumer"], "healthy")
            self.assertEqual(
                [item.args[0] for item in start_thread.call_args_list],
                ["data-plane-status", "consumer-worker"],
            )

    def test_consumer_waits_for_current_process_status_ack(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))
            claimed = threading.Event()

            def stop_after_claim(*_args, **_kwargs):
                claimed.set()
                runtime.stop_event.set()
                return []

            with patch.object(
                data_plane,
                "run_consumer_once",
                side_effect=stop_after_claim,
            ) as run_once:
                worker = threading.Thread(target=runtime._consumer_loop)
                worker.start()
                self.assertFalse(claimed.wait(0.1))
                runtime.status_ack_event.set()
                self.assertTrue(claimed.wait(1))
                worker.join(timeout=1)

            self.assertFalse(worker.is_alive())
            run_once.assert_called_once()

    def test_managed_data_plane_claims_and_submits_structured_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = replace(
                self.config(root),
                expected_self_peer_id="4",
                tailscale_socket="/run/vpsagg/tailscaled.sock",
                tailscale_command="/usr/local/bin/tailscale",
            )
            runtime = data_plane.DataPlaneRuntime(config)
            task = {
                "task_id": "probe_0123456789abcdef0123456789abcdef",
                "claim_token": "probe-claim-secret-must-not-be-persisted",
            }
            result = {
                "claim_token": task["claim_token"],
                "path_type": "direct",
                "successful": True,
            }
            with (
                patch.object(
                    data_plane,
                    "request_json",
                    side_effect=[task, {"sample_id": "sample-safe"}],
                ) as request,
                patch.object(
                    data_plane,
                    "execute_network_probe",
                    return_value=result,
                ) as execute,
            ):
                self.assertTrue(runtime._network_probe_once())

            execute.assert_called_once_with(
                task,
                [
                    "/usr/local/bin/tailscale",
                    "--socket=/run/vpsagg/tailscaled.sock",
                ],
            )
            self.assertEqual(request.call_count, 2)
            self.assertEqual(
                request.call_args_list[0].args[:2],
                (
                    "POST",
                    "https://control.example/api/network/probes/tasks/claim",
                ),
            )
            self.assertEqual(
                request.call_args_list[1].args[:3],
                (
                    "POST",
                    (
                        "https://control.example/api/network/probes/tasks/"
                        "probe_0123456789abcdef0123456789abcdef/result"
                    ),
                    result,
                ),
            )
            status_text = runtime.network_probe_status.read_text(encoding="utf-8")
            status = json.loads(status_text)
            self.assertTrue(status["success"])
            self.assertEqual(status["path_type"], "direct")
            self.assertNotIn(config.node_token, status_text)
            self.assertNotIn(task["claim_token"], status_text)
            self.assertEqual(stat.S_IMODE(runtime.network_probe_status.stat().st_mode), 0o600)

    def test_empty_structured_probe_queue_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))
            with (
                patch.object(data_plane, "request_json", return_value=None) as request,
                patch.object(data_plane, "execute_network_probe") as execute,
            ):
                self.assertFalse(runtime._network_probe_once())

            request.assert_called_once()
            execute.assert_not_called()
            self.assertFalse(runtime.network_probe_status.exists())

    def test_configuration_rejects_cleartext_remote_control(self):
        environment = {
            "VPSAGG_CONTROL_URL": "http://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "consumer",
            "VPSAGG_RELEASE_SHA256": "a" * 64,
        }
        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(
                data_plane.DataPlaneConfigurationError,
                "must use HTTPS",
            ):
                data_plane.DataPlaneConfig.load()

    def test_consumer_only_configuration_allows_no_expected_self_peer(self):
        environment = {
            "VPSAGG_CONTROL_URL": "https://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "consumer",
            "VPSAGG_RELEASE_SHA256": "a" * 64,
        }
        with patch.dict(os.environ, environment, clear=True):
            config = data_plane.DataPlaneConfig.load()
        self.assertIsNone(config.expected_self_peer_id)
        self.assertEqual(config.release_digest, "a" * 64)

    def test_managed_consumer_requires_explicit_canonical_localapi_identity(self):
        base = {
            "VPSAGG_CONTROL_URL": "https://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "consumer",
            "VPSAGG_RELEASE_SHA256": "a" * 64,
            "VPSAGG_REQUIRE_LOCALAPI_IDENTITY": "true",
        }
        for overrides in (
            {},
            {"VPSAGG_EXPECTED_SELF_PEER_ID": "4"},
            {
                "VPSAGG_EXPECTED_SELF_PEER_ID": "4",
                "VPSAGG_TAILSCALE_SOCKET": "relative.sock",
            },
            {
                "VPSAGG_EXPECTED_SELF_PEER_ID": "personal-tailnet",
                "VPSAGG_TAILSCALE_SOCKET": "/run/vpsagg/tailscaled.sock",
            },
        ):
            with self.subTest(overrides=overrides):
                with patch.dict(os.environ, {**base, **overrides}, clear=True):
                    with self.assertRaises(data_plane.DataPlaneConfigurationError):
                        data_plane.DataPlaneConfig.load()

        environment = {
            **base,
            "VPSAGG_EXPECTED_SELF_PEER_ID": "4",
            "VPSAGG_TAILSCALE_SOCKET": "/run/vpsagg/tailscaled.sock",
        }
        with patch.dict(os.environ, environment, clear=True):
            config = data_plane.DataPlaneConfig.load()
        self.assertTrue(config.require_localapi_identity)
        self.assertEqual(config.expected_self_peer_id, "4")
        self.assertEqual(config.tailscale_socket, "/run/vpsagg/tailscaled.sock")

    def test_managed_consumer_verifies_exact_localapi_before_workers_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = replace(
                self.config(root),
                overlay_host="100.96.0.4",
                expected_self_peer_id="4",
                tailscale_socket="/run/vpsagg/tailscaled.sock",
                require_localapi_identity=True,
            )
            runtime = data_plane.DataPlaneRuntime(config)
            client = SimpleNamespace(
                status=Mock(
                    return_value=SimpleNamespace(addresses=("100.96.0.4",))
                )
            )
            with (
                patch.object(data_plane, "TailscaleLocalAPI", return_value=client) as localapi,
                patch.object(runtime, "_thread") as start_thread,
            ):
                runtime.start()
            localapi.assert_called_once_with("/run/vpsagg/tailscaled.sock", timeout=3)
            client.status.assert_called_once_with(expected_self_peer_id="4")
            self.assertEqual(
                start_thread.call_count,
                3,
            )
            self.assertEqual(
                [item.args[0] for item in start_thread.call_args_list],
                ["data-plane-status", "network-probe", "consumer-worker"],
            )

    def test_managed_consumer_fails_closed_on_personal_tailnet_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = replace(
                self.config(root),
                expected_self_peer_id="4",
                tailscale_socket="/run/vpsagg/tailscaled.sock",
                require_localapi_identity=True,
            )
            runtime = data_plane.DataPlaneRuntime(config)
            mismatch = data_plane.TailscaleLocalAPIError(
                "self_identity_mismatch",
                "simulated personal Tailnet identity",
            )
            with (
                patch.object(data_plane, "TailscaleLocalAPI") as localapi,
                patch.object(runtime, "_thread") as start_thread,
            ):
                localapi.return_value.status.side_effect = mismatch
                with self.assertRaisesRegex(
                    data_plane.DataPlaneConfigurationError,
                    "self_identity_mismatch",
                ):
                    runtime.start()
            start_thread.assert_not_called()

    def test_configuration_requires_canonical_release_digest(self):
        environment = {
            "VPSAGG_CONTROL_URL": "https://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "consumer",
        }
        for value in ("", "A" * 64, "a" * 63, "sha256:" + "a" * 64):
            with self.subTest(value=value):
                current = dict(environment)
                current["VPSAGG_RELEASE_SHA256"] = value
                with patch.dict(os.environ, current, clear=True):
                    with self.assertRaisesRegex(
                        data_plane.DataPlaneConfigurationError,
                        "VPSAGG_RELEASE_SHA256",
                    ):
                        data_plane.DataPlaneConfig.load()

    def test_provider_configuration_requires_canonical_expected_self_peer(self):
        environment = {
            "VPSAGG_CONTROL_URL": "https://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "provider,consumer",
            "VPSAGG_OVERLAY_HOST": "100.96.0.4",
            "VPSAGG_RELEASE_SHA256": "a" * 64,
        }
        for value in ("", "0", "01", "nodekey:secret", str(1 << 63)):
            with self.subTest(value=value):
                current = dict(environment)
                current["VPSAGG_EXPECTED_SELF_PEER_ID"] = value
                with patch.dict(os.environ, current, clear=True):
                    with self.assertRaises(data_plane.DataPlaneConfigurationError):
                        data_plane.DataPlaneConfig.load()

        environment["VPSAGG_EXPECTED_SELF_PEER_ID"] = "101"
        with patch.dict(os.environ, environment, clear=True):
            config = data_plane.DataPlaneConfig.load()
        self.assertEqual(config.expected_self_peer_id, "101")

    def test_token_tls_gateway_configuration_is_explicit_and_fail_closed(self):
        base = {
            "VPSAGG_CONTROL_URL": "https://control.example/api",
            "VPSAGG_NODE_ID": "node-a",
            "VPSAGG_NODE_TOKEN": "node-secret-value",
            "VPSAGG_DATA_PLANE_MODES": "provider",
            "VPSAGG_OVERLAY_HOST": "127.0.0.1",
            "VPSAGG_EXPECTED_SELF_PEER_ID": "101",
            "VPSAGG_RELEASE_SHA256": "a" * 64,
            "VPSAGG_PROVIDER_TRANSPORT_MODE": "token_tls_gateway",
            "VPSAGG_PROVIDER_ENDPOINT": "https://data-a.example.net",
            "VPSAGG_REQUIRE_LOCALAPI_IDENTITY": "true",
            "VPSAGG_TAILSCALE_SOCKET": "/run/vpsagg/tailscaled.sock",
        }
        with patch.dict(os.environ, base, clear=True):
            config = data_plane.DataPlaneConfig.load()
        self.assertEqual(config.provider_transport_mode, "token_tls_gateway")
        self.assertEqual(
            config.provider_endpoint_base,
            "https://data-a.example.net",
        )

        invalid = (
            {"VPSAGG_OVERLAY_HOST": "100.96.0.6"},
            {"VPSAGG_REQUIRE_LOCALAPI_IDENTITY": "false"},
            {"VPSAGG_TAILSCALE_SOCKET": ""},
            {"VPSAGG_PROVIDER_ENDPOINT": ""},
            {"VPSAGG_PROVIDER_ENDPOINT": "http://data-a.example.net"},
            {"VPSAGG_PROVIDER_ENDPOINT": "https://127.0.0.1"},
            {"VPSAGG_PROVIDER_TRANSPORT_MODE": "untrusted_proxy"},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                with patch.dict(os.environ, {**base, **overrides}, clear=True):
                    with self.assertRaises(data_plane.DataPlaneConfigurationError):
                        data_plane.DataPlaneConfig.load()

    def test_provider_runtime_passes_expected_self_peer_to_serve(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = replace(
                self.config(root),
                modes=frozenset({"provider"}),
                overlay_host="100.96.0.4",
                expected_self_peer_id="101",
            )
            runtime = data_plane.DataPlaneRuntime(config)
            server = SimpleNamespace(serve_forever=lambda: None)
            with (
                patch.object(data_plane, "serve", return_value=server) as serve,
                patch.object(runtime, "_thread") as start_thread,
            ):
                runtime.start()

            serve.assert_called_once_with(
                config.provider_root,
                host="100.96.0.4",
                port=18080,
                node_id="node-a",
                node_token="node-secret-value",
                expected_self_peer_id="101",
            )
            self.assertEqual(start_thread.call_count, 4)
            self.assertEqual(
                [item.args[0] for item in start_thread.call_args_list],
                [
                    "provider-http",
                    "data-plane-status",
                    "network-probe",
                    "provider-inventory",
                ],
            )

    def test_token_tls_gateway_runtime_uses_managed_identity_and_tls_inventory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = replace(
                self.config(root),
                modes=frozenset({"provider"}),
                overlay_host="127.0.0.1",
                expected_self_peer_id="101",
                tailscale_socket="/run/vpsagg/tailscaled.sock",
                require_localapi_identity=True,
                provider_transport_mode="token_tls_gateway",
                provider_endpoint_base="https://data-a.example.net",
            )
            runtime = data_plane.DataPlaneRuntime(config)
            server = SimpleNamespace(serve_forever=lambda: None)
            localapi_client = SimpleNamespace(
                status=Mock(
                    return_value=SimpleNamespace(addresses=("100.96.0.6",))
                )
            )
            with (
                patch.object(
                    data_plane,
                    "TailscaleLocalAPI",
                    return_value=localapi_client,
                ) as localapi,
                patch.object(data_plane, "serve", return_value=server) as serve,
                patch.object(runtime, "_thread"),
            ):
                runtime.start()

            localapi.assert_called_once_with(
                "/run/vpsagg/tailscaled.sock", timeout=3
            )
            localapi_client.status.assert_called_once_with(
                expected_self_peer_id="101"
            )
            serve.assert_called_once_with(
                config.provider_root,
                host="127.0.0.1",
                port=18080,
                node_id="node-a",
                node_token="node-secret-value",
                expected_self_peer_id="101",
                transport_mode="token_tls_gateway",
                localapi_client=localapi_client,
            )

            catalog = SimpleNamespace(
                refresh=Mock(),
                manifests=Mock(
                    return_value=[{"content_hash": "sha256:" + "b" * 64}]
                ),
            )
            runtime.server = SimpleNamespace(vpsagg_catalog=catalog)
            runtime.last_acknowledged_sequence = 1
            with patch.object(data_plane, "sync_manifests") as sync:
                self.assertEqual(runtime._sync_inventory(), 1)
            self.assertEqual(
                sync.call_args.kwargs["endpoint_base"],
                "https://data-a.example.net",
            )

    def test_status_report_is_direct_strict_and_contains_no_secret(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))

            def acknowledge(_method, _url, payload, **_kwargs):
                return {
                    "node_id": "node-a",
                    "sequence": payload["sequence"],
                    "release_sha256": payload["release_sha256"],
                    "process_id": payload["process_id"],
                    "process_started_at_unix": payload[
                        "process_started_at_unix"
                    ],
                }

            with patch.object(
                data_plane,
                "request_json",
                side_effect=acknowledge,
            ) as request:
                self.assertTrue(runtime._report_status_once())

            method, url, payload = request.call_args.args[:3]
            self.assertEqual(method, "PUT")
            self.assertEqual(
                url,
                "https://control.example/api/nodes/self/data-plane-status",
            )
            self.assertEqual(payload["modes"], ["consumer"])
            self.assertEqual(payload["provider_status"], "disabled")
            self.assertEqual(payload["consumer_status"], "starting")
            self.assertEqual(payload["promotion_status"], "disabled")
            self.assertNotIn("node_id", payload)
            self.assertNotIn("node_token", payload)
            self.assertEqual(request.call_args.kwargs["node_token"], "node-secret-value")
            self.assertEqual(request.call_args.kwargs["timeout"], 10)
            status_text = runtime.data_plane_status.read_text(encoding="utf-8")
            self.assertNotIn("node-secret-value", status_text)
            self.assertEqual(runtime.last_acknowledged_sequence, 1)

    def test_status_report_failure_records_only_exception_type(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))
            with patch.object(
                data_plane,
                "request_json",
                side_effect=RuntimeError("response exposed node-secret-value"),
            ):
                self.assertFalse(runtime._report_status_once())

            payload = json.loads(
                runtime.data_plane_status.read_text(encoding="utf-8")
            )
            self.assertFalse(payload["success"])
            self.assertEqual(payload["error_code"], "RuntimeError")
            self.assertNotIn(
                "node-secret-value",
                runtime.data_plane_status.read_text(encoding="utf-8"),
            )

    def test_status_report_failure_records_only_safe_http_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = data_plane.DataPlaneRuntime(self.config(root))
            with patch.object(
                data_plane,
                "request_json",
                side_effect=data_plane.SyncError(
                    "response exposed node-secret-value",
                    status_code=409,
                ),
            ):
                self.assertFalse(runtime._report_status_once())

            status_text = runtime.data_plane_status.read_text(encoding="utf-8")
            payload = json.loads(status_text)
            self.assertEqual(payload["error_code"], "SyncErrorHTTP409")
            self.assertNotIn("response exposed", status_text)
            self.assertNotIn("node-secret-value", status_text)


if __name__ == "__main__":
    unittest.main()
