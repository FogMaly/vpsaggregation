#!/usr/bin/env python3
"""Create one fresh, offline, identity-bound transfer plan for the lab."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from app.agent.transfer_auth import issue_transfer_token


SENTINEL = b"VPSAGG-WIREGUARD-E2E-PLAINTEXT-SENTINEL"


def _payload(size: int) -> bytes:
    if size < len(SENTINEL):
        raise ValueError("payload is smaller than the sentinel")
    # Put a known plaintext marker in every MiB. The resumed run deliberately
    # skips at least one completed chunk, so one marker at byte zero would not
    # prove that the packets captured during the second run hide its plaintext.
    value = bytearray(os.urandom(size))
    for offset in range(0, size - len(SENTINEL) + 1, 1024 * 1024):
        value[offset : offset + len(SENTINEL)] = SENTINEL
    return bytes(value)


def _write_private(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider-address", required=True)
    parser.add_argument("--provider-peer-id", required=True)
    parser.add_argument("--consumer-peer-id", required=True)
    parser.add_argument("--node-token-file", type=Path, required=True)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--size", type=int, default=8 * 1024 * 1024 + 137)
    parser.add_argument("--chunk-count", type=int, default=4)
    args = parser.parse_args()

    if not 3 <= args.chunk_count <= 32:
        raise ValueError("chunk-count must be between 3 and 32")

    data = _payload(args.size)
    digest = hashlib.sha256(data).hexdigest()
    content_hash = f"sha256:{digest}"
    node_token = args.node_token_file.read_text(encoding="utf-8").strip()
    provider_id = "provider-lab"
    consumer_id = "consumer-lab"
    plan_id = "wireguard-e2e-plan"
    token = issue_transfer_token(
        node_token,
        provider_id=provider_id,
        consumer_id=consumer_id,
        content_hash=content_hash,
        plan_id=plan_id,
        overlay_provider="headscale",
        provider_peer_id=args.provider_peer_id,
        consumer_peer_id=args.consumer_peer_id,
        ttl_seconds=60,
        range_start=0,
        range_length=len(data),
    )
    endpoint = (
        f"http://{args.provider_address}:18080/agent/files/{content_hash}"
    )
    candidate = {
        "url": endpoint,
        "path_type": "overlay",
        "transport_mode": "tailscale_localapi",
        "transport_security": "wireguard",
        "overlay_provider": "headscale",
        "expected_provider_peer_id": args.provider_peer_id,
        "expected_consumer_peer_id": args.consumer_peer_id,
        "expected_address": args.provider_address,
    }
    chunk_size = (len(data) + args.chunk_count - 1) // args.chunk_count
    chunks = []
    for ordinal, offset in enumerate(range(0, len(data), chunk_size)):
        payload = data[offset : offset + chunk_size]
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": len(payload),
                "provider_id": provider_id,
                "alternate_provider_ids": [],
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    if len(chunks) < 3:
        raise ValueError("plan generation produced fewer than three chunks")

    plan = {
        "plan_id": plan_id,
        "consumer_id": consumer_id,
        "content_hash": content_hash,
        "strategy": "single_provider_range",
        "selected_providers_json": json.dumps(
            [
                {
                    "provider_id": provider_id,
                    "endpoint": endpoint,
                    "endpoint_candidates": [candidate],
                }
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        ),
        "chunks_json": json.dumps(
            chunks,
            ensure_ascii=True,
            separators=(",", ":"),
        ),
        "auth_tokens_json": json.dumps(
            {provider_id: {"token": token}},
            ensure_ascii=True,
            separators=(",", ":"),
        ),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": 1,
    }
    _write_private(args.payload, data)
    _write_private(
        args.plan,
        json.dumps(
            plan,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8"),
    )
    _write_private(
        args.metadata,
        json.dumps(
            {
                "content_hash": content_hash,
                "payload_sha256": digest,
                "payload_size": len(data),
                "chunk_count": len(chunks),
                "chunk_lengths": [chunk["length"] for chunk in chunks],
                "sentinel": SENTINEL.decode("ascii"),
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
