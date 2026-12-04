from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "vpsagg_agent.py"
SPEC = importlib.util.spec_from_file_location("vpsagg_agent", MODULE_PATH)
agent = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = agent
SPEC.loader.exec_module(agent)


class ConfigTests(unittest.TestCase):
    def test_normalizes_endpoint_and_hides_secrets_from_repr(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.json"
            path.write_text(json.dumps({
                "endpoint": "https://controller.example.com",
                "node_token": "secret-node-token",
                "enrollment_key": "secret-enrollment-key",
                "roles": ["worker", "storage", "storage"],
            }))
            os.chmod(path, 0o600)
            config = agent.AgentConfig.load(str(path))
        self.assertEqual(config.endpoint, "https://controller.example.com/api")
        self.assertEqual(config.roles, ("storage", "worker"))
        self.assertNotIn("secret-node-token", repr(config))
        self.assertNotIn("secret-enrollment-key", repr(config))

    def test_rejects_short_daemon_interval(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.json"
            path.write_text(json.dumps({"endpoint": "http://127.0.0.1:1", "interval_seconds": 1}))
            os.chmod(path, 0o600)
            with self.assertRaises(agent.AgentError):
                agent.AgentConfig.load(str(path))

    def test_non_loopback_http_and_unverified_tls_require_lab_override(self):
        with self.assertRaises(agent.AgentError):
            agent.normalize_api_endpoint("http://controller.example.test")
        with self.assertRaises(agent.AgentError):
            agent.ControlPlaneClient(
                agent.AgentConfig(
                    endpoint="https://controller.example.test/api",
                    verify_tls=False,
                    allow_insecure_transport=False,
                )
            )


class StateStoreTests(unittest.TestCase):
    def test_state_is_written_atomically_with_0600_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "nested/state.json"
            store = agent.StateStore(str(path))
            store.save({"node_id": "node-a", "node_token": "secret"})
            self.assertEqual(store.load()["node_id"], "node-a")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class RemoteExecResultSpoolTests(unittest.TestCase):
    def result(self):
        return {
            "exit_code": 0,
            "stdout_b64": "b2s=",
            "stderr_b64": "",
            "claim_token": "vpsrex.v1." + ("a" * 43),
        }

    def test_result_is_written_atomically_and_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            state_path = Path(temporary) / "state.json"
            spool = agent.RemoteExecResultSpool(str(state_path), max_items=1)
            self.assertTrue(spool.enqueue("rex_0123456789abcdef", self.result()))
            self.assertFalse(spool.enqueue("rex_fedcba9876543210", self.result()))
            items = spool.items()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0][1], "rex_0123456789abcdef")
            self.assertEqual(items[0][2], self.result())
            self.assertEqual(stat.S_IMODE(spool.directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(items[0][0].stat().st_mode), 0o600)

    def test_rejects_invalid_task_identity_and_result_shape(self):
        with tempfile.TemporaryDirectory() as temporary:
            spool = agent.RemoteExecResultSpool(str(Path(temporary) / "state.json"))
            with self.assertRaises(agent.AgentError):
                spool.enqueue("../task", self.result())
            with self.assertRaises(agent.AgentError):
                spool.enqueue("rex_0123456789abcdef", {**self.result(), "token": "bad"})


class RemoteExecEnvelopeTests(unittest.TestCase):
    def task(self, expires_at="2099-01-01T00:00:00Z"):
        return {
            "task_id": "rex_0123456789abcdef",
            "command_b64": "dHJ1ZQ==",
            "timeout_seconds": 30,
            "claim_token": "vpsrex.v1." + ("a" * 43),
            "claim_expires_at": expires_at,
        }

    def test_claim_expiry_is_validated_before_execution(self):
        self.assertEqual(
            agent.validate_remote_exec_task(self.task())["command"],
            "true",
        )
        with self.assertRaisesRegex(agent.AgentError, "expired"):
            agent.validate_remote_exec_task(self.task("2000-01-01T00:00:00Z"))

    def test_result_output_and_claim_are_bounded(self):
        result = {
            "exit_code": 0,
            "stdout_b64": "b2s=",
            "claim_token": "vpsrex.v1." + ("a" * 43),
        }
        self.assertEqual(agent.validate_remote_exec_result(result), result)
        with self.assertRaises(agent.AgentError):
            agent.validate_remote_exec_result({**result, "stdout_b64": "%%%"})


class RecordingHandler(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        self.__class__.requests.append((self.command, self.path, dict(self.headers), payload))
        if self.path == "/api/nodes/":
            response = {"node_id": "node-a", "access_token": "per-node-token"}
            status = 201
        else:
            response = {"node_id": "node-a", "status": "draft"}
            status = 200
        body = json.dumps(response).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        self.__class__.requests.append((self.command, self.path, dict(self.headers), payload))
        body = json.dumps({"node_id": "node-a"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


class RedirectTargetHandler(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        self.__class__.requests.append((self.path, dict(self.headers)))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        return


class RedirectingHandler(BaseHTTPRequestHandler):
    status_code = 302
    target_url = ""

    def do_POST(self):
        self.send_response(self.__class__.status_code)
        self.send_header("Location", self.__class__.target_url)
        self.end_headers()

    def log_message(self, *_args):
        return


class ClientTests(unittest.TestCase):
    def setUp(self):
        RecordingHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_enrollment_heartbeat_and_capability_use_scoped_headers(self):
        config = agent.AgentConfig(endpoint=f"http://127.0.0.1:{self.server.server_port}/api")
        client = agent.ControlPlaneClient(config)
        enrolled = client.enroll({"name": "node-a"}, "enrollment-only")
        self.assertEqual(enrolled["access_token"], "per-node-token")
        client.heartbeat({"cpu_cores": 2}, "per-node-token")
        client.upsert_capability("node-a", "compute", "cpu", {"capacity_value": 2}, "per-node-token")

        register = RecordingHandler.requests[0]
        heartbeat = RecordingHandler.requests[1]
        capability = RecordingHandler.requests[2]
        register_headers = {key.lower(): value for key, value in register[2].items()}
        heartbeat_headers = {key.lower(): value for key, value in heartbeat[2].items()}
        capability_headers = {key.lower(): value for key, value in capability[2].items()}
        self.assertEqual(register_headers.get("x-api-key"), "enrollment-only")
        self.assertNotIn("x-node-token", register_headers)
        self.assertEqual(heartbeat_headers.get("x-node-token"), "per-node-token")
        self.assertEqual(capability_headers.get("x-node-token"), "per-node-token")
        self.assertTrue(capability[1].endswith("/nodes/node-a/capabilities/compute/cpu"))

    def test_network_link_uses_node_token_and_an_allowlisted_payload(self):
        config = agent.AgentConfig(endpoint=f"http://127.0.0.1:{self.server.server_port}/api")
        client = agent.ControlPlaneClient(config)
        client.report_provider_network_link(
            "42",
            {
                "path_type": "direct",
                "endpoint": "nodekey:must-not-leave-the-agent",
                "rtt_ms": 21.25,
                "mtu": 1280,
                "successful": True,
                "metadata": {"machineKey": "machinekey:must-not-leave-the-agent"},
                "raw": {"DiscoKey": "discokey:must-not-leave-the-agent"},
            },
            "per-node-token",
        )

        request = RecordingHandler.requests[-1]
        headers = {key.lower(): value for key, value in request[2].items()}
        serialized = json.dumps(request[3])
        self.assertEqual(request[0], "PUT")
        self.assertEqual(request[1], "/api/network/links/by-provider/headscale/42")
        self.assertEqual(headers.get("x-node-token"), "per-node-token")
        self.assertNotIn("x-api-key", headers)
        self.assertEqual(
            request[3],
            {"path_type": "direct", "rtt_ms": 21.25, "mtu": 1280, "successful": True},
        )
        self.assertNotIn("must-not-leave-the-agent", serialized)

    def test_probe_claim_and_result_use_only_node_token(self):
        config = agent.AgentConfig(endpoint=f"http://127.0.0.1:{self.server.server_port}/api")
        client = agent.ControlPlaneClient(config)
        client.claim_network_probe("per-node-token")
        client.submit_network_probe(
            "probe_0123456789abcdef0123456789abcdef",
            {
                "claim_token": "claim-token-that-never-gets-logged-value",
                "observed_at": "2026-07-19T12:00:00Z",
                "path_type": "unknown",
                "ping_attempts": 1,
                "ping_replies": 0,
                "successful": False,
                "error_code": "no_reply",
            },
            "per-node-token",
        )
        claim, result = RecordingHandler.requests[-2:]
        for request in (claim, result):
            headers = {key.lower(): value for key, value in request[2].items()}
            self.assertEqual(headers.get("x-node-token"), "per-node-token")
            self.assertNotIn("x-api-key", headers)
        self.assertEqual(claim[1], "/api/network/probes/tasks/claim")
        self.assertEqual(
            result[1],
            "/api/network/probes/tasks/probe_0123456789abcdef0123456789abcdef/result",
        )

    def test_client_ignores_environment_proxies(self):
        captured = []

        def build_opener(*handlers):
            captured.extend(handlers)
            return type("Opener", (), {"open": lambda *_args, **_kwargs: None})()

        with patch.object(agent.urllib.request, "build_opener", side_effect=build_opener):
            agent.ControlPlaneClient(
                agent.AgentConfig(endpoint="http://127.0.0.1:1/api")
            )
        proxy_handlers = [
            handler
            for handler in captured
            if isinstance(handler, agent.urllib.request.ProxyHandler)
        ]
        self.assertEqual(len(proxy_handlers), 1)
        self.assertEqual(proxy_handlers[0].proxies, {})

    def test_redirects_are_never_followed_with_node_credentials(self):
        target = ThreadingHTTPServer(("127.0.0.1", 0), RedirectTargetHandler)
        redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectingHandler)
        target_thread = Thread(target=target.serve_forever, daemon=True)
        redirect_thread = Thread(target=redirect.serve_forever, daemon=True)
        target_thread.start()
        redirect_thread.start()
        RedirectTargetHandler.requests = []
        RedirectingHandler.target_url = (
            f"http://127.0.0.1:{target.server_port}/stolen"
        )
        try:
            client = agent.ControlPlaneClient(
                agent.AgentConfig(
                    endpoint=f"http://127.0.0.1:{redirect.server_port}/api"
                )
            )
            for code in (301, 302, 303, 307, 308):
                RedirectingHandler.status_code = code
                with self.assertRaises(agent.ControlPlaneError):
                    client.heartbeat({"cpu_cores": 2}, "must-not-be-forwarded")
            self.assertEqual(RedirectTargetHandler.requests, [])
        finally:
            redirect.shutdown()
            target.shutdown()
            redirect.server_close()
            target.server_close()
            redirect_thread.join(timeout=2)
            target_thread.join(timeout=2)


class TailscaleTests(unittest.TestCase):
    def test_parses_overlay_status_without_logging_keys(self):
        response = {
            "BackendState": "Running",
            "Self": {"TailscaleIPs": ["100.64.0.1"], "DNSName": "node.tail.example.", "Online": True, "Relay": "lhr"},
            "Peer": {
                "peer-1": {"Online": True, "CurAddr": "203.0.113.2:41641"},
                "peer-2": {"Online": True, "CurAddr": ""},
            },
        }
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(response)})()
        with patch.object(agent.subprocess, "run", return_value=completed):
            status_value = agent.tailscale_status()
        self.assertTrue(status_value["connected"])
        self.assertEqual(status_value["online_peer_count"], 2)
        self.assertEqual(status_value["direct_peer_count"], 1)
        self.assertEqual(status_value["dns_name"], "node.tail.example")
        self.assertEqual(status_value["network_mode"], "split_tunnel")

    def test_extracts_direct_relay_and_offline_links_without_keys_or_raw_json(self):
        response = {
            "BackendState": "Running",
            "Self": {
                "TailscaleIPs": ["100.64.0.1", "nodekey:not-an-address"],
                "DNSName": "node.tail.example.",
                "Online": True,
                "MachineKey": "machinekey:self-secret",
            },
            "Peer": {
                "nodekey:peer-map-secret-1": {
                    "ID": "101",
                    "Online": True,
                    "CurAddr": "203.0.113.2:41641",
                    "Relay": "lhr",
                    "RTTMs": 12.75,
                    "PathMTU": 1280,
                    "PublicKey": "nodekey:public-secret",
                    "DiscoKey": "discokey:disco-secret",
                },
                "nodekey:peer-map-secret-2": {
                    "ID": 102,
                    "Online": True,
                    "CurAddr": "",
                    "Relay": "fra",
                    "LatencySeconds": 0.042,
                    "MTU": 1420,
                    "MachineKey": "machinekey:peer-secret",
                },
                "nodekey:peer-map-secret-3": {
                    "ID": "103",
                    "Online": False,
                    "CurAddr": "198.51.100.4:41641",
                    "Relay": "sea",
                    "RTTMs": 99,
                    "MTU": 1280,
                    "PreAuthKey": "preauthkey:peer-secret",
                },
                "nodekey:peer-map-secret-4": {
                    "ID": "nodekey:not-a-stable-id",
                    "Online": True,
                    "CurAddr": "198.51.100.5:41641",
                },
            },
            "RawSecret": "tskey-auth-raw-secret",
        }
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(response)})()
        with patch.object(agent.subprocess, "run", return_value=completed):
            status_value = agent.tailscale_status()

        links = {item["provider_peer_id"]: item["payload"] for item in status_value["peer_links"]}
        self.assertEqual(
            links["101"],
            {
                "path_type": "direct",
                "endpoint": "203.0.113.2:41641",
                "rtt_ms": 12.75,
                "mtu": 1280,
                "successful": True,
            },
        )
        self.assertEqual(
            links["102"],
            {
                "path_type": "relay",
                "relay_region": "fra",
                "rtt_ms": 42.0,
                "mtu": 1420,
                "successful": True,
            },
        )
        self.assertEqual(links["103"], {"path_type": "unknown", "successful": False})
        self.assertNotIn("nodekey:not-a-stable-id", links)
        serialized = json.dumps(status_value)
        for secret in ("peer-map-secret", "public-secret", "disco-secret", "peer-secret", "raw-secret"):
            self.assertNotIn(secret, serialized)

    def test_peer_links_are_not_duplicated_into_capability_attributes(self):
        inventory = {
            "memory_available_mb": None,
            "disk_available_gb": None,
            "tailscale": {
                "available": True,
                "connected": True,
                "peer_count": 1,
                "online_peer_count": 1,
                "peer_links": [
                    {"provider_peer_id": "101", "payload": {"path_type": "direct"}}
                ],
            },
        }
        records = agent.capability_records({"cpu_cores": 1}, inventory)
        tailscale_record = next(payload for kind, key, payload in records if (kind, key) == ("custom", "tailscale"))
        self.assertNotIn("peer_links", tailscale_record["attributes"])

    def test_mainland_data_node_only_reports_relay_bandwidth(self):
        heartbeat = {
            "region": "CN",
            "roles": "data,ingress_only,relay,egress",
            "free_bandwidth_mbps": 100,
            "disk_total_gb": 30,
        }
        inventory = {"nominal_bandwidth_mbps": 100, "disk_available_gb": 20}
        records = agent.capability_records(heartbeat, inventory)
        self.assertEqual({kind for kind, _, _ in records}, {"custom", "relay"})
        relay = next(payload for kind, _, payload in records if kind == "relay")
        self.assertFalse(relay["attributes"]["egress_allowed"])

    def test_reports_explicit_exit_node_mode(self):
        response = {
            "BackendState": "Running",
            "Self": {"TailscaleIPs": ["100.64.0.1"], "Online": True},
            "Peer": {
                "exit-1": {
                    "Online": True,
                    "ExitNode": True,
                    "DNSName": "exit-us.tail.example.",
                },
            },
            "ExitNodeStatus": {"Online": True, "TailscaleIPs": ["100.64.0.9"]},
        }
        completed = type("Completed", (), {"returncode": 0, "stdout": json.dumps(response)})()
        with patch.object(agent.subprocess, "run", return_value=completed):
            status_value = agent.tailscale_status()
        self.assertEqual(status_value["network_mode"], "exit_node")
        self.assertEqual(status_value["exit_node"], "exit-us.tail.example")
        self.assertTrue(status_value["exit_node_online"])


class ActiveProbeTests(unittest.TestCase):
    def task(self):
        future = (agent.datetime.now(agent.timezone.utc) + agent.timedelta(minutes=2)).isoformat()
        return {
            "task_id": "probe_0123456789abcdef0123456789abcdef",
            "provider": "headscale",
            "target_provider_node_id": "102",
            "target_address": "100.64.0.2",
            "kind": "ping_netcheck",
            "packet_count": 3,
            "timeout_seconds": 2,
            "mtu_probe_sizes": [1200, 1280],
            "expires_at": future,
            "claim_expires_at": future,
            "claim_token": "claim-token-value-that-is-long-enough",
        }

    def status(self):
        return {
            "Peer": {
                "nodekey:must-not-be-used": {
                    "ID": "102",
                    "TailscaleIPs": ["100.64.0.2"],
                    "MachineKey": "machinekey:must-not-leave",
                }
            }
        }

    def test_rejects_arbitrary_or_mismatched_target_before_ping(self):
        task = self.task()
        task["target_address"] = "192.0.2.50"
        with self.assertRaises(agent.AgentError):
            agent.validate_probe_task(task, self.status())
        task = self.task()
        task["arbitrary_host"] = "scanner.example.test"
        with self.assertRaises(agent.AgentError):
            agent.validate_probe_task(task, self.status())

    def test_executes_only_budgeted_tailscale_commands_and_normalizes_evidence(self):
        status = type("Completed", (), {"returncode": 0, "stdout": json.dumps(self.status())})()
        ping = type(
            "Completed",
            (),
            {
                "returncode": 0,
                "stdout": (
                    "pong from peer (100.64.0.2) via DERP(fra) in 80ms\n"
                    "pong from peer (100.64.0.2) via 203.0.113.2:41641 in 30ms\n"
                    "pong from peer (100.64.0.2) via 203.0.113.2:41641 in 31ms\n"
                ),
            },
        )()
        mtu_ok = type(
            "Completed",
            (),
            {"returncode": 0, "stdout": "pong from peer (100.64.0.2) via 203.0.113.2:41641 in 32ms\n"},
        )()
        netcheck = type(
            "Completed",
            (),
            {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "UDP": True,
                        "IPv4": True,
                        "IPv6": False,
                        "MappingVariesByDestIP": "true",
                        "GlobalV4": "198.51.100.7:41641",
                        "GlobalV6": "not-an-address",
                        "PreferredDERP": 7,
                        "UPnP": "true",
                        "SecretKey": "nodekey:not-returned",
                    }
                ),
            },
        )()
        calls = []

        def run(arguments, timeout):
            calls.append((arguments, timeout))
            return [status, ping, mtu_ok, mtu_ok, netcheck][len(calls) - 1]

        with patch.object(agent, "_run_probe_command", side_effect=run):
            payload = agent.execute_network_probe(self.task(), "tailscale-custom")

        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0][0], ["tailscale-custom", "status", "--json"])
        self.assertEqual(calls[1][0][-1], "100.64.0.2")
        self.assertNotIn("scanner.example.test", json.dumps(calls))
        self.assertEqual(payload["path_sequence"], ["relay", "direct", "direct"])
        self.assertEqual(payload["path_type"], "direct")
        self.assertEqual(payload["ping_attempts"], 3)
        self.assertEqual(payload["ping_replies"], 3)
        self.assertEqual(payload["direct_replies"], 2)
        self.assertEqual(payload["relay_replies"], 1)
        self.assertEqual(payload["mtu"], 1280)
        self.assertEqual(payload["nat_mapping_v4"], "198.51.100.7:41641")
        self.assertTrue(payload["mapping_varies_by_destination"])
        serialized = json.dumps(payload)
        self.assertNotIn("nodekey", serialized)
        self.assertNotIn("MachineKey", serialized)

    def test_custom_socket_is_applied_to_every_probe_command(self):
        status = type(
            "Completed",
            (),
            {"returncode": 0, "stdout": json.dumps(self.status())},
        )()
        no_reply = type("Completed", (), {"returncode": 1, "stdout": ""})()
        calls = []

        def run(arguments, timeout):
            calls.append((arguments, timeout))
            return status if len(calls) == 1 else no_reply

        with patch.object(agent, "_run_probe_command", side_effect=run):
            agent.execute_network_probe(
                self.task(),
                ["/usr/local/bin/tailscale", "--socket=/run/managed.sock"],
            )

        self.assertEqual(len(calls), 5)
        self.assertTrue(
            all(
                arguments[:2]
                == [
                    "/usr/local/bin/tailscale",
                    "--socket=/run/managed.sock",
                ]
                for arguments, _timeout in calls
            )
        )

    def test_invalid_status_never_launches_ping(self):
        invalid = type("Completed", (), {"returncode": 0, "stdout": "{}"})()
        with patch.object(agent, "_run_probe_command", return_value=invalid) as run:
            with self.assertRaises(agent.AgentError):
                agent.execute_network_probe(self.task())
        self.assertEqual(run.call_count, 1)


class NodeAgentTests(unittest.TestCase):
    def test_remote_exec_result_is_retried_without_reexecuting_command(self):
        task = {
            "task_id": "rex_0123456789abcdef",
            "command_b64": "dHJ1ZQ==",
            "timeout_seconds": 30,
            "claim_token": "vpsrex.v1." + ("a" * 43),
            "claim_expires_at": "2099-07-22T00:00:00Z",
        }
        result = {
            "exit_code": 0,
            "stdout_b64": "b2s=",
            "stderr_b64": "",
            "claim_token": task["claim_token"],
        }

        class FakeClient:
            def __init__(self):
                self.claims = 0
                self.submissions = 0

            def claim_remote_exec(self, node_id, node_token):
                self.claims += 1
                return task if self.claims == 1 else None

            def submit_remote_exec(self, task_id, payload, node_token):
                self.submissions += 1
                if self.submissions == 1:
                    raise agent.ControlPlaneError("temporary failure", status_code=503)
                self.last_submission = (task_id, payload, node_token)
                return {}

        with tempfile.TemporaryDirectory() as temporary:
            config = agent.AgentConfig(
                endpoint="http://127.0.0.1:1/api",
                node_id="node-a",
                node_token="node-token",
                state_path=str(Path(temporary) / "state.json"),
            )
            client = FakeClient()
            node_agent = agent.NodeAgent(config, client)
            with patch.object(agent, "execute_remote_exec_task", return_value=result) as execute:
                node_agent.run_claimed_remote_exec()
                self.assertEqual(node_agent.remote_exec_spool.count(), 1)
                node_agent.run_claimed_remote_exec()
                self.assertEqual(execute.call_count, 1)
            self.assertEqual(client.submissions, 2)
            self.assertEqual(client.claims, 2)
            self.assertEqual(node_agent.remote_exec_spool.count(), 0)
            self.assertEqual(client.last_submission, (task["task_id"], result, "node-token"))

    def test_enrolls_once_and_persists_only_node_identity(self):
        class FakeClient:
            def __init__(self):
                self.enroll_count = 0
                self.capabilities = []

            def enroll(self, payload, enrollment_key):
                self.enroll_count += 1
                self.enrollment_key = enrollment_key
                return {"node_id": "node-a", "access_token": "node-token"}

            def heartbeat(self, payload, node_token):
                self.node_token = node_token
                return {"node_id": "node-a", "status": "draft"}, 12.5

            def upsert_capability(self, node_id, capability_type, capability_key, payload, node_token):
                self.capabilities.append((node_id, capability_type, capability_key, payload, node_token))
                return {}

        with tempfile.TemporaryDirectory() as temporary:
            config = agent.AgentConfig(
                endpoint="http://127.0.0.1:1/api",
                enrollment_key="enroll-secret",
                state_path=str(Path(temporary) / "state.json"),
            )
            fake = FakeClient()
            node_agent = agent.NodeAgent(config, fake)
            heartbeat = {"roles": "worker", "capabilities": "heartbeat", "cpu_cores": 1}
            inventory = {"memory_available_mb": None, "disk_available_gb": None, "tailscale": {"available": False}}
            with patch.object(agent, "collect_inventory", return_value=(heartbeat, inventory)):
                node_agent.run_once(force_capability_sync=True)
                node_agent.run_once(force_capability_sync=True)
            self.assertEqual(fake.enroll_count, 1)
            self.assertEqual(fake.node_token, "node-token")
            state = agent.StateStore(config.state_path).load()
            self.assertEqual(state["node_id"], "node-a")
            self.assertEqual(state["node_token"], "node-token")
            self.assertNotIn("enroll-secret", json.dumps(state))

    def test_link_sync_isolates_peer_failures_and_never_logs_server_details(self):
        class FakeClient:
            def __init__(self):
                self.calls = []

            def report_provider_network_link(self, provider_peer_id, payload, node_token):
                self.calls.append((provider_peer_id, payload, node_token))
                if provider_peer_id == "101":
                    raise agent.ControlPlaneError(
                        "server echoed nodekey:must-not-appear-in-logs",
                        status_code=500,
                    )
                return {}

        inventory = {
            "tailscale": {
                "peer_links": [
                    {
                        "provider_peer_id": "101",
                        "payload": {"path_type": "direct", "successful": True},
                    },
                    {
                        "provider_peer_id": "102",
                        "payload": {"path_type": "relay", "relay_region": "fra", "successful": True},
                    },
                ]
            }
        }
        with tempfile.TemporaryDirectory() as temporary:
            config = agent.AgentConfig(
                endpoint="http://127.0.0.1:1/api",
                node_id="node-a",
                node_token="node-token",
                state_path=str(Path(temporary) / "state.json"),
            )
            fake = FakeClient()
            node_agent = agent.NodeAgent(config, fake)
            with self.assertLogs(agent.LOG, level="WARNING") as captured:
                node_agent.sync_network_links(inventory, force=True)

        self.assertEqual([call[0] for call in fake.calls], ["101", "102"])
        self.assertTrue(all(call[2] == "node-token" for call in fake.calls))
        logs = "\n".join(captured.output)
        self.assertIn("HTTP status 500", logs)
        self.assertNotIn("must-not-appear-in-logs", logs)

    def test_multi_volume_disk_paths_report_per_volume_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            vol1 = Path(temporary) / "volume1"
            vol2 = Path(temporary) / "volume2"
            vol1.mkdir()
            vol2.mkdir()
            config = agent.AgentConfig(
                endpoint="https://cp.example/api",
                node_id="fs-cn-synology-sa6400",
                roles=("storage", "nas", "consumer"),
                disk_path=str(vol1),
                disk_paths=(("volume1", str(vol1)), ("volume2", str(vol2))),
            )
            fake_usage = {
                str(vol1): agent.shutil._ntuple_diskusage(1000 * 1024**3, 300 * 1024**3, 650 * 1024**3),
                str(vol2): agent.shutil._ntuple_diskusage(10000 * 1024**3, 2000 * 1024**3, 7500 * 1024**3),
            }
            with unittest.mock.patch.object(agent.shutil, "disk_usage", side_effect=lambda p: fake_usage[str(p)]):
                heartbeat, inventory = agent.collect_inventory(config)
            self.assertEqual(heartbeat["disk_total_gb"], 11000.0)
            # Used pct reflects true available space (11000 - 8150) / 11000 = 25.91%, not ignoring reserved blocks.
            self.assertEqual(heartbeat["disk_used_pct"], 25.91)
            self.assertEqual(inventory["disk_available_gb"], 8150.0)
            records = agent.capability_records(heartbeat, inventory)
            storage_map = {key: payload for kind, key, payload in records if kind == "storage"}
            self.assertEqual(sorted(storage_map), ["volume1", "volume2"])
            self.assertEqual(storage_map["volume1"]["capacity_value"], 1000.0)
            self.assertEqual(storage_map["volume1"]["available_value"], 650.0)
            self.assertEqual(storage_map["volume2"]["capacity_value"], 10000.0)
            self.assertEqual(storage_map["volume2"]["available_value"], 7500.0)


if __name__ == "__main__":
    unittest.main()
