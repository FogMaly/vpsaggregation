#!/usr/bin/env python3
"""Refresh only the short-lived capability of an existing lab plan."""
from __future__ import annotations

import argparse
import base64
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.agent.transfer_auth import issue_transfer_token


def _json_field(plan: dict[str, Any], name: str, expected: type) -> Any:
    value = plan.get(name)
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, expected):
        raise ValueError(f"plan {name} is invalid")
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _claims(token: str) -> dict[str, Any]:
    encoded = token.split(".", 1)[0]
    raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("refreshed token payload is invalid")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--node-token-file", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    args = parser.parse_args()

    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        raise ValueError("plan is invalid")
    providers = _json_field(plan, "selected_providers_json", list)
    if len(providers) != 1 or not isinstance(providers[0], dict):
        raise ValueError("lab plan must have one Provider")
    candidates = providers[0].get("endpoint_candidates")
    if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
        raise ValueError("lab plan must have one endpoint candidate")
    candidate = candidates[0]
    node_token = args.node_token_file.read_text(encoding="utf-8").strip()
    token = issue_transfer_token(
        node_token,
        provider_id=str(providers[0]["provider_id"]),
        consumer_id=str(plan["consumer_id"]),
        content_hash=str(plan["content_hash"]),
        plan_id=str(plan["plan_id"]),
        overlay_provider=str(candidate["overlay_provider"]),
        provider_peer_id=str(candidate["expected_provider_peer_id"]),
        consumer_peer_id=str(candidate["expected_consumer_peer_id"]),
        ttl_seconds=60,
        range_start=int(plan.get("requested_offset") or 0),
        range_length=int(plan["requested_length"]),
    )
    plan["auth_tokens_json"] = json.dumps(
        {str(providers[0]["provider_id"]): {"token": token}},
        ensure_ascii=True,
        separators=(",", ":"),
    )
    _atomic_json(args.plan, plan)
    claims = _claims(token)
    _atomic_json(
        args.metadata,
        {
            "issued_at": claims["iat"],
            "expires_at": claims["exp"],
            "ttl_seconds": claims["exp"] - claims["iat"],
            "plan_id": claims["plan_id"],
            "provider_peer_id": claims["provider_peer_id"],
            "consumer_peer_id": claims["consumer_peer_id"],
            "range_start": claims["range_start"],
            "range_length": claims["range_length"],
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
