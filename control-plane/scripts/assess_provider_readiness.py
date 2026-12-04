#!/usr/bin/env python3
"""Read-only Provider/Consumer readiness and bottleneck assessment.

The command deliberately emits only bounded, non-secret aggregates.  It never
prints addresses, endpoint URLs, credentials, free-form metadata, or database
errors.  The assessment is evidence, not a bandwidth or availability promise.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession


CONTROL_PLANE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL_PLANE_ROOT))

from app.agent.data_endpoint_policy import (  # noqa: E402
    is_overlay_address,
    is_safe_data_endpoint,
)
from app.core.config import settings  # noqa: E402
from app.core.db import async_session_factory, engine  # noqa: E402
from app.models.data_plane import NodeDataPlaneStatusORM  # noqa: E402
from app.models.file import FileManifestORM, ProviderInventoryORM  # noqa: E402
from app.models.network import NetworkIdentityORM, NetworkLinkORM  # noqa: E402
from app.models.network_probe import NetworkProbeSampleORM  # noqa: E402
from app.models.node import NodeORM  # noqa: E402
from app.models.resource_pool import (  # noqa: E402
    NodeCapabilityORM,
    ResourcePoolMemberORM,
    ResourcePoolORM,
)
from app.repositories.data_plane_status_repo import (  # noqa: E402
    DataPlaneStatusRepository,
)
from app.repositories.transfer_repo import TransferReportRepository  # noqa: E402
from app.services.data_plane_status_service import DataPlaneStatusService  # noqa: E402


SCHEMA_VERSION = "provider-readiness/v1"
MIB = 1024 * 1024
MAX_METADATA_BYTES = 4 * MIB
MAX_IDENTITIES = 64
MAX_INVENTORIES = 1000
MAX_CAPABILITIES = 128
MAX_WATCH_SECONDS = 3600.0
MAX_WATCH_COUNT = 360
_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,63}$")
_PEER_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_KNOWN_TRANSPORTS = ("tailscale_localapi", "https", "unknown")


@dataclass(frozen=True)
class AssessmentPolicy:
    heartbeat_max_age_seconds: int
    data_plane_max_age_seconds: int
    identity_max_age_seconds: int
    network_max_age_seconds: int
    report_max_age_seconds: int
    disk_block_pct: float = 90.0
    failure_rate_threshold: float = 0.25
    # Keep the operational readiness verdict aligned with the scheduler's
    # primary-provider promotion gate.  Smaller samples remain useful as
    # diagnostics, but they cannot make a Provider primary-eligible.
    min_goodput_bytes: int = 32 * MIB
    min_goodput_duration_ms: int = 1000


@dataclass(frozen=True)
class InventoryRecord:
    inventory: object
    trust_domain: str


@dataclass(frozen=True)
class DatabaseSnapshot:
    provider_id: str
    consumer_id: str
    observed_at: datetime
    nodes: dict[str, object]
    identities: dict[str, tuple[object, ...]]
    data_planes: dict[str, object]
    inventories: tuple[InventoryRecord, ...]
    inventory_total_count: int
    capabilities: tuple[object, ...]
    storage_authorized: bool
    link: object | None
    probe: object | None
    reports: tuple[tuple[object, object], ...]


def default_policy() -> AssessmentPolicy:
    heartbeat_age = max(int(settings.heartbeat.timeout_seconds), 1)
    data_plane_age = max(int(settings.data_plane.stale_after_seconds), 1)
    return AssessmentPolicy(
        heartbeat_max_age_seconds=heartbeat_age,
        data_plane_max_age_seconds=data_plane_age,
        # Identity reconciliation normally runs more frequently than either
        # heartbeat deadline.  This derived bound tolerates one delayed cycle
        # without treating a durable binding as fresh forever.
        identity_max_age_seconds=max(heartbeat_age, data_plane_age * 2),
        network_max_age_seconds=max(
            int(settings.transfer.link_observation_max_age_seconds), 1
        ),
        # The scheduler may retain a longer history for rate modelling, while
        # primary eligibility deliberately requires evidence from the same
        # short freshness window as the current Consumer path observation.
        report_max_age_seconds=max(
            int(settings.transfer.link_observation_max_age_seconds), 1
        ),
        failure_rate_threshold=float(
            settings.transfer.link_failure_rate_threshold
        ),
    )


def _utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _timestamp(value: datetime | None) -> str | None:
    normalized = _utc_naive(value)
    if normalized is None:
        return None
    return normalized.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _age_seconds(now: datetime, value: datetime | None) -> float | None:
    observed = _utc_naive(value)
    if observed is None:
        return None
    return round(max((_utc_naive(now) - observed).total_seconds(), 0.0), 3)


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _bounded_object(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_METADATA_BYTES:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _bounded_list(raw: object) -> list[Any]:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_METADATA_BYTES:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError, RecursionError):
        return []
    return value if isinstance(value, list) else []


def _identity_trust_domain(identity: object) -> str:
    metadata = _bounded_object(getattr(identity, "metadata_json", None))
    value = metadata.get("trust_domain", "default")
    if not isinstance(value, str):
        return "invalid"
    normalized = value.strip().lower()
    if not normalized or len(normalized) > 253:
        return "invalid"
    return normalized


def _valid_overlay_address_count(identity: object) -> int:
    raw = _bounded_list(getattr(identity, "addresses_json", None))
    seen: set[str] = set()
    for value in raw[:16]:
        if not isinstance(value, str) or not is_overlay_address(value):
            continue
        seen.add(value)
    return len(seen)


def _live_identities(rows: Iterable[object], now: datetime) -> dict[str, list[object]]:
    result: dict[str, list[object]] = {}
    for identity in rows:
        expires_at = _utc_naive(getattr(identity, "expires_at", None))
        peer_id = str(getattr(identity, "provider_node_id", "") or "")
        if (
            getattr(identity, "provider", None) != "headscale"
            or getattr(identity, "state", None) != "bound"
            or getattr(identity, "revoked_at", None) is not None
            or (expires_at is not None and expires_at <= _utc_naive(now))
            or not _PEER_ID_RE.fullmatch(peer_id)
            or int(peer_id) > (1 << 63) - 1
        ):
            continue
        result.setdefault(_identity_trust_domain(identity), []).append(identity)
    return result


def _candidate_transport(candidate: object) -> str:
    if isinstance(candidate, str):
        url = candidate.strip()
        contract: dict[str, Any] = {}
    elif isinstance(candidate, dict):
        url = str(candidate.get("url") or candidate.get("endpoint") or "").strip()
        contract = candidate
    else:
        return "unknown"
    parsed = urlsplit(url)
    if parsed.scheme == "https" and is_safe_data_endpoint(url, allow_loopback=False):
        return "https"
    hostname = parsed.hostname or ""
    if (
        isinstance(candidate, dict)
        and parsed.scheme == "http"
        and is_overlay_address(hostname)
        and contract.get("transport_mode") == "tailscale_localapi"
        and contract.get("transport_security") == "wireguard"
        and contract.get("expected_address") == hostname
    ):
        return "tailscale_localapi"
    return "unknown"


def _plan_candidates(raw: object) -> dict[str, tuple[str, ...]]:
    providers = _bounded_list(raw)
    result: dict[str, tuple[str, ...]] = {}
    for provider in providers[:64]:
        if not isinstance(provider, dict):
            continue
        provider_id = provider.get("provider_id")
        candidates = provider.get("endpoint_candidates")
        if (
            not isinstance(provider_id, str)
            or provider_id in result
            or not isinstance(candidates, list)
            or not candidates
            or len(candidates) > 8
        ):
            continue
        result[provider_id] = tuple(_candidate_transport(item) for item in candidates)
    return result


def _evidence_transport(
    evidence: object,
    provider_id: str,
    candidate_transports: dict[str, tuple[str, ...]],
) -> str:
    if not isinstance(evidence, dict):
        return "unknown"
    index = evidence.get("candidate_index")
    candidates = candidate_transports.get(provider_id, ())
    if (
        isinstance(index, bool)
        or not isinstance(index, int)
        or index < 0
        or index >= len(candidates)
    ):
        return "unknown"
    return candidates[index]


def _report_outcomes(
    report: object,
    plan: object,
    provider_id: str,
) -> dict[str, bool]:
    candidate_transports = _plan_candidates(
        getattr(plan, "selected_providers_json", None)
    )
    plan_provider_ids = set(candidate_transports)
    if provider_id not in plan_provider_ids:
        return {}
    metadata = _bounded_object(getattr(report, "metadata_json", None))
    outcomes: dict[str, bool] = {}
    singleton = next(iter(plan_provider_ids)) if len(plan_provider_ids) == 1 else None

    failovers = metadata.get("endpoint_failovers")
    if isinstance(failovers, list):
        for evidence in failovers[:128]:
            if not isinstance(evidence, dict):
                continue
            evidence_provider = evidence.get("provider_id") or singleton
            if evidence_provider != provider_id:
                continue
            outcomes[
                _evidence_transport(evidence, provider_id, candidate_transports)
            ] = False

    if getattr(report, "success", False) is True:
        if singleton != provider_id:
            return outcomes
        providers_used = metadata.get("providers_used")
        endpoints_used = metadata.get("endpoints_used")
        if (
            not isinstance(providers_used, dict)
            or not providers_used
            or any(value != provider_id for value in providers_used.values())
            or not isinstance(endpoints_used, dict)
            or set(endpoints_used) != set(providers_used)
            or metadata.get("chunk_count") != len(providers_used)
        ):
            return outcomes
        indexes: set[int] = set()
        transports: set[str] = set()
        for chunk_id in providers_used:
            evidence = endpoints_used.get(chunk_id)
            if not isinstance(evidence, dict):
                return outcomes
            index = evidence.get("candidate_index")
            if isinstance(index, bool) or not isinstance(index, int):
                return outcomes
            transport = _evidence_transport(
                evidence, provider_id, candidate_transports
            )
            if transport == "unknown":
                return outcomes
            indexes.add(index)
            transports.add(transport)
        if len(indexes) == 1 and len(transports) == 1:
            transport = next(iter(transports))
            if outcomes.get(transport) is not False:
                outcomes[transport] = True
        return outcomes

    failed = metadata.get("providers_failed")
    if isinstance(failed, list) and provider_id in failed and not outcomes:
        outcomes["unknown"] = False
    return outcomes


def _transport_summaries(
    rows: Iterable[tuple[object, object]],
    *,
    provider_id: str,
    now: datetime,
    policy: AssessmentPolicy,
) -> dict[str, dict[str, Any]]:
    observations: dict[str, list[dict[str, Any]]] = {
        name: [] for name in _KNOWN_TRANSPORTS
    }
    observations["overall"] = []
    seen_plans: set[str] = set()
    for report, plan in rows:
        plan_id = str(getattr(plan, "plan_id", "") or "")
        if not plan_id or plan_id in seen_plans:
            continue
        seen_plans.add(plan_id)
        age = _age_seconds(now, getattr(report, "created_at", None))
        if age is None or age > policy.report_max_age_seconds:
            continue
        outcomes = _report_outcomes(report, plan, provider_id)
        if outcomes:
            # Overall availability is one terminal result per plan. Transport
            # summaries remain separate so a failed first candidate cannot be
            # hidden by a later failover on another transport.
            observations["overall"].append(
                {
                    "success": bool(
                        getattr(report, "success", False) is True
                        and any(outcomes.values())
                    ),
                    "avg_mbps": _finite_number(getattr(report, "avg_mbps", None)),
                    "bytes": max(
                        int(getattr(report, "bytes_transferred", 0) or 0), 0
                    ),
                    "duration_ms": getattr(report, "duration_ms", None),
                    "created_at": getattr(report, "created_at", None),
                    "age_seconds": age,
                }
            )
        for transport, success in outcomes.items():
            transport = transport if transport in observations else "unknown"
            observations[transport].append(
                {
                    "success": success,
                    "avg_mbps": _finite_number(getattr(report, "avg_mbps", None)),
                    "bytes": max(int(getattr(report, "bytes_transferred", 0) or 0), 0),
                    "duration_ms": getattr(report, "duration_ms", None),
                    "created_at": getattr(report, "created_at", None),
                    "age_seconds": age,
                }
            )

    result: dict[str, dict[str, Any]] = {}
    for transport, items in observations.items():
        if not items:
            continue
        success_count = sum(item["success"] for item in items)
        rate_samples = [
            item
            for item in items
            if item["success"]
            and item["avg_mbps"] is not None
            and item["avg_mbps"] > 0
            and item["bytes"] >= policy.min_goodput_bytes
            and (
                item["duration_ms"] is None
                or (
                    isinstance(item["duration_ms"], int)
                    and item["duration_ms"] >= policy.min_goodput_duration_ms
                )
            )
        ]
        goodput: float | None = None
        goodput_at: datetime | None = None
        if rate_samples:
            weighted = sorted(rate_samples, key=lambda item: item["avg_mbps"])
            midpoint = sum(item["bytes"] for item in weighted) / 2
            cumulative = 0
            chosen = weighted[-1]
            for item in weighted:
                cumulative += item["bytes"]
                if cumulative >= midpoint:
                    chosen = item
                    break
            goodput = round(float(chosen["avg_mbps"]), 4)
            goodput_at = max(item["created_at"] for item in rate_samples)
        latest = min(items, key=lambda item: item["age_seconds"])
        result[transport] = {
            "sample_count": len(items),
            "success_count": success_count,
            "failure_rate": round((len(items) - success_count) / len(items), 4),
            "measured_goodput_mbps": goodput,
            "goodput_observed_at": _timestamp(goodput_at),
            "latest_observed_at": _timestamp(latest["created_at"]),
            "latest_age_seconds": latest["age_seconds"],
        }
    return result


def _inventory_has_https(inventory: object) -> bool:
    values: list[object] = [getattr(inventory, "endpoint_hint", None)]
    metadata = _bounded_object(getattr(inventory, "metadata_json", None))
    candidates = metadata.get("endpoint_candidates")
    if isinstance(candidates, list):
        values.extend(candidates[:8])
    return any(_candidate_transport(value) == "https" for value in values)


def _status_value(value: object) -> str:
    enum_value = getattr(value, "value", None)
    return str(enum_value if enum_value is not None else value or "").lower()


def assess_snapshot(
    snapshot: DatabaseSnapshot,
    *,
    policy: AssessmentPolicy | None = None,
) -> dict[str, Any]:
    policy = policy or default_policy()
    now = _utc_naive(snapshot.observed_at) or datetime.utcnow()
    blockers: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def block(code: str, scope: str = "all") -> None:
        item = {"code": code, "scope": scope}
        if item not in blockers:
            blockers.append(item)

    def warn(code: str) -> None:
        item = {"code": code}
        if item not in warnings:
            warnings.append(item)

    heartbeat_signals: dict[str, Any] = {}
    for role, node_id in (
        ("provider", snapshot.provider_id),
        ("consumer", snapshot.consumer_id),
    ):
        node = snapshot.nodes.get(node_id)
        if node is None:
            heartbeat_signals[role] = {"present": False, "fresh": False}
            block(f"{role}_node_missing")
            continue
        heartbeat_at = getattr(node, "last_heartbeat_at", None)
        age = _age_seconds(now, heartbeat_at)
        fresh = age is not None and age <= policy.heartbeat_max_age_seconds
        status = _status_value(getattr(node, "status", None))
        heartbeat_signals[role] = {
            "present": heartbeat_at is not None,
            "fresh": fresh,
            "age_seconds": age,
            "observed_at": _timestamp(heartbeat_at),
            "status": status,
        }
        if heartbeat_at is None:
            block(f"{role}_heartbeat_missing")
        elif not fresh:
            block(f"{role}_heartbeat_stale")
        if status not in {"healthy", "enabled", "degraded"}:
            block(f"{role}_node_unusable")
        elif status != "healthy":
            # Canary admission is deliberately stricter than the scheduler's
            # broad "usable" set: it requires a currently healthy pair, not a
            # degraded or merely enabled node.
            block(f"{role}_node_not_healthy")
            warn(f"{role}_node_{status}")

    provider = snapshot.nodes.get(snapshot.provider_id)
    free_bandwidth = (
        _finite_number(getattr(provider, "free_bandwidth_mbps", None))
        if provider is not None
        else None
    )
    bandwidth_measured = free_bandwidth is not None and free_bandwidth > 0
    if not bandwidth_measured:
        free_bandwidth = None
        warn("free_bandwidth_unmeasured")
    disk_used = (
        _finite_number(getattr(provider, "disk_used_pct", None))
        if provider is not None
        else None
    )
    if disk_used is None:
        warn("disk_usage_unmeasured")
    elif disk_used >= policy.disk_block_pct:
        block("provider_disk_usage_critical")
    cpu_used = (
        _finite_number(getattr(provider, "cpu_usage_pct", None))
        if provider is not None
        else None
    )
    memory_used = (
        _finite_number(getattr(provider, "memory_usage_pct", None))
        if provider is not None
        else None
    )
    if cpu_used is not None and cpu_used >= float(settings.heartbeat.degraded_threshold_cpu):
        warn("provider_cpu_usage_high")
    if memory_used is not None and memory_used >= float(settings.heartbeat.degraded_threshold_mem):
        warn("provider_memory_usage_high")
    if not snapshot.storage_authorized:
        block("provider_storage_authority_missing")
    capability_types = sorted(
        {
            str(getattr(item, "capability_type", ""))
            for item in snapshot.capabilities
            if getattr(item, "enabled", False)
            and str(getattr(item, "capability_type", ""))
        }
    )
    resource_signal = {
        "disk_used_pct": disk_used,
        "cpu_usage_pct": cpu_used,
        "memory_usage_pct": memory_used,
        "free_bandwidth_mbps": free_bandwidth,
        "free_bandwidth_measured": bandwidth_measured,
        "storage_authorized": snapshot.storage_authorized,
        "capability_types": capability_types,
    }

    raw_provider_dp = snapshot.data_planes.get(snapshot.provider_id)
    raw_consumer_dp = snapshot.data_planes.get(snapshot.consumer_id)
    provider_dp = (
        None
        if DataPlaneStatusService._legacy_placeholder(raw_provider_dp)
        else raw_provider_dp
    )
    consumer_dp = (
        None
        if DataPlaneStatusService._legacy_placeholder(raw_consumer_dp)
        else raw_consumer_dp
    )
    data_plane_signals: dict[str, Any] = {}
    for role, row, status_field, verified_field in (
        ("provider", provider_dp, "provider_status", "provider_verified_up"),
        ("consumer", consumer_dp, "consumer_status", "consumer_verified_up"),
    ):
        if row is None:
            data_plane_signals[role] = {"present": False, "fresh": False}
            block(f"{role}_data_plane_missing")
            continue
        received_at = getattr(row, "server_received_at", None)
        age = _age_seconds(now, received_at)
        fresh = age is not None and age <= policy.data_plane_max_age_seconds
        reported_up = getattr(row, "reported_up", False) is True
        component_status = str(getattr(row, status_field, "") or "")
        verified = getattr(row, verified_field, False) is True
        data_plane_signals[role] = {
            "present": True,
            "fresh": fresh,
            "age_seconds": age,
            "received_at": _timestamp(received_at),
            "reported_up": reported_up,
            "component_status": component_status,
            "verified_up": verified,
        }
        if not fresh:
            block(f"{role}_data_plane_stale")
        if not reported_up:
            block(f"{role}_data_plane_down")
        if component_status != "healthy":
            block(f"{role}_data_plane_unhealthy")
        if not verified:
            block(f"{role}_data_plane_unverified")

    provider_identities = _live_identities(
        snapshot.identities.get(snapshot.provider_id, ()), now
    )
    consumer_identities = (
        provider_identities
        if snapshot.consumer_id == snapshot.provider_id
        else _live_identities(snapshot.identities.get(snapshot.consumer_id, ()), now)
    )
    common_domains = {
        domain
        for domain in set(provider_identities) & set(consumer_identities)
        if domain != "invalid"
        and len(provider_identities[domain]) == 1
        and len(consumer_identities[domain]) == 1
    }
    if not common_domains:
        block("identity_binding_missing_or_ambiguous")

    valid_inventory: list[InventoryRecord] = []
    available_without_generation = 0
    for record in snapshot.inventories:
        inventory = record.inventory
        expires_at = _utc_naive(getattr(inventory, "expires_at", None))
        available = getattr(inventory, "status", None) == "available" and (
            expires_at is None or expires_at > now
        )
        if not available:
            continue
        available_without_generation += 1
        generation_matches = bool(
            provider_dp is not None
            and DataPlaneStatusRepository.inventory_generation_matches(
                inventory, provider_dp
            )
        )
        if generation_matches and record.trust_domain in common_domains:
            valid_inventory.append(record)
    if not valid_inventory:
        if available_without_generation:
            block("inventory_generation_or_identity_mismatch")
        else:
            block("fresh_inventory_missing")

    candidate_domains = {
        record.trust_domain for record in valid_inventory
    } & common_domains
    selected_domain: str | None = None
    if candidate_domains:
        selected_domain = max(
            candidate_domains,
            key=lambda domain: min(
                _utc_naive(
                    getattr(provider_identities[domain][0], "last_seen_at", None)
                )
                or datetime.min,
                _utc_naive(
                    getattr(consumer_identities[domain][0], "last_seen_at", None)
                )
                or datetime.min,
            ),
        )
    identity_fresh = False
    provider_address_available = False
    provider_identity_age = consumer_identity_age = None
    if selected_domain is not None:
        provider_identity = provider_identities[selected_domain][0]
        consumer_identity = consumer_identities[selected_domain][0]
        provider_identity_age = _age_seconds(
            now, getattr(provider_identity, "last_seen_at", None)
        )
        consumer_identity_age = _age_seconds(
            now, getattr(consumer_identity, "last_seen_at", None)
        )
        identity_fresh = bool(
            provider_identity_age is not None
            and consumer_identity_age is not None
            and provider_identity_age <= policy.identity_max_age_seconds
            and consumer_identity_age <= policy.identity_max_age_seconds
        )
        provider_address_available = _valid_overlay_address_count(provider_identity) > 0
        if not identity_fresh:
            block("identity_observation_stale", scope="primary")
            warn("identity_refresh_required")
        if not provider_address_available:
            warn("provider_overlay_address_missing")
    identity_signal = {
        "binding_available": selected_domain is not None,
        "fresh": identity_fresh,
        "provider_age_seconds": provider_identity_age,
        "consumer_age_seconds": consumer_identity_age,
        "provider_overlay_address_available": provider_address_available,
    }

    https_advertised = any(
        _inventory_has_https(record.inventory) for record in valid_inventory
    )
    inventory_signal = {
        "total_count": snapshot.inventory_total_count,
        "sampled_count": len(snapshot.inventories),
        "available_count": available_without_generation,
        "fresh_generation_bound_count": len(valid_inventory),
        "https_advertised": https_advertised,
    }
    if snapshot.inventory_total_count > len(snapshot.inventories):
        warn("inventory_sample_truncated")

    link = snapshot.link
    link_age = _age_seconds(now, getattr(link, "observed_at", None)) if link else None
    link_fresh = link_age is not None and link_age <= policy.network_max_age_seconds
    link_success = bool(link is not None and getattr(link, "successful", False))
    link_path = str(getattr(link, "path_type", "unknown") or "unknown").lower()
    if link_path not in {"direct", "lan", "relay", "subnet", "unknown"}:
        link_path = "unknown"
    probe = snapshot.probe
    probe_age = _age_seconds(now, getattr(probe, "observed_at", None)) if probe else None
    probe_fresh = probe_age is not None and probe_age <= policy.network_max_age_seconds
    probe_success = bool(probe is not None and getattr(probe, "successful", False))
    network_signal = {
        "link": {
            "present": link is not None,
            "fresh": link_fresh,
            "successful": link_success,
            "path_type": link_path,
            "age_seconds": link_age,
            "rtt_ms": _finite_number(getattr(link, "rtt_ms", None)) if link else None,
            "jitter_ms": _finite_number(getattr(link, "jitter_ms", None)) if link else None,
            "packet_loss_pct": _finite_number(getattr(link, "packet_loss_pct", None)) if link else None,
            "throughput_mbps": _finite_number(getattr(link, "throughput_mbps", None)) if link else None,
        },
        "probe": {
            "present": probe is not None,
            "fresh": probe_fresh,
            "successful": probe_success,
            "age_seconds": probe_age,
            "udp_available": getattr(probe, "udp_available", None) if probe else None,
        },
    }
    if not link_fresh:
        warn("network_link_missing_or_stale")
    if probe is None or not probe_fresh:
        warn("network_probe_missing_or_stale")
    elif not probe_success:
        warn("latest_network_probe_failed")

    localapi_available = bool(
        selected_domain is not None and provider_address_available
    )
    if link_path in {"direct", "lan", "subnet"} and localapi_available:
        preferred_transport = "tailscale_localapi"
    elif https_advertised:
        preferred_transport = "https"
    elif localapi_available:
        preferred_transport = "tailscale_localapi"
    else:
        preferred_transport = "unknown"
    if preferred_transport == "unknown":
        block("usable_transport_missing")
    if preferred_transport == "tailscale_localapi" and not (
        (link_fresh and link_success) or (probe_fresh and probe_success)
    ):
        block("fresh_overlay_path_evidence_missing", scope="primary")

    transport_summaries = _transport_summaries(
        snapshot.reports,
        provider_id=snapshot.provider_id,
        now=now,
        policy=policy,
    )
    overall_summary = transport_summaries.pop("overall", None)
    selected_summary = transport_summaries.get(preferred_transport)
    if (
        selected_summary is None
        or selected_summary.get("measured_goodput_mbps") is None
    ):
        block("same_transport_goodput_missing", scope="primary")
    if selected_summary is not None:
        failure_rate = selected_summary.get("failure_rate")
        if (
            isinstance(failure_rate, (int, float))
            and failure_rate >= policy.failure_rate_threshold
        ):
            block("transport_failure_rate_high", scope="primary")
            warn("transport_failure_rate_threshold_reached")
    if overall_summary is not None:
        overall_failure_rate = overall_summary.get("failure_rate")
        if (
            isinstance(overall_failure_rate, (int, float))
            and overall_failure_rate >= policy.failure_rate_threshold
        ):
            block("overall_transfer_failure_rate_high", scope="primary")
            warn("overall_transfer_failure_rate_threshold_reached")
    if "unknown" in transport_summaries:
        warn("unattributed_transport_failures_present")

    blockers.sort(key=lambda item: (item["scope"], item["code"]))
    warnings.sort(key=lambda item: item["code"])
    canary_eligible = not any(item["scope"] == "all" for item in blockers)
    primary_eligible = canary_eligible and not blockers
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "read_only",
        "observed_at": _timestamp(now),
        "provider_id": snapshot.provider_id,
        "consumer_id": snapshot.consumer_id,
        "canary_eligible": canary_eligible,
        "primary_eligible": primary_eligible,
        "preferred_transport": preferred_transport,
        "blockers": blockers,
        "warnings": warnings,
        "signals": {
            "heartbeat": heartbeat_signals,
            "resources": resource_signal,
            "identity": identity_signal,
            "data_plane": data_plane_signals,
            "inventory": inventory_signal,
            "network": network_signal,
            "transport_reports": {
                "max_age_seconds": policy.report_max_age_seconds,
                "overall": overall_summary,
                "by_transport": transport_summaries,
            },
        },
        "qos": False,
        "qos_guarantee": False,
    }


async def _enforce_read_only(session: AsyncSession) -> None:
    if session.get_bind().dialect.name == "postgresql":
        # Must be the first statement in the transaction.  It makes an
        # accidental future DML addition fail at the database boundary.
        await session.execute(text("SET TRANSACTION READ ONLY"))


async def collect_snapshot(
    session: AsyncSession,
    *,
    provider_id: str,
    consumer_id: str,
    observed_at: datetime,
    policy: AssessmentPolicy,
) -> DatabaseSnapshot:
    await _enforce_read_only(session)
    node_ids = tuple(sorted({provider_id, consumer_id}))
    nodes = list(
        (
            await session.execute(select(NodeORM).where(NodeORM.node_id.in_(node_ids)))
        )
        .scalars()
        .all()
    )
    identities: list[object] = []
    # Bound each node independently so one noisy/ambiguous identity history
    # cannot consume the other node's entire sample budget.
    for node_id in node_ids:
        identities.extend(
            (
                await session.execute(
                    select(NetworkIdentityORM)
                    .where(NetworkIdentityORM.node_id == node_id)
                    .order_by(NetworkIdentityORM.last_seen_at.desc())
                    .limit(MAX_IDENTITIES)
                )
            )
            .scalars()
            .all()
        )
    data_planes = list(
        (
            await session.execute(
                select(NodeDataPlaneStatusORM).where(
                    NodeDataPlaneStatusORM.node_id.in_(node_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    inventory_total_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(ProviderInventoryORM)
                .where(ProviderInventoryORM.provider_id == provider_id)
            )
        ).scalar_one()
        or 0
    )
    inventory_rows = list(
        (
            await session.execute(
                select(ProviderInventoryORM, FileManifestORM.trust_domain)
                .join(
                    FileManifestORM,
                    FileManifestORM.content_hash == ProviderInventoryORM.content_hash,
                )
                .where(ProviderInventoryORM.provider_id == provider_id)
                .order_by(ProviderInventoryORM.updated_at.desc())
                .limit(MAX_INVENTORIES)
            )
        ).all()
    )
    capabilities = tuple(
        (
            await session.execute(
                select(NodeCapabilityORM)
                .where(NodeCapabilityORM.node_id == provider_id)
                .order_by(NodeCapabilityORM.capability_type, NodeCapabilityORM.capability_key)
                .limit(MAX_CAPABILITIES)
            )
        )
        .scalars()
        .all()
    )
    storage_authorized = (
        await session.execute(
            select(ResourcePoolMemberORM.id)
            .join(
                ResourcePoolORM,
                ResourcePoolORM.pool_id == ResourcePoolMemberORM.pool_id,
            )
            .where(
                ResourcePoolMemberORM.node_id == provider_id,
                ResourcePoolMemberORM.enabled.is_(True),
                ResourcePoolMemberORM.allocation_ratio > 0,
                ResourcePoolORM.pool_type == "storage",
                ResourcePoolORM.enabled.is_(True),
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None
    link = (
        await session.execute(
            select(NetworkLinkORM).where(
                NetworkLinkORM.source_node_id == consumer_id,
                NetworkLinkORM.target_node_id == provider_id,
            )
        )
    ).scalar_one_or_none()
    probe = (
        await session.execute(
            select(NetworkProbeSampleORM)
            .where(
                NetworkProbeSampleORM.source_node_id == consumer_id,
                NetworkProbeSampleORM.target_node_id == provider_id,
            )
            .order_by(NetworkProbeSampleORM.observed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    report_rows = await TransferReportRepository(session).list_for_consumer_with_plans(
        consumer_id,
        since=observed_at - timedelta(seconds=policy.report_max_age_seconds),
        limit=max(int(settings.transfer.link_history_report_limit), 1),
    )
    grouped_identities: dict[str, list[object]] = {node_id: [] for node_id in node_ids}
    for identity in identities:
        grouped_identities.setdefault(identity.node_id, []).append(identity)
    return DatabaseSnapshot(
        provider_id=provider_id,
        consumer_id=consumer_id,
        observed_at=observed_at,
        nodes={node.node_id: node for node in nodes},
        identities={key: tuple(value) for key, value in grouped_identities.items()},
        data_planes={row.node_id: row for row in data_planes},
        inventories=tuple(
            InventoryRecord(inventory=inventory, trust_domain=str(trust_domain).lower())
            for inventory, trust_domain in inventory_rows
        ),
        inventory_total_count=inventory_total_count,
        capabilities=capabilities,
        storage_authorized=storage_authorized,
        link=link,
        probe=probe,
        reports=tuple(report_rows),
    )


async def assess_once(
    provider_id: str,
    consumer_id: str,
    *,
    policy: AssessmentPolicy | None = None,
) -> dict[str, Any]:
    policy = policy or default_policy()
    now = datetime.utcnow()
    async with async_session_factory() as session:
        try:
            snapshot = await collect_snapshot(
                session,
                provider_id=provider_id,
                consumer_id=consumer_id,
                observed_at=now,
                policy=policy,
            )
            return assess_snapshot(snapshot, policy=policy)
        finally:
            # Roll back even the read-only transaction so this command never
            # depends on commit-time behaviour or audit hooks.
            await session.rollback()


def _node_id(value: str) -> str:
    if not _NODE_ID_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("must be a canonical node ID")
    return value


def _watch_count(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not 1 <= parsed <= MAX_WATCH_COUNT:
        raise argparse.ArgumentTypeError(
            f"must be between 1 and {MAX_WATCH_COUNT}"
        )
    return parsed


def _interval(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not math.isfinite(parsed) or not 1 <= parsed <= 60:
        raise argparse.ArgumentTypeError("must be between 1 and 60 seconds")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assess one Provider/Consumer pair using read-only database evidence"
    )
    parser.add_argument("--provider-id", required=True, type=_node_id)
    parser.add_argument("--consumer-id", required=True, type=_node_id)
    parser.add_argument(
        "--watch-count",
        type=_watch_count,
        default=1,
        help="Number of samples (1-360; default: one)",
    )
    parser.add_argument(
        "--interval-seconds",
        type=_interval,
        default=5.0,
        help="Watch interval (1-60 seconds; default: 5)",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print a single assessment",
    )
    return parser


def _failure_report(provider_id: str, consumer_id: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "read_only",
        "observed_at": _timestamp(datetime.utcnow()),
        "provider_id": provider_id,
        "consumer_id": consumer_id,
        "canary_eligible": False,
        "primary_eligible": False,
        "preferred_transport": "unknown",
        "blockers": [{"code": "assessment_query_failed", "scope": "all"}],
        "warnings": [],
        "signals": {},
        "qos": False,
        "qos_guarantee": False,
    }


async def async_main(args: argparse.Namespace) -> int:
    if args.pretty and args.watch_count != 1:
        raise ValueError("--pretty is supported only with --watch-count 1")
    total_wait = (args.watch_count - 1) * args.interval_seconds
    if total_wait > MAX_WATCH_SECONDS:
        raise ValueError("watch duration must not exceed 3600 seconds")
    for index in range(args.watch_count):
        try:
            report = await assess_once(args.provider_id, args.consumer_id)
        except Exception:
            # Database drivers can include URLs, credentials, addresses, and SQL
            # values in their messages. Never reflect the exception.
            print(
                json.dumps(
                    _failure_report(args.provider_id, args.consumer_id),
                    ensure_ascii=True,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                flush=True,
            )
            return 2
        print(
            json.dumps(
                report,
                ensure_ascii=True,
                indent=2 if args.pretty else None,
                separators=None if args.pretty else (",", ":"),
                sort_keys=True,
            ),
            flush=True,
        )
        if index + 1 < args.watch_count:
            await asyncio.sleep(args.interval_seconds)
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    async def run_and_dispose() -> int:
        try:
            return await async_main(args)
        finally:
            try:
                await engine.dispose()
            except Exception:
                # Pool shutdown diagnostics can contain connection authority.
                # Disposal is best-effort at process exit and must stay silent.
                pass

    try:
        return asyncio.run(run_and_dispose())
    except ValueError as exc:
        parser.error(str(exc))
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception:
        print(
            json.dumps(
                _failure_report(args.provider_id, args.consumer_id),
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
