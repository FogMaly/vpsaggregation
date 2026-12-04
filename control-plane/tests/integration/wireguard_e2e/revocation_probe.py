#!/usr/bin/env python3
"""Attempt HEAD and GET with a still-live capability after identity revoke."""
from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path
from typing import Any

from app.agent import consumer_downloader as consumer


SENTINEL = b"VPSAGG-WIREGUARD-E2E-PLAINTEXT-SENTINEL"


def _token_claims(token: str) -> dict[str, Any]:
    encoded = token.split(".", 1)[0]
    payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    value = json.loads(payload.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("transfer token payload is invalid")
    return value


def _attempt(
    method: str,
    candidate: consumer.EndpointCandidate,
    token: str,
    *,
    plan_id: str,
    consumer_id: str,
) -> dict[str, Any]:
    started_at = int(time.time())
    response = None
    try:
        response = consumer._open_candidate_request(
            candidate,
            method=method,
            headers=consumer._request_headers(
                token=None,
                plan_id=plan_id,
                consumer_id=consumer_id,
            ),
            token=token,
            timeout=5,
        )
        status = response.status
        body = response.read(64 * 1024 + 1) if method == "GET" else b""
        authorized = status in {200, 206}
        return {
            "method": method,
            "result": "response",
            "status": status,
            "authorized_file_status": authorized,
            "response_body_bytes": len(body),
            "file_body_bytes": len(body) if authorized else 0,
            "plaintext_sentinel_matches": body.count(SENTINEL),
            "started_at": started_at,
            "finished_at": int(time.time()),
        }
    except Exception as exc:
        return {
            "method": method,
            "result": "transport_rejected",
            "error_code": consumer._exception_code(exc),
            "authorized_file_status": False,
            "response_body_bytes": 0,
            "file_body_bytes": 0,
            "plaintext_sentinel_matches": 0,
            "started_at": started_at,
            "finished_at": int(time.time()),
        }
    finally:
        if response is not None:
            response.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    args = parser.parse_args()
    plan = consumer.load_plan(args.plan)
    providers = consumer._providers(plan)
    if len(providers) != 1:
        raise ValueError("revocation probe requires one Provider")
    provider = next(iter(providers.values()))
    if len(provider.endpoint_candidates) != 1:
        raise ValueError("revocation probe requires one endpoint")
    token = consumer.token_for_provider(plan, provider.provider_id)
    if token is None:
        raise ValueError("revocation probe plan has no token")
    claims = _token_claims(token)
    before = int(time.time())
    attempts = [
        _attempt(
            method,
            provider.endpoint_candidates[0],
            token,
            plan_id=str(plan["plan_id"]),
            consumer_id=str(plan["consumer_id"]),
        )
        for method in ("HEAD", "GET")
    ]
    after = int(time.time())
    result = {
        "token_issued_at": claims["iat"],
        "token_expires_at": claims["exp"],
        "probe_started_at": before,
        "probe_finished_at": after,
        "token_valid_for_entire_probe": before < claims["exp"] and after < claims["exp"],
        "attempts": attempts,
    }
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":"), sort_keys=True))
    if not result["token_valid_for_entire_probe"]:
        return 2
    return 0 if all(not item["authorized_file_status"] for item in attempts) else 3


if __name__ == "__main__":
    raise SystemExit(main())
