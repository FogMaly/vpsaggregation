#!/usr/bin/env python3
"""Import per-node tokens from a live legacy VPSAggregation control plane.

The command is a rollback-only dry-run unless ``--apply`` is supplied.  It
never prints node tokens and intentionally does not copy source heartbeat or
health state: only a heartbeat received by this destination proves cutover.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.auth import configured_admin_api_keys
from app.core.db import async_session_factory, engine, prepare_database
from app.core.node_credentials import NodeCredentialManager
from app.repositories.node_repo import NodeRepository
from app.services.live_control_import_service import match_live_nodes, validate_source_tokens


def validate_source_url(raw: str) -> str:
    value = raw.strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("source URL must use HTTPS")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("source URL must not contain credentials, query, or fragment")
    if parsed.hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("source URL must not be a loopback address")
    return value


def fetch_nodes(source_url: str, api_key: str) -> list[dict[str, Any]]:
    request = urllib.request.Request(
        f"{source_url}/nodes/",
        headers={"Accept": "application/json", "X-API-Key": api_key},
    )
    try:
        with urllib.request.urlopen(
            request, timeout=20, context=ssl.create_default_context()
        ) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"source control plane returned HTTP {exc.code}") from None
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return payload["items"]
    raise ValueError("source node response is not a list")


async def import_tokens(source_nodes: list[dict[str, Any]], *, apply: bool) -> dict[str, Any]:
    await prepare_database()
    async with async_session_factory() as session:
        repository = NodeRepository(session)
        targets = await repository.list(limit=10_000)
        result = match_live_nodes(source_nodes, targets)
        validate_source_tokens(result.matches)
        credential_manager = NodeCredentialManager()

        target_ids = {match.target.node_id for match in result.matches}
        source_hashes = {
            credential_manager.token_hash(str(match.source["access_token"]).strip())
            for match in result.matches
        }
        untouched_hashes = {
            node.access_token_hash for node in targets
            if node.node_id not in target_ids and node.access_token_hash
        }
        if source_hashes & untouched_hashes:
            raise ValueError("a source token conflicts with an unmatched destination node")

        changed = []
        unchanged = []
        for match in result.matches:
            token = str(match.source["access_token"]).strip()
            record = {
                "source_node_id": str(match.source.get("node_id") or ""),
                "target_node_id": match.target.node_id,
                "name": match.target.name,
                "strategy": match.strategy,
            }
            protected = credential_manager.protect_legacy(token)
            if match.target.access_token_hash == protected.token_hash:
                unchanged.append(record)
                continue
            match.target.access_token_hash = protected.token_hash
            match.target.access_token_prefix = protected.token_prefix
            match.target.access_token_version = 0
            match.target.access_token_revoked_at = None
            match.target.access_token_legacy_ciphertext = protected.legacy_ciphertext
            changed.append(record)

        report = {
            "mode": "apply" if apply else "dry-run",
            "source_count": len(source_nodes),
            "target_count": len(targets),
            "matched_count": len(result.matches),
            "changed_count": len(changed),
            "unchanged_count": len(unchanged),
            "unmatched_source": [
                {
                    "node_id": str(node.get("node_id") or ""),
                    "name": str(node.get("name") or ""),
                    "ip_address": str(node.get("ip_address") or ""),
                }
                for node in result.unmatched_source
            ],
            "changes": changed,
        }
        if apply:
            await session.commit()
        else:
            await session.rollback()
        return report


async def run() -> int:
    parser = argparse.ArgumentParser(description="Safely import live node identity tokens")
    parser.add_argument("--source-url", required=True, help="Legacy API base, e.g. https://host/api")
    parser.add_argument("--api-key", help=argparse.SUPPRESS)
    parser.add_argument("--apply", action="store_true", help="Commit token updates; default is rollback")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()

    source_url = validate_source_url(args.source_url)
    configured = sorted(configured_admin_api_keys())
    api_key = (args.api_key or (configured[0] if configured else "")).strip()
    if not api_key:
        parser.error("no source API key is configured")

    source_nodes = await asyncio.to_thread(fetch_nodes, source_url, api_key)
    report = await import_tokens(source_nodes, apply=args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    await engine.dispose()
    return 0 if report["matched_count"] == report["source_count"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
