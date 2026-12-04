#!/usr/bin/env python3
"""Create deterministic, incompressible transfer fixtures without leaking secrets.

Physical fixtures are generated with OpenSSL AES-CTR over a zero stream.  The
seed is a public test identifier, not a credential.  Logical fixtures are
sparse files and must never be used as throughput evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path


GIB = 1024**3
SIZES = {
    "1g": 1 * GIB,
    "5g": 5 * GIB,
    "20g": 20 * GIB,
    "500g": 500 * GIB,
}
BUFFER_BYTES = 8 * 1024 * 1024


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _safe_destination(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("--output must be an absolute path")
    parent = path.parent.resolve(strict=True)
    destination = parent / path.name
    if not path.name or path.name in {".", ".."}:
        raise ValueError("--output must name a file")
    try:
        existing = destination.lstat()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        raise FileExistsError(f"destination already exists: {destination}")
    if stat.S_ISLNK(parent.lstat().st_mode):
        raise ValueError("destination parent must not be a symbolic link")
    return destination


def _require_capacity(path: Path, size_bytes: int) -> None:
    available = shutil.disk_usage(path.parent).free
    margin = max(GIB, min(20 * GIB, size_bytes // 20))
    if available < size_bytes + margin:
        raise OSError(
            f"insufficient free space: need {size_bytes + margin} bytes including safety margin, "
            f"have {available}"
        )


def _temporary_file(destination: Path) -> tuple[int, Path]:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".partial",
        dir=destination.parent,
    )
    os.fchmod(descriptor, 0o640)
    return descriptor, Path(name)


def _create_logical(destination: Path, size_bytes: int) -> dict[str, object]:
    descriptor, temporary = _temporary_file(destination)
    started = time.monotonic()
    try:
        os.ftruncate(descriptor, size_bytes)
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return {
        "path": str(destination),
        "size_bytes": size_bytes,
        "storage": "sparse-placeholder",
        "throughput_payload": False,
        "sha256": None,
        "duration_ms": max(1, int((time.monotonic() - started) * 1000)),
    }


def _create_physical(destination: Path, size_bytes: int, seed: str) -> dict[str, object]:
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("openssl is required for physical fixtures")
    _require_capacity(destination, size_bytes)
    key = hashlib.sha256(f"vpsaggregation-fixture:key:{seed}".encode()).hexdigest()
    iv = hashlib.sha256(f"vpsaggregation-fixture:iv:{seed}".encode()).hexdigest()[:32]
    descriptor, temporary = _temporary_file(destination)
    digest = hashlib.sha256()
    written = 0
    started = time.monotonic()
    source = open("/dev/zero", "rb")
    process = subprocess.Popen(
        [openssl, "enc", "-aes-256-ctr", "-K", key, "-iv", iv, "-nosalt"],
        stdin=source,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        while written < size_bytes:
            wanted = min(BUFFER_BYTES, size_bytes - written)
            block = process.stdout.read(wanted)
            if not block:
                stderr = (process.stderr.read(4096) if process.stderr is not None else b"")
                raise RuntimeError(
                    "openssl ended before producing the requested fixture: "
                    + stderr.decode("utf-8", errors="replace").strip()[:512]
                )
            view = memoryview(block)
            while view:
                count = os.write(descriptor, view)
                view = view[count:]
            digest.update(block)
            written += len(block)
        process.terminate()
        process.wait(timeout=30)
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    finally:
        source.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    duration_ms = max(1, int((time.monotonic() - started) * 1000))
    return {
        "path": str(destination),
        "size_bytes": size_bytes,
        "storage": "physical-deterministic-aes-ctr",
        "throughput_payload": True,
        "sha256": f"sha256:{digest.hexdigest()}",
        "duration_ms": duration_ms,
        "generation_mib_per_second": round(
            (size_bytes / (1024**2)) / (duration_ms / 1000), 3
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare one VPSAggregation transfer fixture")
    size_group = parser.add_mutually_exclusive_group(required=True)
    size_group.add_argument("--size", choices=sorted(SIZES))
    size_group.add_argument("--size-bytes", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--output", required=True)
    parser.add_argument("--mode", choices=("physical", "logical"), default="physical")
    parser.add_argument("--seed", default="vpsaggregation-acceptance-v1")
    parser.add_argument(
        "--allow-physical-500g",
        action="store_true",
        help="Acknowledge the capacity and I/O cost of a physical 500 GiB fixture",
    )
    args = parser.parse_args()
    size_bytes = SIZES[args.size] if args.size else int(args.size_bytes or 0)
    if not 1 <= size_bytes < 2**63:
        parser.error("fixture size must be a positive signed 64-bit byte count")
    if args.mode == "physical" and size_bytes >= SIZES["500g"] and not args.allow_physical_500g:
        parser.error("physical 500 GiB generation requires --allow-physical-500g")
    if (
        not args.seed
        or len(args.seed) > 128
        or any(character in args.seed for character in "\r\n\x00")
    ):
        parser.error("--seed is invalid")
    try:
        destination = _safe_destination(args.output)
        result = (
            _create_logical(destination, size_bytes)
            if args.mode == "logical"
            else _create_physical(destination, size_bytes, args.seed)
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"success": True, **result}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
