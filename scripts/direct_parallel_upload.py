#!/usr/bin/env python3
"""Multi-stream parallel direct uploader (strictly bypasses local HTTP/SOCKS proxy).

Uploads a large local file over N concurrent direct OpenSSH streams (`ProxyCommand=none`,
`ProxyJump=none`, proxy env vars stripped) to a remote Linux provider directory using
exact-offset `os.pwrite`, then verifies full SHA-256 and atomically moves into place.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB per stream chunk

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)


def clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    return env


def ssh_cmd(target: str, remote_cmd: str) -> list[str]:
    return [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=4",
        "-o", "ProxyCommand=none",
        "-o", "ProxyJump=none",
        "-o", "Compression=no",
        target,
        remote_cmd,
    ]


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def upload_chunk(
    *,
    local_path: Path,
    target: str,
    remote_part: str,
    offset: int,
    length: int,
    max_attempts: int = 4,
) -> int:
    with local_path.open("rb") as f:
        f.seek(offset)
        data = f.read(length)
    expected = hashlib.sha256(data).hexdigest()
    py_writer = (
        "python3 -c \"import hashlib, os, sys; "
        f"p={remote_part!r}; off={offset}; want={expected!r}; "
        "buf=sys.stdin.buffer.read(); "
        "got=hashlib.sha256(buf).hexdigest(); "
        "assert got==want, f'hash mismatch {got}!={want}'; "
        "fd=os.open(p, os.O_WRONLY|os.O_CREAT, 0o600); "
        "w=0; mv=memoryview(buf)\n"
        "while w < len(buf): w += os.pwrite(fd, mv[w:], off + w)\n"
        "os.close(fd)\""
    )
    last_err = ""
    for attempt in range(1, max_attempts + 1):
        proc = subprocess.run(
            ssh_cmd(target, py_writer),
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=clean_env(),
        )
        if proc.returncode == 0:
            return length
        last_err = proc.stderr.decode("utf-8", errors="replace").strip()
        time.sleep(min(2 * attempt, 6))
    raise RuntimeError(f"Chunk offset={offset} failed after {max_attempts} attempts: {last_err}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Direct proxy-bypass multi-stream SSH uploader")
    parser.add_argument("--file", required=True)
    parser.add_argument("--target", default="myvps")
    parser.add_argument("--remote-dir", default="/srv/fognas-provider")
    parser.add_argument("--remote-name", required=True)
    parser.add_argument("--streams", type=int, default=8)
    args = parser.parse_args()

    local_path = Path(args.file)
    if not local_path.is_file():
        print(f"ERROR: file not found: {local_path}", file=sys.stderr)
        return 1

    size_bytes = local_path.stat().st_size
    remote_final = f"{args.remote_dir.rstrip('/')}/{args.remote_name}"
    remote_part = f"{args.remote_dir.rstrip('/')}/.{args.remote_name}.part"

    print(f"[1/4] Local file: {local_path} ({size_bytes / (1024**2):.2f} MiB, DIRECT NO-PROXY, streams={args.streams})", flush=True)
    local_sha = compute_sha256(local_path)
    print(f"      local_sha256 = {local_sha}", flush=True)

    # Pre-allocate remote sparse/exact file
    prep = f"mkdir -p {shlex.quote(args.remote_dir)} && truncate -s {size_bytes} {shlex.quote(remote_part)} && chmod 600 {shlex.quote(remote_part)}"
    subprocess.run(ssh_cmd(args.target, prep), check=True, env=clean_env())

    chunks: list[tuple[int, int]] = []
    off = 0
    while off < size_bytes:
        n = min(CHUNK_SIZE, size_bytes - off)
        chunks.append((off, n))
        off += n

    print(f"[2/4] Uploading {len(chunks)} chunks ({CHUNK_SIZE // (1024**2)} MiB each) across {args.streams} direct streams...", flush=True)
    t0 = time.monotonic()
    done_bytes = 0
    done_chunks = 0
    lock = threading.Lock()
    last_print = 0.0

    def worker(item: tuple[int, int]) -> None:
        nonlocal done_bytes, done_chunks, last_print
        o, ln = item
        n = upload_chunk(
            local_path=local_path,
            target=args.target,
            remote_part=remote_part,
            offset=o,
            length=ln,
        )
        with lock:
            done_bytes += n
            done_chunks += 1
            now = time.monotonic()
            if done_chunks == len(chunks) or now - last_print >= 10.0:
                dt = max(now - t0, 0.1)
                mbps = (done_bytes / (1024**2)) / dt
                pct = done_bytes * 100.0 / size_bytes
                print(
                    f"      [{dt:6.1f}s] {done_chunks}/{len(chunks)} chunks | {pct:5.1f}% | {done_bytes / (1024**2):7.1f} MiB | avg {mbps:.2f} MB/s ({mbps * 8:.1f} Mbps)",
                    flush=True,
                )
                last_print = now

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.streams) as ex:
        futs = [ex.submit(worker, c) for c in chunks]
        for f in futs:
            f.result()

    dt = max(time.monotonic() - t0, 0.1)
    print(f"[3/4] All chunks uploaded in {dt:.1f}s (avg {(size_bytes / (1024**2)) / dt:.2f} MB/s). Verifying remote SHA-256...", flush=True)
    verify_cmd = (
        f"GOT=$(sha256sum {shlex.quote(remote_part)} | awk '{{print $1}}'); "
        f"echo remote_sha256=$GOT; "
        f"test \"$GOT\" = {shlex.quote(local_sha)} && "
        f"chmod 0644 {shlex.quote(remote_part)} && "
        f"mv -f {shlex.quote(remote_part)} {shlex.quote(remote_final)} && "
        f"ls -lh {shlex.quote(remote_final)}"
    )
    subprocess.run(ssh_cmd(args.target, verify_cmd), check=True, env=clean_env())
    print(f"[4/4] DONE: {args.target}:{remote_final} verified sha256:{local_sha}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
