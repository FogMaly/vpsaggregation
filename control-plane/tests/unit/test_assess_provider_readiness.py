from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from scripts.assess_provider_readiness import (
    AssessmentPolicy,
    DatabaseSnapshot,
    InventoryRecord,
    _enforce_read_only,
    _transport_summaries,
    assess_snapshot,
    async_main,
    default_policy,
)
from app.core.config import settings


NOW = datetime(2026, 7, 26, 18, 0, 0)
SECRET_IP = "100.96.0.6"
SECRET_URL = "https://private-data.example.test/agent/files/sha256:" + "a" * 64
SECRET_TOKEN = "node-token-must-never-escape"


def policy() -> AssessmentPolicy:
    return AssessmentPolicy(
        heartbeat_max_age_seconds=150,
        data_plane_max_age_seconds=75,
        identity_max_age_seconds=150,
        network_max_age_seconds=900,
        report_max_age_seconds=86400,
    )


def node(node_id: str, **overrides):
    values = {
        "node_id": node_id,
        "status": "healthy",
        "last_heartbeat_at": NOW - timedelta(seconds=10),
        "disk_used_pct": 40.0,
        "cpu_usage_pct": 15.0,
        "memory_usage_pct": 30.0,
        "free_bandwidth_mbps": 100.0,
        "ip_address": SECRET_IP,
        "access_token_legacy_ciphertext": SECRET_TOKEN,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def identity(node_id: str, peer_id: str, **overrides):
    values = {
        "node_id": node_id,
        "provider": "headscale",
        "provider_node_id": peer_id,
        "state": "bound",
        "revoked_at": None,
        "expires_at": NOW + timedelta(hours=1),
        "last_seen_at": NOW - timedelta(seconds=10),
        "addresses_json": json.dumps([SECRET_IP]),
        "metadata_json": json.dumps(
            {"trust_domain": "default", "secret": SECRET_TOKEN}
        ),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def data_plane(node_id: str, *, provider: bool):
    return SimpleNamespace(
        node_id=node_id,
        release_sha256="b" * 64,
        process_id=123,
        process_started_at_unix=1_700_000_000,
        sequence=10,
        server_received_at=NOW - timedelta(seconds=5),
        reported_up=True,
        provider_status="healthy" if provider else "disabled",
        consumer_status="disabled" if provider else "healthy",
        provider_verified_up=provider,
        consumer_verified_up=not provider,
    )


def placeholder_data_plane(node_id: str):
    return SimpleNamespace(
        node_id=node_id,
        sequence=0,
        release_sha256="0" * 64,
        process_id=1,
        process_started_at_unix=1,
        server_received_at=datetime(1970, 1, 1),
        reported_up=False,
        provider_status="disabled",
        consumer_status="disabled",
        promotion_status="disabled",
        provider_verified_up=False,
        consumer_verified_up=False,
    )


def inventory(**overrides):
    values = {
        "status": "available",
        "expires_at": NOW + timedelta(minutes=2),
        "declared_release_sha256": "b" * 64,
        "declared_process_id": 123,
        "declared_process_started_at_unix": 1_700_000_000,
        "declared_sequence": 9,
        "endpoint_hint": SECRET_URL,
        "metadata_json": json.dumps(
            {"endpoint_candidates": [{"url": SECRET_URL}], "token": SECRET_TOKEN}
        ),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def plan(plan_id: str):
    return SimpleNamespace(
        plan_id=plan_id,
        selected_providers_json=json.dumps(
            [
                {
                    "provider_id": "provider-a",
                    "endpoint_candidates": [
                        {
                            "url": "http://100.96.0.6:18080/agent/files/x",
                            "transport_mode": "tailscale_localapi",
                            "transport_security": "wireguard",
                            "expected_address": "100.96.0.6",
                        },
                        {"url": SECRET_URL, "transport_security": "tls"},
                    ],
                }
            ]
        ),
    )


def success_report(plan_id: str, *, created_at: datetime = NOW - timedelta(minutes=1)):
    return (
        SimpleNamespace(
            plan_id=plan_id,
            success=True,
            avg_mbps=20.0,
            bytes_transferred=64 * 1024 * 1024,
            duration_ms=30_000,
            created_at=created_at,
            metadata_json=json.dumps(
                {
                    "chunk_count": 1,
                    "providers_used": {"chunk-a": "provider-a"},
                    "endpoints_used": {
                        "chunk-a": {
                            "candidate_index": 1,
                            # Persisted candidate index, not this label, is authority.
                            "transport_mode": "forged-localapi",
                            "url": SECRET_URL,
                        }
                    },
                    "endpoint_failovers": [],
                    "token": SECRET_TOKEN,
                }
            ),
        ),
        plan(plan_id),
    )


def failed_report(plan_id: str):
    return (
        SimpleNamespace(
            plan_id=plan_id,
            success=False,
            avg_mbps=0.0,
            bytes_transferred=0,
            duration_ms=60_000,
            created_at=NOW - timedelta(minutes=1),
            metadata_json=json.dumps(
                {
                    "providers_failed": ["provider-a"],
                    "endpoint_failovers": [
                        {
                            "provider_id": "provider-a",
                            "candidate_index": 1,
                            "transport_mode": "forged-localapi",
                        }
                    ],
                }
            ),
        ),
        plan(plan_id),
    )


def healthy_snapshot(*, reports=None, provider_overrides=None) -> DatabaseSnapshot:
    provider = node("provider-a", **(provider_overrides or {}))
    consumer = node("consumer-a", disk_used_pct=None, free_bandwidth_mbps=None)
    return DatabaseSnapshot(
        provider_id="provider-a",
        consumer_id="consumer-a",
        observed_at=NOW,
        nodes={"provider-a": provider, "consumer-a": consumer},
        identities={
            "provider-a": (identity("provider-a", "7"),),
            "consumer-a": (identity("consumer-a", "8"),),
        },
        data_planes={
            "provider-a": data_plane("provider-a", provider=True),
            "consumer-a": data_plane("consumer-a", provider=False),
        },
        inventories=(InventoryRecord(inventory(), "default"),),
        inventory_total_count=1,
        capabilities=(SimpleNamespace(enabled=True, capability_type="storage"),),
        storage_authorized=True,
        link=SimpleNamespace(
            path_type="relay",
            successful=True,
            observed_at=NOW - timedelta(seconds=10),
            rtt_ms=280.0,
            jitter_ms=20.0,
            packet_loss_pct=0.0,
            throughput_mbps=2.0,
            endpoint=SECRET_IP,
        ),
        probe=SimpleNamespace(
            successful=True,
            observed_at=NOW - timedelta(seconds=20),
            udp_available=False,
            endpoint=SECRET_IP,
        ),
        reports=tuple(reports if reports is not None else [success_report("plan-ok")]),
    )


def blocker_codes(report: dict) -> set[str]:
    return {item["code"] for item in report["blockers"]}


def warning_codes(report: dict) -> set[str]:
    return {item["code"] for item in report["warnings"]}


def test_healthy_pair_is_primary_eligible_without_leaking_secret_fields() -> None:
    report = assess_snapshot(healthy_snapshot(), policy=policy())

    assert report["canary_eligible"] is True
    assert report["primary_eligible"] is True
    assert report["preferred_transport"] == "https"
    assert report["qos"] is False
    assert report["qos_guarantee"] is False
    encoded = json.dumps(report, sort_keys=True)
    assert SECRET_IP not in encoded
    assert SECRET_URL not in encoded
    assert SECRET_TOKEN not in encoded


def test_missing_same_transport_goodput_allows_only_canary() -> None:
    report = assess_snapshot(healthy_snapshot(reports=[]), policy=policy())

    assert report["canary_eligible"] is True
    assert report["primary_eligible"] is False
    assert "same_transport_goodput_missing" in blocker_codes(report)


def test_default_primary_evidence_thresholds_match_scheduler() -> None:
    active = default_policy()

    assert active.min_goodput_bytes == 32 * 1024 * 1024
    assert (
        active.report_max_age_seconds
        == settings.transfer.link_observation_max_age_seconds
    )


def test_zero_free_bandwidth_is_unmeasured_not_zero_capacity() -> None:
    report = assess_snapshot(
        healthy_snapshot(provider_overrides={"free_bandwidth_mbps": 0.0}),
        policy=policy(),
    )

    resources = report["signals"]["resources"]
    assert resources["free_bandwidth_mbps"] is None
    assert resources["free_bandwidth_measured"] is False
    assert "free_bandwidth_unmeasured" in warning_codes(report)
    assert report["canary_eligible"] is True


def test_critical_disk_and_stale_heartbeat_block_every_tier() -> None:
    report = assess_snapshot(
        healthy_snapshot(
            provider_overrides={
                "disk_used_pct": 90.0,
                "last_heartbeat_at": NOW - timedelta(seconds=151),
            }
        ),
        policy=policy(),
    )

    assert report["canary_eligible"] is False
    assert report["primary_eligible"] is False
    assert {
        "provider_disk_usage_critical",
        "provider_heartbeat_stale",
    }.issubset(blocker_codes(report))


def test_degraded_node_is_not_admitted_for_canary() -> None:
    report = assess_snapshot(
        healthy_snapshot(provider_overrides={"status": "degraded"}),
        policy=policy(),
    )

    assert report["canary_eligible"] is False
    assert "provider_node_not_healthy" in blocker_codes(report)


def test_legacy_data_plane_placeholder_is_one_missing_signal() -> None:
    base = healthy_snapshot()
    snapshot = replace(
        base,
        data_planes={
            **base.data_planes,
            "provider-a": placeholder_data_plane("provider-a"),
        },
    )

    report = assess_snapshot(snapshot, policy=policy())

    assert report["signals"]["data_plane"]["provider"] == {
        "present": False,
        "fresh": False,
    }
    assert {
        item["code"]
        for item in report["blockers"]
        if item["code"].startswith("provider_data_plane_")
    } == {"provider_data_plane_missing"}


def test_canary_requires_every_authoritative_provider_prerequisite() -> None:
    base = healthy_snapshot()
    disabled_dp = SimpleNamespace(
        **{
            **vars(base.data_planes["provider-a"]),
            "reported_up": False,
            "provider_status": "disabled",
            "provider_verified_up": False,
        }
    )
    mismatched_inventory = inventory(declared_process_id=999)
    scenarios = {
        "identity": replace(
            base,
            identities={**base.identities, "provider-a": ()},
        ),
        "data_plane": replace(
            base,
            data_planes={**base.data_planes, "provider-a": disabled_dp},
        ),
        "inventory": replace(base, inventories=(), inventory_total_count=0),
        "inventory_generation": replace(
            base,
            inventories=(InventoryRecord(mismatched_inventory, "default"),),
        ),
        "storage_authority": replace(base, storage_authorized=False),
    }

    for name, snapshot in scenarios.items():
        report = assess_snapshot(snapshot, policy=policy())
        assert report["canary_eligible"] is False, name
        assert report["primary_eligible"] is False, name


def test_failure_rate_at_25_percent_blocks_primary_but_not_canary() -> None:
    reports = [
        success_report("plan-1"),
        success_report("plan-2"),
        success_report("plan-3"),
        failed_report("plan-4"),
    ]
    report = assess_snapshot(healthy_snapshot(reports=reports), policy=policy())

    https = report["signals"]["transport_reports"]["by_transport"]["https"]
    overall = report["signals"]["transport_reports"]["overall"]
    assert https["failure_rate"] == 0.25
    assert overall["failure_rate"] == 0.25
    assert report["canary_eligible"] is True
    assert report["primary_eligible"] is False
    assert "transport_failure_rate_high" in blocker_codes(report)
    assert "overall_transfer_failure_rate_high" in blocker_codes(report)


def test_transport_authority_uses_persisted_candidate_not_report_label() -> None:
    summaries = _transport_summaries(
        [success_report("plan-authority")],
        provider_id="provider-a",
        now=NOW,
        policy=policy(),
    )

    assert summaries["https"]["success_count"] == 1
    assert "tailscale_localapi" not in summaries


@pytest.mark.asyncio
async def test_postgresql_collection_starts_with_read_only_transaction() -> None:
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(),
    )

    await _enforce_read_only(session)

    statement = session.execute.await_args.args[0]
    assert str(statement) == "SET TRANSACTION READ ONLY"


@pytest.mark.asyncio
async def test_watch_is_bounded_before_any_database_read() -> None:
    args = argparse.Namespace(
        provider_id="provider-a",
        consumer_id="consumer-a",
        pretty=False,
        watch_count=62,
        interval_seconds=60.0,
    )
    with patch(
        "scripts.assess_provider_readiness.assess_once", new_callable=AsyncMock
    ) as assess:
        with pytest.raises(ValueError, match="3600"):
            await async_main(args)
    assess.assert_not_awaited()


@pytest.mark.asyncio
async def test_watch_emits_exactly_the_bounded_sample_count() -> None:
    args = argparse.Namespace(
        provider_id="provider-a",
        consumer_id="consumer-a",
        pretty=False,
        watch_count=3,
        interval_seconds=1.0,
    )
    sample = {
        "schema_version": "provider-readiness/v1",
        "canary_eligible": False,
        "primary_eligible": False,
        "qos": False,
    }
    output = io.StringIO()
    with (
        patch(
            "scripts.assess_provider_readiness.assess_once",
            new=AsyncMock(return_value=sample),
        ) as assess,
        patch(
            "scripts.assess_provider_readiness.asyncio.sleep",
            new=AsyncMock(),
        ) as sleep,
        redirect_stdout(output),
    ):
        result = await async_main(args)

    assert result == 0
    assert assess.await_count == 3
    assert sleep.await_count == 2
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [
        sample,
        sample,
        sample,
    ]


@pytest.mark.asyncio
async def test_database_exception_is_reduced_to_non_secret_error_code() -> None:
    args = argparse.Namespace(
        provider_id="provider-a",
        consumer_id="consumer-a",
        pretty=False,
        watch_count=1,
        interval_seconds=5.0,
    )
    error = RuntimeError(
        "postgresql://admin:secret@192.0.2.10/private?token=must-not-escape"
    )
    output = io.StringIO()
    with (
        patch(
            "scripts.assess_provider_readiness.assess_once",
            new=AsyncMock(side_effect=error),
        ),
        redirect_stdout(output),
    ):
        result = await async_main(args)

    assert result == 2
    value = json.loads(output.getvalue())
    assert value["blockers"] == [
        {"code": "assessment_query_failed", "scope": "all"}
    ]
    assert value["qos"] is False
    assert value["qos_guarantee"] is False
    assert "secret" not in output.getvalue()
    assert "192.0.2.10" not in output.getvalue()
    assert "token" not in output.getvalue()
