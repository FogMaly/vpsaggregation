from __future__ import annotations

import json
import os
import subprocess
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


SCRIPT = Path(__file__).resolve().parents[1] / "komari_asset_audit_submit.sh"


class AuditHandler(BaseHTTPRequestHandler):
    requests = []
    response_body = b'{"status":"accepted"}'
    response_status = 200
    response_content_length = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.__class__.requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": body}
        )
        self.send_response(self.__class__.response_status)
        self.send_header("Content-Type", "application/json")
        content_length = self.__class__.response_content_length
        if content_length is None:
            content_length = len(self.__class__.response_body)
        self.send_header("Content-Length", str(content_length))
        self.end_headers()
        self.wfile.write(self.__class__.response_body)

    def log_message(self, *_args):
        return


class RedirectSourceHandler(BaseHTTPRequestHandler):
    target_url = ""
    requests = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.__class__.requests.append(dict(self.headers))
        self.send_response(302)
        self.send_header("Location", self.__class__.target_url)
        self.end_headers()

    def log_message(self, *_args):
        return


class RedirectTargetHandler(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        self.__class__.requests.append(dict(self.headers))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        return


def start_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def run_submit(endpoint: str, node_id: str = "node-a", token: str = "audit-token"):
    environment = os.environ.copy()
    environment.update(
        {
            "VPSAGG_CONTROL_URL": endpoint,
            "VPSAGG_NODE_ID": node_id,
            "VPSAGG_NODE_TOKEN": token,
            "VPSAGG_AUDIT_SOURCE": "test",
            # The script must use an explicit empty ProxyHandler rather than
            # trusting these host-provided values.
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
        }
    )
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=45,
    )


class KomariAssetAuditSubmitTests(unittest.TestCase):
    def setUp(self):
        AuditHandler.requests = []
        AuditHandler.response_body = b'{"status":"accepted"}'
        AuditHandler.response_status = 200
        AuditHandler.response_content_length = None
        RedirectSourceHandler.requests = []
        RedirectTargetHandler.requests = []

    def test_non_loopback_http_is_rejected_before_collection(self):
        result = run_submit("http://control.example.test/api")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("non-loopback http", result.stderr.lower())
        self.assertNotIn("audit-token", result.stdout + result.stderr)

    def test_redirect_never_forwards_node_token(self):
        target, target_thread = start_server(RedirectTargetHandler)
        source, source_thread = start_server(RedirectSourceHandler)
        RedirectSourceHandler.target_url = (
            f"http://127.0.0.1:{target.server_port}/stolen"
        )
        try:
            result = run_submit(
                f"http://127.0.0.1:{source.server_port}/api",
                node_id="node/with/slashes",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(len(RedirectSourceHandler.requests), 1)
            self.assertEqual(RedirectTargetHandler.requests, [])
            self.assertNotIn("audit-token", result.stdout + result.stderr)
        finally:
            source.shutdown()
            target.shutdown()
            source.server_close()
            target.server_close()
            source_thread.join(timeout=2)
            target_thread.join(timeout=2)

    def test_loopback_http_succeeds_without_proxy_and_quotes_node_id(self):
        server, thread = start_server(AuditHandler)
        try:
            result = run_submit(
                f"http://127.0.0.1:{server.server_port}/api",
                node_id="node/with spaces",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(AuditHandler.requests), 1)
            request = AuditHandler.requests[0]
            self.assertEqual(
                request["path"], "/api/komari/nodes/node%2Fwith%20spaces/asset-audit"
            )
            self.assertEqual(request["headers"].get("X-Node-Token"), "audit-token")
            payload = json.loads(request["body"])
            self.assertEqual(payload["source"], "test")
            self.assertIn("accepted", result.stdout)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_oversized_response_is_rejected(self):
        server, thread = start_server(AuditHandler)
        AuditHandler.response_content_length = 1024 * 1024 + 1
        try:
            result = run_submit(f"http://127.0.0.1:{server.server_port}/api")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("too large", result.stderr.lower())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_query_fragment_and_credentials_are_rejected(self):
        for endpoint in (
            "https://control.example.test/api?tenant=one",
            "https://control.example.test/api#fragment",
            "https://user:password@control.example.test/api",
        ):
            with self.subTest(endpoint=endpoint):
                result = run_submit(endpoint)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("audit-token", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
