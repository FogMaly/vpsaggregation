#!/usr/bin/env python3
"""Bounded local reproductions: temporary files, fake HTTP, no production writes."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch


def xml_probe():
    from app.services.storage_connector_probe import StorageConnectorProbe, StorageConnectorResponseError

    probe = StorageConnectorProbe(environment="test")
    observations = {}
    for encoding in ("UTF-8", "UTF-16"):
        content = (f'<?xml version="1.0" encoding="{encoding}"?>'
                   '<!DOCTYPE x [<!ENTITY quota "123">]>'
                   '<x><quota-available-bytes>&quota;</quota-available-bytes>'
                   '<quota-used-bytes>0</quota-used-bytes></x>').encode(encoding)
        try:
            result = probe._parse_webdav_capacity(content)
            observations[encoding] = {"accepted": True, "capacity": result.capacity_total_bytes}
        except StorageConnectorResponseError:
            observations[encoding] = {"accepted": False}
    return {"id": "webdav_xml_encoding_bypass", "defect_observed": observations["UTF-16"]["accepted"],
            "observations": observations,
            "boundary": "small internal entity only; no external entity, network or exhaustion payload"}


async def blocking_hash_probe():
    import httpx
    from app.models.storage_connector import StorageConnectorCredentials, StorageConnectorORM
    from app.services import storage_connector_data as module

    async def resolver(_hostname, _port):
        return ["93.184.216.34"]  # MockTransport: this IP is never contacted.

    received = hashlib.sha256()

    async def handler(request):
        async for block in request.stream:
            received.update(block)
        return httpx.Response(201)

    connector = StorageConnectorORM(connector_id="local-probe", name="local-probe", kind="webdav",
        endpoint_url="https://webdav.invalid/gateway", base_path="archive", enabled=True,
        verify_tls=True, egress_allow_cidrs_json="[]", egress_allow_hostnames_json="[]", status="healthy")
    executor = module.StorageConnectorDataExecutor(transport=httpx.MockTransport(handler),
        resolver=resolver, environment="test", evidence_mode="mock")
    credentials = StorageConnectorCredentials(username="local-probe", password="disposable-test-only")
    event_loop_thread = threading.get_ident()
    observed = {}
    original = module._hash_file

    def observed_hash(path):
        started = time.monotonic()
        observed["hash_on_event_loop_thread"] = threading.get_ident() == event_loop_thread
        result = original(path)
        observed["hash_seconds"] = round(time.monotonic() - started, 6)
        observed["size_bytes"] = result[0]
        return result

    with tempfile.TemporaryDirectory(prefix="vpsagg-local-hash-") as temporary:
        source = Path(temporary) / "probe.bin"
        block = b"x" * (1024 * 1024)
        with source.open("wb") as handle:
            for _ in range(32):
                handle.write(block)
        expected = hashlib.sha256(block * 32).hexdigest()
        with patch.object(module, "_hash_file", observed_hash):
            await executor.put(connector, credentials, "probe.bin", source)
        observed["mock_upload_hash_verified"] = received.hexdigest() == expected
    return {"id": "storage_upload_blocks_event_loop", "defect_observed": observed.get("hash_on_event_loop_thread", False),
            "observations": observed,
            "boundary": "actual 32 MiB local file hashing; mock upload, not a production latency measurement"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    # Set before importing application modules: no deployment .env or database use.
    os.environ.update(VPSAGG_DISABLE_ENV_FILES="1", CP_ENVIRONMENT="test",
                      CP_API_SECRET_KEY="local-fault-probe-disposable-secret-32-bytes")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "control-plane"))
    results = []
    for name, run in (("xml", xml_probe), ("async_hash", lambda: asyncio.run(blocking_hash_probe()))):
        try:
            results.append(run())
        except Exception as exc:
            results.append({"id": name, "status": "error", "error": type(exc).__name__})
    payload = {"scope": "local isolated reproductions", "checks": results}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        os.umask(0o077)
        args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text, end="")
    if any(row.get("status") == "error" for row in results):
        return 2
    return int(any(row["defect_observed"] for row in results))


if __name__ == "__main__":
    sys.exit(main())
