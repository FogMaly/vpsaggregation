#!/usr/bin/env python3
"""End-to-end local-PC -> all normal overseas Providers -> Synology SA6400 multi-source benchmark.

Uses the HTTPS Admin API with a password supplied interactively or via
VPSAGG_ADMIN_PASSWORD. The benchmark file must already be seeded on Providers.

Workflow:
1. Verifies local file (`256 MiB` or `1 GiB`) and computes its SHA-256.
2. Waits for available replicas of the file on Providers.
3. Grants `fs-cn-synology-sa6400` file access (`POST /api/files/{hash}/access/grants`).
4. Submits a multi-source transfer request to `fs-cn-synology-sa6400`, then polls
   per-provider chunk progress and verifies the Consumer's final SHA-256 report.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Strictly bypass any local Windows HTTP/SOCKS proxy (e.g. 127.0.0.1:10808)
for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_var, None)


class AdminClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        # Explicitly bypass Windows system proxy and HTTP_PROXY/HTTPS_PROXY env vars
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.cj),
        )
        self.origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(self.base_url))

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Origin": self.origin,
            "Referer": f"{self.origin}/",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {body}") from None

    def login(self, username: str, password: str) -> None:
        self.request("POST", "/api/auth/login", {"username": username, "password": password})


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(4 * 1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return f"sha256:{h.hexdigest()}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Trigger & monitor full normal-node multi-source transfer to Synology")
    parser.add_argument("--control-url", default="https://v.fogidc.com")
    parser.add_argument("--username", default="fogmaly")
    parser.add_argument("--file", default=r"E:\AI\fognas\temp\multi-bench\fognas-bench-256m.bin")
    parser.add_argument("--consumer-id", default="fs-cn-synology-sa6400")
    parser.add_argument("--priority", type=int, default=0, help="0 = normal L1 nodes only")
    parser.add_argument("--max-parallelism", type=int, default=0, help="0 = auto-all eligible nodes")
    parser.add_argument("--ttl-minutes", type=int, default=30)
    parser.add_argument("--wait-inventory-seconds", type=int, default=90)
    parser.add_argument("--min-providers", type=int, default=2)
    args = parser.parse_args()

    file_path = Path(args.file)
    if not file_path.is_file():
        print(f"ERROR: file not found: {file_path}", file=sys.stderr)
        return 1

    size_bytes = file_path.stat().st_size
    print(f"[1/5] Hashing local file {file_path.name} ({size_bytes / (1024**2):.1f} MiB)...")
    content_hash = sha256_file(file_path)
    print(f"      content_hash = {content_hash}")

    password = os.environ.get("VPSAGG_ADMIN_PASSWORD") or getpass.getpass(f"Admin password for {args.username}@{args.control_url}: ")
    client = AdminClient(args.control_url)
    client.login(args.username, password)
    print(f"[2/5] Authenticated to {args.control_url} as {args.username}.")

    # Wait for Providers to report inventory for content_hash
    deadline = time.monotonic() + args.wait_inventory_seconds
    providers: list[dict[str, Any]] = []
    while True:
        try:
            providers = client.request("GET", f"/api/files/{urllib.parse.quote(content_hash, safe='')}/providers")
        except RuntimeError:
            providers = []
        providers = [provider for provider in providers if provider.get("status") == "available"]
        if len(providers) >= args.min_providers or time.monotonic() >= deadline:
            break
        print(f"      Waiting for >= {args.min_providers} providers (currently {len(providers)})...")
        time.sleep(5)

    provider_ids = [p.get("provider_id") for p in providers if p.get("provider_id")]
    print(f"[3/5] Discovered {len(provider_ids)} provider replicas: {provider_ids}")
    if len(provider_ids) < args.min_providers:
        print(f"ERROR: expected {args.min_providers} available replicas, found {len(provider_ids)}.", file=sys.stderr)
        return 1

    # Grant consumer access
    client.request(
        "POST",
        f"/api/files/{urllib.parse.quote(content_hash, safe='')}/access/grants",
        {"consumer_id": args.consumer_id},
    )
    print(f"[4/5] Granted {args.consumer_id} access to {content_hash}.")

    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=args.ttl_minutes)).replace(tzinfo=None).isoformat()
    req_payload = {
        "consumer_id": args.consumer_id,
        "content_hash": content_hash,
        "requested_offset": 0,
        "requested_length": size_bytes,
        "priority": args.priority,
        "expires_at": expires_at,
    }
    if args.max_parallelism > 0:
        req_payload["max_parallelism"] = args.max_parallelism
    created = client.request("POST", "/api/transfers/requests?auto_plan=true", req_payload)
    request_id = created["request_id"]
    print(f"[5/5] Created transfer request {request_id} (priority={args.priority}, max_parallelism={args.max_parallelism}).")
    print(f"      Watch live at: {args.control_url}/routes")

    t0 = time.monotonic()
    deadline = t0 + args.ttl_minutes * 60 + 60
    last_line = ""
    while time.monotonic() < deadline:
        plans = client.request("GET", f"/api/transfers/requests/{request_id}/plans?limit=5")
        if plans:
            plan = plans[0]
            plan_id = plan["plan_id"]
            chunks = client.request("GET", f"/api/transfers/plans/{plan_id}/chunks")
            by_prov: dict[str, list[int]] = {}
            done_bytes = 0
            for c in chunks:
                pid = c.get("provider_id", "?")
                by_prov.setdefault(pid, [0, 0])
                by_prov[pid][1] += 1
                if c.get("status") == "completed":
                    by_prov[pid][0] += 1
                done_bytes += int(c.get("bytes_completed") or 0)
            elapsed = max(time.monotonic() - t0, 0.1)
            pct = min(100.0, done_bytes * 100.0 / max(size_bytes, 1))
            mib_per_second = (done_bytes / (1024**2)) / elapsed
            summary = " | ".join(f"{k}:{v[0]}/{v[1]}" for k, v in sorted(by_prov.items()))
            line = f"[{elapsed:6.1f}s] plan={plan_id} status={plan['status']} {pct:5.1f}% ({mib_per_second:5.2f} MiB/s) :: {summary}"
            if line != last_line:
                print(line)
                last_line = line
            if plan["status"] == "completed":
                reports = client.request("GET", f"/api/transfers/plans/{plan_id}/reports")
                report = next((item for item in reports if item.get("participant_id") == args.consumer_id and item.get("success")), None)
                metadata = json.loads(report.get("metadata_json") or "{}") if report else {}
                senders = set((metadata.get("providers_used") or {}).values())
                if (not report or report.get("bytes_transferred") != size_bytes
                        or metadata.get("full_hash_verified") is not True or metadata.get("actual_hash") != content_hash
                        or len(senders) < args.min_providers):
                    print(f"ERROR: {plan_id} lacks a matching full-file SHA-256 report or the required source count ({len(senders)}/{args.min_providers}).", file=sys.stderr)
                    return 2
                print(f"FINAL STATUS: completed in {elapsed:.2f}s (MiB/s={mib_per_second:.2f}, Providers={len(senders)}, chunks={len(chunks)}, {content_hash})")
                return 0
            if plan["status"] in {"failed", "cancelled", "expired"}:
                print(f"\nFINAL STATUS: {plan['status']} in {elapsed:.2f}s (avg {mib_per_second:.2f} MiB/s, providers={len(by_prov)}, chunks={len(chunks)})")
                return 2
        time.sleep(3)
    print(f"ERROR: request {request_id} did not finish within the benchmark window.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
