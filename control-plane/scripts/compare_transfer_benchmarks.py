#!/usr/bin/env python3
"""Compare one-thread and multi-thread VPSAggregation transfer reports."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


MAX_REPORT_BYTES = 8 * 1024 * 1024


def _load(path: Path) -> dict[str, Any]:
    if path.stat().st_size > MAX_REPORT_BYTES:
        raise ValueError(f"report is too large: {path}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"report root must be an object: {path}")
    return value


def _metadata(report: dict[str, Any]) -> dict[str, Any]:
    value = report.get("metadata_json")
    if value is None:
        return report
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_REPORT_BYTES:
        raise ValueError("metadata_json is invalid")
    decoded = json.loads(value)
    if not isinstance(decoded, dict):
        raise ValueError("metadata_json root must be an object")
    return decoded


def _number(report: dict[str, Any], name: str) -> float:
    value = report.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{name} is missing or invalid")
    return float(value)


def _wireguard_evidence(metadata: dict[str, Any]) -> dict[str, Any]:
    endpoints = metadata.get("endpoints_used")
    if not isinstance(endpoints, dict) or not endpoints:
        return {"verified": False, "reason": "endpoint evidence is absent"}
    observations = []
    for value in endpoints.values():
        if not isinstance(value, dict):
            return {"verified": False, "reason": "endpoint evidence is malformed"}
        observations.append(
            {
                "transport_mode": value.get("transport_mode"),
                "overlay_provider": value.get("overlay_provider"),
                "identity_verification": value.get("identity_verification"),
                "path_type": value.get("path_type"),
                "expected_provider_peer_id": value.get("expected_provider_peer_id"),
                "observed_provider_peer_id": value.get("observed_provider_peer_id"),
                "expected_consumer_peer_id": value.get("expected_consumer_peer_id"),
                "observed_consumer_peer_id": value.get("observed_consumer_peer_id"),
                "expected_address": value.get("expected_address"),
                "observed_address": value.get("observed_address"),
            }
        )
    verified = all(
        item.get("transport_mode") == "tailscale_localapi"
        and item.get("overlay_provider") == "headscale"
        and item.get("identity_verification") == "pre_and_post_dial"
        and item.get("path_type") == "overlay"
        and item.get("expected_provider_peer_id")
        == item.get("observed_provider_peer_id")
        and item.get("expected_consumer_peer_id")
        == item.get("observed_consumer_peer_id")
        and item.get("expected_address") == item.get("observed_address")
        for item in observations
    )
    return {
        "verified": verified,
        "reason": None if verified else "not every used endpoint has LocalAPI WireGuard identity evidence",
        "observation_count": len(observations),
    }


def _summary(report: dict[str, Any], label: str) -> dict[str, Any]:
    metadata = _metadata(report)
    success = report.get("success") is True
    content_hash = metadata.get("content_hash") or report.get("content_hash")
    actual_hash = metadata.get("actual_hash") or report.get("actual_hash")
    full_hash = metadata.get("full_hash_verified", report.get("full_hash_verified")) is True
    return {
        "label": label,
        "success": success,
        "bytes_transferred": int(_number(report, "bytes_transferred")),
        "duration_ms": int(_number(report, "duration_ms")),
        "avg_mbps": _number(report, "avg_mbps"),
        "content_hash": content_hash,
        "actual_hash": actual_hash,
        "full_hash_verified": full_hash,
        "resumed_chunk_count": int(metadata.get("resumed_chunk_count") or 0),
        "wireguard": _wireguard_evidence(metadata),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare accepted single- and multi-thread reports")
    parser.add_argument("--single", type=Path, required=True)
    parser.add_argument("--multi", type=Path, required=True)
    args = parser.parse_args()
    try:
        single = _summary(_load(args.single), "single")
        multi = _summary(_load(args.multi), "multi")
        same_object = (
            single["bytes_transferred"] == multi["bytes_transferred"]
            and isinstance(single["content_hash"], str)
            and single["content_hash"] == multi["content_hash"]
            and single["actual_hash"] == single["content_hash"]
            and multi["actual_hash"] == multi["content_hash"]
        )
        accepted = bool(
            single["success"]
            and multi["success"]
            and single["full_hash_verified"]
            and multi["full_hash_verified"]
            and single["wireguard"]["verified"]
            and multi["wireguard"]["verified"]
            and same_object
            and single["avg_mbps"] > 0
        )
        result = {
            "schema_version": 1,
            "accepted": accepted,
            "same_verified_object": same_object,
            "single": single,
            "multi": multi,
            "speedup": (
                round(multi["avg_mbps"] / single["avg_mbps"], 4)
                if single["avg_mbps"] > 0
                else None
            ),
            "qos_guarantee": False,
            "qos_note": "This comparison is measured evidence, not a guarantee against upstream shaping.",
        }
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"accepted": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
