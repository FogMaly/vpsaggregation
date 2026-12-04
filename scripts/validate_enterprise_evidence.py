#!/usr/bin/env python3
"""Fail-closed verifier for real enterprise network acceptance evidence."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


PROFILE_TARGETS = {
    "S": {"registered_nodes": 100, "simultaneously_reconnecting": 80},
    "M": {"registered_nodes": 1_000, "simultaneously_reconnecting": 700},
    "L": {"registered_nodes": 10_000, "simultaneously_reconnecting": 3_000},
}
REQUIRED_ARTIFACT_KINDS = frozenset(
    {
        "api_failover",
        "postgres_pitr",
        "headscale_restore",
        "relay_failover",
        "site_failover",
        "policy_propagation",
        "reconnect_storm",
        "database_growth",
        "cost_report",
    }
)
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
SENSITIVE_COMMAND = re.compile(
    r"(?:authorization|password|private[-_]?key|secret|token)\s*(?:=|:)",
    re.IGNORECASE,
)


class EvidenceError(ValueError):
    pass


def _mapping(value: Any, field: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(f"{field} must be an object")
        return {}
    return value


def _list(value: Any, field: str, errors: list[str]) -> list[Any]:
    if not isinstance(value, list):
        errors.append(f"{field} must be an array")
        return []
    return value


def _number(
    value: Any,
    field: str,
    errors: list[str],
    *,
    minimum: float = 0,
) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{field} must be a number")
        return None
    result = float(value)
    if result < minimum:
        errors.append(f"{field} must be at least {minimum:g}")
        return None
    return result


def _identifier(value: Any, field: str, errors: list[str]) -> str | None:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        errors.append(f"{field} must be a bounded identifier")
        return None
    return value


def _timestamp(value: Any, field: str, errors: list[str]) -> datetime | None:
    if not isinstance(value, str):
        errors.append(f"{field} must be an ISO-8601 timestamp")
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{field} must be an ISO-8601 timestamp")
        return None
    if parsed.tzinfo is None:
        errors.append(f"{field} must include a timezone")
        return None
    return parsed.astimezone(timezone.utc)


def canonical_payload(bundle: dict[str, Any]) -> bytes:
    unsigned = {key: value for key, value in bundle.items() if key != "signature"}
    return json.dumps(
        unsigned,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _verify_signature(
    bundle: dict[str, Any],
    public_key_path: Path | None,
    errors: list[str],
) -> None:
    signature = _mapping(bundle.get("signature"), "signature", errors)
    if signature.get("algorithm") != "ed25519":
        errors.append("signature.algorithm must be ed25519")
    _identifier(signature.get("key_id"), "signature.key_id", errors)
    encoded = signature.get("value")
    if not isinstance(encoded, str):
        errors.append("signature.value must be base64")
        return
    try:
        raw_signature = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        errors.append("signature.value must be valid base64")
        return
    if len(raw_signature) != 64:
        errors.append("signature.value must contain an Ed25519 signature")
        return
    if public_key_path is None:
        errors.append("a public key is required for real evidence")
        return
    try:
        key = serialization.load_pem_public_key(public_key_path.read_bytes())
    except (OSError, ValueError, TypeError):
        errors.append("public key could not be loaded")
        return
    if not isinstance(key, Ed25519PublicKey):
        errors.append("public key must be Ed25519")
        return
    try:
        key.verify(raw_signature, canonical_payload(bundle))
    except InvalidSignature:
        errors.append("evidence signature is invalid")


def _verify_artifacts(
    bundle_root: Path,
    artifacts: list[Any],
    started_at: datetime | None,
    finished_at: datetime | None,
    errors: list[str],
) -> None:
    observed_kinds: set[str] = set()
    observed_paths: set[str] = set()
    root = bundle_root.resolve()
    for index, raw in enumerate(artifacts):
        field = f"artifacts[{index}]"
        item = _mapping(raw, field, errors)
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in REQUIRED_ARTIFACT_KINDS:
            errors.append(f"{field}.kind is unsupported")
        else:
            observed_kinds.add(kind)
        _identifier(item.get("source_host"), f"{field}.source_host", errors)
        captured_at = _timestamp(item.get("captured_at"), f"{field}.captured_at", errors)
        if started_at and captured_at and captured_at < started_at:
            errors.append(f"{field}.captured_at predates the run")
        if finished_at and captured_at and captured_at > finished_at:
            errors.append(f"{field}.captured_at is after the run")
        command = item.get("command")
        if not isinstance(command, str) or not 1 <= len(command) <= 2_000:
            errors.append(f"{field}.command must be bounded text")
        elif SENSITIVE_COMMAND.search(command):
            errors.append(f"{field}.command appears to contain credentials")

        relative = item.get("path")
        expected_hash = item.get("sha256")
        if not isinstance(relative, str) or not relative or len(relative) > 512:
            errors.append(f"{field}.path is invalid")
            continue
        if relative in observed_paths:
            errors.append(f"{field}.path is duplicated")
        observed_paths.add(relative)
        if not isinstance(expected_hash, str) or not SHA256.fullmatch(expected_hash):
            errors.append(f"{field}.sha256 is invalid")
            continue
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            errors.append(f"{field}.path escapes the evidence bundle")
            continue
        if candidate.is_symlink() or not candidate.is_file():
            errors.append(f"{field}.path is not a regular evidence file")
            continue
        digest = hashlib.sha256()
        with candidate.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected_hash:
            errors.append(f"{field}.sha256 does not match the file")
    missing = REQUIRED_ARTIFACT_KINDS - observed_kinds
    if missing:
        errors.append(f"required artifact kinds are missing: {','.join(sorted(missing))}")


def validate_bundle(
    bundle: dict[str, Any],
    *,
    bundle_root: Path,
    public_key_path: Path | None,
) -> list[str]:
    errors: list[str] = []
    if bundle.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if bundle.get("evidence_mode") != "real":
        errors.append("evidence_mode must be real; templates and simulations cannot pass")
    _identifier(bundle.get("run_id"), "run_id", errors)

    environment = _mapping(bundle.get("environment"), "environment", errors)
    _identifier(environment.get("name"), "environment.name", errors)
    _identifier(environment.get("infrastructure_id"), "environment.infrastructure_id", errors)
    if environment.get("disposable") is not True:
        errors.append("environment.disposable must be true")
    started_at = _timestamp(environment.get("started_at"), "environment.started_at", errors)
    finished_at = _timestamp(environment.get("finished_at"), "environment.finished_at", errors)
    if started_at and finished_at and finished_at <= started_at:
        errors.append("environment.finished_at must be after started_at")

    operators = _mapping(bundle.get("operators"), "operators", errors)
    executor = _identifier(operators.get("executor"), "operators.executor", errors)
    approver = _identifier(operators.get("approver"), "operators.approver", errors)
    if executor and approver and executor == approver:
        errors.append("executor and approver must be different principals")

    sites = _list(bundle.get("sites"), "sites", errors)
    site_ids: set[str] = set()
    site_domains: set[str] = set()
    for index, raw in enumerate(sites):
        item = _mapping(raw, f"sites[{index}]", errors)
        site_id = _identifier(item.get("site_id"), f"sites[{index}].site_id", errors)
        domain = _identifier(
            item.get("failure_domain"), f"sites[{index}].failure_domain", errors
        )
        gateways = _list(item.get("gateway_ids"), f"sites[{index}].gateway_ids", errors)
        if site_id:
            site_ids.add(site_id)
        if domain:
            site_domains.add(domain)
        if len(set(gateways)) < 2 or any(
            not isinstance(value, str) or not IDENTIFIER.fullmatch(value)
            for value in gateways
        ):
            errors.append(f"sites[{index}] must contain two distinct gateway IDs")
    if len(site_ids) < 2 or len(site_domains) < 2:
        errors.append("real acceptance requires two sites in distinct failure domains")

    relays = _list(bundle.get("relays"), "relays", errors)
    relay_ids: set[str] = set()
    relay_domains: set[str] = set()
    relays_by_region: dict[str, int] = {}
    for index, raw in enumerate(relays):
        item = _mapping(raw, f"relays[{index}]", errors)
        relay_id = _identifier(item.get("relay_id"), f"relays[{index}].relay_id", errors)
        region = _identifier(item.get("region"), f"relays[{index}].region", errors)
        domain = _identifier(
            item.get("failure_domain"), f"relays[{index}].failure_domain", errors
        )
        if relay_id:
            relay_ids.add(relay_id)
        if domain:
            relay_domains.add(domain)
        if region:
            relays_by_region[region] = relays_by_region.get(region, 0) + 1
    if len(relay_ids) < 6 or len(relay_domains) < 6:
        errors.append("real acceptance requires six relays in distinct failure domains")
    if len(relays_by_region) < 3 or any(count < 2 for count in relays_by_region.values()):
        errors.append("real acceptance requires at least three relay regions with two relays each")

    recovery = _mapping(bundle.get("recovery"), "recovery", errors)
    for name, max_rto, max_rpo in (("api", 300, 60), ("headscale", 900, 300)):
        item = _mapping(recovery.get(name), f"recovery.{name}", errors)
        rto = _number(item.get("rto_seconds"), f"recovery.{name}.rto_seconds", errors)
        rpo = _number(item.get("rpo_seconds"), f"recovery.{name}.rpo_seconds", errors)
        if rto is not None and rto > max_rto:
            errors.append(f"recovery.{name}.rto_seconds exceeds {max_rto}")
        if rpo is not None and rpo > max_rpo:
            errors.append(f"recovery.{name}.rpo_seconds exceeds {max_rpo}")
        _identifier(item.get("restored_revision"), f"recovery.{name}.restored_revision", errors)
    postgres = _mapping(recovery.get("postgres_pitr"), "recovery.postgres_pitr", errors)
    _identifier(postgres.get("backup_id"), "recovery.postgres_pitr.backup_id", errors)
    wal_end_lsn = postgres.get("wal_end_lsn")
    if not isinstance(wal_end_lsn, str) or not re.fullmatch(
        r"[0-9A-F]+/[0-9A-F]+", wal_end_lsn
    ):
        errors.append("recovery.postgres_pitr.wal_end_lsn must be a PostgreSQL LSN")
    target_time = _timestamp(
        postgres.get("target_time"), "recovery.postgres_pitr.target_time", errors
    )
    restored_time = _timestamp(
        postgres.get("restored_time"), "recovery.postgres_pitr.restored_time", errors
    )
    if target_time and restored_time:
        lag = abs((restored_time - target_time).total_seconds())
        if lag > 60:
            errors.append("PostgreSQL PITR restored time is more than 60 seconds from target")

    capacity = _mapping(bundle.get("capacity"), "capacity", errors)
    profiles = _list(capacity.get("profiles"), "capacity.profiles", errors)
    seen_profiles: set[str] = set()
    for index, raw in enumerate(profiles):
        item = _mapping(raw, f"capacity.profiles[{index}]", errors)
        profile = item.get("profile")
        if profile not in PROFILE_TARGETS:
            errors.append(f"capacity.profiles[{index}].profile is invalid")
            continue
        if profile in seen_profiles:
            errors.append(f"capacity profile {profile} is duplicated")
        seen_profiles.add(profile)
        targets = PROFILE_TARGETS[profile]
        for metric, minimum in targets.items():
            value = _number(
                item.get(metric), f"capacity.profiles[{index}].{metric}", errors
            )
            if value is not None and value < minimum:
                errors.append(f"capacity profile {profile} {metric} is below {minimum}")
        p95 = _number(item.get("api_p95_ms"), f"capacity.profiles[{index}].api_p95_ms", errors)
        p99 = _number(item.get("api_p99_ms"), f"capacity.profiles[{index}].api_p99_ms", errors)
        if p95 is not None and p99 is not None and p99 < p95:
            errors.append(f"capacity profile {profile} p99 is below p95")
        for metric in (
            "policy_propagation_p99_seconds",
            "relay_throughput_mbps",
            "database_growth_bytes",
            "estimated_monthly_cost_usd",
        ):
            _number(item.get(metric), f"capacity.profiles[{index}].{metric}", errors)
    if seen_profiles != set(PROFILE_TARGETS):
        errors.append("capacity evidence must contain S, M, and L profiles")

    network = _mapping(bundle.get("network"), "network", errors)
    switches = _number(network.get("path_switch_count"), "network.path_switch_count", errors)
    if switches is not None and switches < 2:
        errors.append("network.path_switch_count must prove at least two path changes")
    for metric in ("relay_failover_seconds", "site_failover_seconds"):
        _number(network.get(metric), f"network.{metric}", errors)

    artifacts = _list(bundle.get("artifacts"), "artifacts", errors)
    _verify_artifacts(bundle_root, artifacts, started_at, finished_at, errors)
    _verify_signature(bundle, public_key_path, errors)
    return sorted(set(errors))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="signed evidence manifest JSON")
    parser.add_argument("--public-key", required=True, type=Path, help="Ed25519 public key PEM")
    parser.add_argument("--json", action="store_true", help="emit a machine-readable verdict")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.bundle.is_symlink() or not args.bundle.is_file():
            raise EvidenceError("bundle must be a regular JSON file")
        if args.bundle.stat().st_size > 4 * 1024 * 1024:
            raise EvidenceError("bundle exceeds 4 MiB")
        bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
        if not isinstance(bundle, dict):
            raise EvidenceError("bundle root must be an object")
        errors = validate_bundle(
            bundle,
            bundle_root=args.bundle.parent,
            public_key_path=args.public_key,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        errors = [str(exc)]
    verdict = {
        "accepted": not errors,
        "evidence_mode": bundle.get("evidence_mode") if "bundle" in locals() else None,
        "run_id": bundle.get("run_id") if "bundle" in locals() else None,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    elif errors:
        print("enterprise evidence rejected", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
    else:
        print(f"enterprise evidence accepted: {verdict['run_id']}")
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
