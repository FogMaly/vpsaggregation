import asyncio
import hashlib
import io
import json
import os
import socket
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from app.api.routes.install import INSTALL_SCRIPT
from app.api.routes.agent_distribution import (
    _agent_bundle,
    complete_agent_bundle,
    complete_agent_bundle_checksum,
    complete_agent_source,
    install_complete_agent_script,
    freeze_agent_bundle,
)



def test_distribution_endpoints_return_no_store_assets():
    installer = asyncio.run(install_complete_agent_script())
    source = asyncio.run(complete_agent_source())

    assert installer.headers["cache-control"] == "no-store"
    assert installer.body == INSTALL_SCRIPT.encode("utf-8")
    for private_input in (
        b"--token-stdin",
        b"--token-file PATH",
        b"--enrollment-ticket-stdin",
        b"--overlay-auth-key-stdin",
        b"--network-binding-token-stdin",
    ):
        assert private_input in installer.body
    for argv_secret in (
        b"--token TOKEN",
        b"--overlay-auth-key KEY",
        b"--network-binding-token KEY",
    ):
        assert argv_secret not in installer.body
    syntax = subprocess.run(
        ["bash", "-n"],
        input=installer.body,
        capture_output=True,
        timeout=10,
    )
    assert syntax.returncode == 0, syntax.stderr.decode("utf-8", errors="replace")
    assert source.headers["cache-control"] == "no-store"
    assert b'VERSION = "0.3.0"' in source.body


def test_data_plane_bundle_is_self_contained_and_checksum_matches():
    freeze_agent_bundle()
    bundle_response = asyncio.run(complete_agent_bundle())
    checksum_response = asyncio.run(complete_agent_bundle_checksum())
    payload = bytes(bundle_response.body)
    digest = hashlib.sha256(payload).hexdigest()

    assert bundle_response.headers["cache-control"] == "no-store"
    assert bundle_response.headers["x-vpsagg-agent-bundle-sha256"] == digest
    assert checksum_response.headers["cache-control"] == "no-store"
    assert checksum_response.body.decode().split()[0] == digest
    assert payload == _agent_bundle()
    assert int.from_bytes(payload[4:8], "little") == 0

    with TemporaryDirectory() as directory:
        root = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            names = archive.getnames()
            assert "app/agent/tailscale_localapi.py" in names
            assert "app/agent/library_path.py" in names
            assert "vpsagg_agent.py" in names
            assert "prepare_transfer_fixture.py" in names
            assert all(not name.startswith("/") and ".." not in Path(name).parts for name in names)
            archive.extractall(root, filter="data")
        result = subprocess.run(
            ["python3", str(root / "vpsagg_data_plane.py"), "--version"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0.2.0"


def test_bundle_fixture_tool_creates_only_an_explicit_logical_test_object():
    payload = _agent_bundle()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            archive.extractall(root, filter="data")
        output = root / "fixture.logical"
        result = subprocess.run(
            [
                "python3",
                str(root / "prepare_transfer_fixture.py"),
                "--size-bytes",
                "1048576",
                "--mode",
                "logical",
                "--output",
                str(output),
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["throughput_payload"] is False
        assert report["storage"] == "sparse-placeholder"
        assert output.stat().st_size == 1048576


def test_data_plane_bundle_is_reproducible_across_worker_caches():
    first = _agent_bundle()
    _agent_bundle.cache_clear()
    second = _agent_bundle()
    assert second == first


def test_distribution_bundle_is_frozen_before_serving(monkeypatch):
    from app.api.routes import agent_distribution

    original = agent_distribution._STARTUP_AGENT_BUNDLE
    try:
        agent_distribution._STARTUP_AGENT_BUNDLE = None
        with pytest.raises(RuntimeError):
            asyncio.run(complete_agent_bundle())
        expected = freeze_agent_bundle()
        monkeypatch.setattr(agent_distribution, "_agent_bundle", lambda: b"changed")
        response = asyncio.run(complete_agent_bundle())
        assert hashlib.sha256(response.body).hexdigest() == expected
        assert response.body != b"changed"
    finally:
        agent_distribution._STARTUP_AGENT_BUNDLE = original


def test_bundle_checksum_is_explicitly_same_origin_not_a_signature():
    source = Path(
        complete_agent_bundle_checksum.__code__.co_filename
    ).read_text(encoding="utf-8")
    assert "same-origin digest" in source
    assert "not an independent signature" in source
    assert "rollback protection" in source


def test_data_plane_bundle_executes_scoped_range_transfer():
    payload = _agent_bundle()
    data = bytes(range(256)) * 32
    content_hash = f"sha256:{hashlib.sha256(data).hexdigest()}"
    plan_id = "bundle-range-plan"
    node_id = "bundle-local-node"
    # This subprocess test intentionally stays on one host. A static token on
    # an explicit loopback listener is the Provider's isolated lab mode; it
    # does not pretend a cross-node loopback hop is a Headscale connection.
    transfer_token = "bundle-static-loopback-lab-token"

    with TemporaryDirectory() as directory:
        root = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            archive.extractall(root, filter="data")
        shared = root / "shared"
        downloads = root / "downloads"
        shared.mkdir()
        (shared / "payload.bin").write_bytes(data)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        endpoint = f"http://127.0.0.1:{port}/agent/files/{content_hash}"
        chunk_size = len(data) // 2
        chunks = []
        for ordinal, offset in enumerate(range(0, len(data), chunk_size)):
            chunk = data[offset : offset + chunk_size]
            chunks.append(
                {
                    "chunk_id": f"chunk-{ordinal}",
                    "ordinal": ordinal,
                    "offset": offset,
                    "length": len(chunk),
                    "provider_id": node_id,
                    "alternate_provider_ids": [],
                    "sha256": hashlib.sha256(chunk).hexdigest(),
                }
            )
        plan = {
            "plan_id": plan_id,
            "consumer_id": node_id,
            "content_hash": content_hash,
            "strategy": "single_provider_range",
            "selected_providers": [{"provider_id": node_id, "endpoint": endpoint}],
            "auth_tokens": {node_id: {"token": transfer_token}},
            "chunks": chunks,
            "total_bytes": len(data),
            "requested_offset": 0,
            "requested_length": len(data),
            "parallelism": 2,
        }
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        environment = {
            **os.environ,
            "PYTHONPATH": str(root),
            "VPSAGG_AGENT_QUIET": "1",
        }
        provider = subprocess.Popen(
            [
                "python3",
                "-m",
                "app.agent.provider_server",
                "--root",
                str(shared),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--token",
                transfer_token,
            ],
            cwd=root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/agent/health",
                        timeout=0.5,
                    ) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            result = subprocess.run(
                [
                    "python3",
                    "-m",
                    "app.agent.consumer_downloader",
                    str(plan_path),
                    "--output-dir",
                    str(downloads),
                    "--no-report",
                ],
                cwd=root,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
            )
        finally:
            provider.terminate()
            try:
                provider.wait(timeout=5)
            except subprocess.TimeoutExpired:
                provider.kill()
                provider.wait(timeout=5)

        assert result.returncode == 0, result.stderr or result.stdout
        report = json.loads(result.stdout)
        assert report["full_hash_verified"] is True
        assert report["verified_chunk_count"] == 2
        assert Path(report["output_path"]).read_bytes() == data
