"""Smoke check for provider HTTP Range serving and consumer plan download."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.agent.provider_server import FileCatalog


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(port: int) -> None:
    deadline = time.monotonic() + 5
    url = f"http://127.0.0.1:{port}/agent/health"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError("provider agent did not become healthy")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "shared"
        out = Path(tmp) / "downloads"
        root.mkdir()
        source = root / "hello.txt"
        source.write_text("hello vpsaggregation\n" * 64, encoding="utf-8")

        catalog = FileCatalog(root)
        catalog.refresh()
        manifest = catalog.manifests(created_by="smoke-provider")[0]
        content_hash = manifest["content_hash"]
        port = free_port()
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
                str(port),
                "--allow-unauthenticated-loopback",
            ],
            cwd=Path(__file__).resolve().parents[2],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_health(port)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/agent/files/{content_hash}",
                headers={"Range": "bytes=0-4"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 206
                assert response.read() == b"hello"

            plan = {
                "plan_id": "plan-smoke",
                # This smoke process emulates both ends on one host; the
                # production policy deliberately rejects loopback for a
                # cross-node plan.
                "consumer_id": "provider-smoke",
                "content_hash": content_hash,
                "selected_providers": [
                    {
                        "provider_id": "provider-smoke",
                        "endpoint": f"http://127.0.0.1:{port}/agent/files/{content_hash}",
                        "protocols": ["http_range"],
                    }
                ],
            }
            plan_path = Path(tmp) / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-m", "app.agent.consumer_downloader", str(plan_path), "--output-dir", str(out)],
                cwd=Path(__file__).resolve().parents[2],
                check=True,
                capture_output=True,
                text=True,
            )
            report = json.loads(result.stdout)
            assert report["success"] is True
            assert report["content_hash"] == content_hash
            print("agent_file_transfer_ok")
        finally:
            provider.terminate()
            try:
                provider.wait(timeout=5)
            except subprocess.TimeoutExpired:
                provider.kill()


if __name__ == "__main__":
    main()
