"""Smoke check for consumer worker polling plans and reporting results."""
from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agent.consumer_worker import run_once
from app.agent.provider_server import FileCatalog


class ControlHandler(BaseHTTPRequestHandler):
    plan: dict = {}
    reports: list[dict] = []
    claims: list[dict] = []
    progress: list[dict] = []
    events: list[str] = []
    node_tokens: list[str | None] = []
    plan_query: dict[str, list[str]] = {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/transfers/plans":
            ControlHandler.node_tokens.append(self.headers.get("X-Node-Token"))
            ControlHandler.plan_query = urllib.parse.parse_qs(parsed.query)
            ControlHandler.events.append("list")
            body = json.dumps([ControlHandler.plan]).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self.path.startswith("/api/transfers/plans/"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        ControlHandler.node_tokens.append(self.headers.get("X-Node-Token"))
        if self.path.endswith("/claim"):
            ControlHandler.claims.append(payload)
            ControlHandler.events.append("claim")
            response = {**ControlHandler.plan, "status": "running", "claimed_by": payload["worker_id"]}
            raw = json.dumps(response).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if not self.path.endswith("/reports"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        ControlHandler.reports.append(payload)
        ControlHandler.events.append("report")
        response = {"report_id": "worker-report", "success": payload.get("success")}
        raw = json.dumps(response).encode("utf-8")
        self.send_response(HTTPStatus.CREATED)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_PUT(self) -> None:
        if "/api/transfers/plans/" not in self.path or not self.path.endswith("/progress"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        ControlHandler.node_tokens.append(self.headers.get("X-Node-Token"))
        chunk_id = self.path.split("/chunks/", 1)[1].split("/", 1)[0]
        ControlHandler.progress.append({"chunk_id": chunk_id, **payload})
        ControlHandler.events.append(f"progress:{chunk_id}")
        raw = json.dumps({"chunk_id": chunk_id, **payload}).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args) -> None:
        return


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(port: int) -> None:
    import urllib.request

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/agent/health", timeout=0.5) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError("provider did not start")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "shared"
        out = Path(tmp) / "downloads"
        root.mkdir()
        source = root / "payload.txt"
        source.write_text("consumer worker payload\n" * 32, encoding="utf-8")
        source_bytes = source.read_bytes()
        catalog = FileCatalog(root)
        catalog.refresh()
        manifest = catalog.manifests()[0]
        content_hash = manifest["content_hash"]

        provider_port = free_port()
        provider = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "app.agent.provider_server",
                "--root",
                str(root),
                "--host",
                "127.0.0.1",
                "--port",
                str(provider_port),
                "--allow-unauthenticated-loopback",
            ],
            cwd=Path(__file__).resolve().parents[2],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        control = ThreadingHTTPServer(("127.0.0.1", 0), ControlHandler)
        control_thread = threading.Thread(target=control.serve_forever, daemon=True)
        control_thread.start()
        try:
            wait_health(provider_port)
            ControlHandler.reports = []
            ControlHandler.claims = []
            ControlHandler.progress = []
            ControlHandler.events = []
            ControlHandler.node_tokens = []
            midpoint = len(source_bytes) // 2
            chunk_specs = [
                ("chunk-a", 0, midpoint),
                ("chunk-b", midpoint, len(source_bytes) - midpoint),
            ]
            ControlHandler.plan = {
                "plan_id": "plan-worker-smoke",
                # The provider is a loopback test server in this smoke; use a
                # same-node identity so the production cross-node loopback
                # guard remains active.
                "consumer_id": "provider-worker",
                "content_hash": content_hash,
                "total_bytes": len(source_bytes),
                "requested_offset": 0,
                "requested_length": len(source_bytes),
                "parallelism": 2,
                "selected_providers_json": json.dumps([
                    {
                        "provider_id": "provider-worker",
                        "endpoint": f"http://127.0.0.1:{provider_port}/agent/files/{content_hash}",
                        "protocols": ["http_range"],
                    }
                ]),
                "auth_tokens_json": "{}",
                "chunks_json": json.dumps([
                    {
                        "chunk_id": chunk_id,
                        "ordinal": index,
                        "offset": offset,
                        "length": length,
                        "provider_id": "provider-worker",
                        "alternate_provider_ids": [],
                        "sha256": hashlib.sha256(source_bytes[offset:offset + length]).hexdigest(),
                    }
                    for index, (chunk_id, offset, length) in enumerate(chunk_specs)
                ]),
            }
            control_url = f"http://127.0.0.1:{control.server_address[1]}"
            results = run_once(
                control_url,
                "provider-worker",
                out,
                node_token="node-token",
                worker_id="worker-smoke",
                limit=5,
                timeout=5,
            )
            assert len(results) == 1
            assert results[0]["success"] is True
            assert results[0]["full_hash_verified"] is True
            assert results[0]["bytes_transferred"] == len(source_bytes)
            assert ControlHandler.plan_query["status"] == ["claimable"]
            assert ControlHandler.plan_query["worker_id"] == ["worker-smoke"]
            assert ControlHandler.claims == [{"worker_id": "worker-smoke", "lease_seconds": 60}]
            assert len(ControlHandler.progress) == 2
            assert all(item["status"] == "completed" for item in ControlHandler.progress)
            assert all(item["bytes_completed"] > 0 for item in ControlHandler.progress)
            assert all(token == "node-token" for token in ControlHandler.node_tokens)
            assert ControlHandler.reports[0]["plan_id"] == "plan-worker-smoke"
            assert ControlHandler.reports[0]["success"] is True
            assert ControlHandler.events[0:2] == ["list", "claim"]
            assert ControlHandler.events[-1] == "report"
            assert all(event.startswith("progress:") for event in ControlHandler.events[2:-1])
            print("consumer_worker_ok")
        finally:
            provider.terminate()
            try:
                provider.wait(timeout=5)
            except subprocess.TimeoutExpired:
                provider.kill()
            control.shutdown()
            control.server_close()
            control_thread.join(timeout=5)


if __name__ == "__main__":
    main()
