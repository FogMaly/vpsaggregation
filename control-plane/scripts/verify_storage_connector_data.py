#!/usr/bin/env python3
"""Perform an explicit WebDAV/S3 PUT + resumable GET acceptance check."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE_OBJECT_PREFIX = "vpsaggregation-acceptance-"
sys.path.insert(0, str(CONTROL_PLANE_ROOT))


def _hash(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def _error_code(error: BaseException) -> str:
    code = str(getattr(error, "code", "") or "").strip()
    if code and len(code) <= 64 and all(character.isalnum() or character in "_-" for character in code):
        return code
    return "acceptance_failed"


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    mode = "real" if args.real else "local"
    started = time.monotonic()
    connector_kind: str | None = None
    temporary_source: Path | None = None
    try:
        from app.core.db import async_session_factory
        from app.core.storage_credentials import StorageCredentialCipher
        from app.repositories.storage_connector_repo import StorageConnectorRepository
        from app.services.storage_connector_data import StorageConnectorDataExecutor

        async with async_session_factory() as session:
            connector = await StorageConnectorRepository(session).get_by_connector_id(
                args.connector_id
            )
        if connector is None:
            raise LookupError
        connector_kind = connector.kind
        credentials = StorageCredentialCipher().decrypt(connector.credentials_encrypted)
        executor = StorageConnectorDataExecutor(
            timeout_seconds=args.timeout,
            evidence_mode=mode,
        )

        if args.source:
            source = args.source.resolve(strict=True)
        else:
            descriptor, raw_path = tempfile.mkstemp(prefix="vpsagg-storage-acceptance-", suffix=".bin")
            os.close(descriptor)
            temporary_source = Path(raw_path)
            with temporary_source.open("wb") as handle:
                handle.write(os.urandom(args.bytes))
                handle.flush()
                os.fsync(handle.fileno())
            source = temporary_source

        size_bytes, digest = _hash(source)
        if mode == "real" and size_bytes < 2:
            # A one-byte (or empty) payload cannot prove Range resume.  Local
            # mode remains useful for edge-case checks, but must not be
            # promoted to the production acceptance evidence described here.
            raise ValueError
        object_key = args.object_key or f"{ACCEPTANCE_OBJECT_PREFIX}{uuid.uuid4().hex}.bin"
        if not object_key.startswith(ACCEPTANCE_OBJECT_PREFIX):
            raise ValueError
        with tempfile.TemporaryDirectory(prefix="vpsagg-storage-download-") as directory:
            destination = Path(directory) / "download.bin"
            resume_bytes = min(max(size_bytes // 3, 1), size_bytes - 1) if size_bytes >= 2 else 0
            if resume_bytes:
                with source.open("rb") as source_handle, destination.with_name(
                    "download.bin.part"
                ).open("wb") as partial_handle:
                    prefix = source_handle.read(resume_bytes)
                    if len(prefix) != resume_bytes:
                        raise OSError
                    partial_handle.write(prefix)
                    partial_handle.flush()
                    os.fsync(partial_handle.fileno())
            uploaded = False
            try:
                await executor.put(connector, credentials, object_key, source)
                uploaded = True
                downloaded = await executor.get(
                    connector,
                    credentials,
                    object_key,
                    destination,
                    expected_size=size_bytes,
                    expected_sha256=digest,
                    resume=True,
                )
                if mode == "real" and downloaded.resumed_from_bytes != resume_bytes:
                    # Servers that ignore Range are safe for normal downloads
                    # (the executor restarts at zero), but they do not satisfy
                    # the explicit resumable-transfer acceptance contract.
                    raise RuntimeError("remote Range resume was not verified")
                downloaded_size, downloaded_digest = _hash(destination)
                if downloaded_size != size_bytes or downloaded_digest != digest:
                    raise RuntimeError("remote read-back integrity was not verified")
                if not args.keep_object:
                    await executor.delete(
                        connector,
                        credentials,
                        object_key,
                        require_existing=True,
                        verify_missing=True,
                    )
                    uploaded = False
            finally:
                if uploaded and not args.keep_object:
                    await executor.delete(connector, credentials, object_key)

        return {
            "connector_id": connector.connector_id,
            "kind": connector.kind,
            "bytes": size_bytes,
            "sha256": f"sha256:{digest}",
            "duration_ms": max(1, int((time.monotonic() - started) * 1000)),
            "result": "success",
            "evidence_mode": mode,
        }
    except Exception as exc:
        return {
            "connector_id": args.connector_id,
            "kind": connector_kind,
            "bytes": 0,
            "sha256": None,
            "duration_ms": max(1, int((time.monotonic() - started) * 1000)),
            "result": f"failed:{_error_code(exc)}",
            "evidence_mode": mode,
        }
    finally:
        if temporary_source is not None:
            try:
                temporary_source.unlink()
            except FileNotFoundError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify a registered WebDAV/S3 connector with a PUT and integrity-checked GET. "
            "No credential, endpoint URL, or object key is emitted."
        )
    )
    parser.add_argument("--connector-id", required=True)
    parser.add_argument("--source", type=Path, help="Optional payload; otherwise a temporary payload is generated")
    parser.add_argument("--bytes", type=int, default=1024 * 1024, help="Generated payload size")
    parser.add_argument(
        "--object-key",
        help=f"Optional safe key beginning with {ACCEPTANCE_OBJECT_PREFIX!r}; omitted from evidence",
    )
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--keep-object",
        action="store_true",
        help="Local/debug mode only; real evidence must verify DELETE and absence",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--real",
        action="store_true",
        help="Production evidence; rejects loopback, placeholder hosts, and mock transports",
    )
    mode.add_argument(
        "--local",
        action="store_true",
        help="Non-production evidence; the same SSRF policy still applies",
    )
    args = parser.parse_args()
    if args.bytes < 0 or args.bytes > 1024 * 1024 * 1024:
        parser.error("--bytes must be between 0 and 1073741824")
    if args.timeout <= 0 or args.timeout > 600:
        parser.error("--timeout must be between 0 and 600 seconds")
    if args.real and args.keep_object:
        parser.error("--real requires DELETE permission verification; omit --keep-object")
    result = asyncio.run(_run(args))
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    return 0 if result["result"] == "success" else 2


if __name__ == "__main__":
    raise SystemExit(main())
