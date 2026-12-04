from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from app.services.transfer_rate_policy import (
    MIB,
    TransferLinkObservation,
    TransferLinkSnapshot,
    TransferRatePolicy,
)
from app.services.transfer_service import TransferService
from app.core.config import settings


def observation(
    *,
    success: bool,
    parallelism: int,
    avg_mbps: float | None = None,
    size_mib: int = 32,
    observed_at: datetime | None = None,
) -> TransferLinkObservation:
    return TransferLinkObservation(
        success=success,
        parallelism=parallelism,
        avg_mbps=avg_mbps,
        bytes_transferred=size_mib * MIB if success else 0,
        duration_ms=60_000,
        observed_at=observed_at,
    )


def test_relay_path_stays_single_stream_with_measured_budget() -> None:
    policy = TransferRatePolicy()
    allocation = policy.allocate(
        "provider-hk",
        snapshot=TransferLinkSnapshot(
            path_type="relay",
            rtt_ms=334,
            direction="consumer_to_provider",
        ),
        observations=[
            observation(success=True, parallelism=1, avg_mbps=1.6081),
            observation(success=False, parallelism=2),
            observation(success=False, parallelism=4),
            observation(success=False, parallelism=8),
        ],
        declared_bandwidth_mbps=1000,
    )

    assert allocation.parallelism_cap == 1
    assert allocation.bandwidth_budget_mbps == pytest.approx(1.3669)
    assert allocation.effective_throughput_mbps == 1.6081
    assert allocation.failure_rate == 0.75
    assert "parallel_failure_rate_high" in allocation.reasons
    assert allocation.as_dict()["qos_guarantee"] is False


def test_direct_path_cold_start_is_bounded_to_two_streams() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-direct",
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            throughput_mbps=200,
            direction="consumer_to_provider",
        ),
        declared_bandwidth_mbps=100,
    )

    assert allocation.parallelism_cap == 2
    assert allocation.bandwidth_budget_mbps == 85
    assert allocation.confidence == "observed"


def test_repeated_direct_parallel_success_promotes_one_level() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-direct",
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=40,
            direction="consumer_to_provider",
        ),
        observations=[
            observation(success=True, parallelism=2, avg_mbps=80),
            observation(success=True, parallelism=2, avg_mbps=84),
        ],
    )

    assert allocation.parallelism_cap == 4
    assert allocation.effective_throughput_mbps == 80
    assert "history_promoted_to_4" in allocation.reasons


def test_parallel_failures_open_link_circuit() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-direct",
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            direction="consumer_to_provider",
        ),
        observations=[
            observation(success=False, parallelism=2),
            observation(success=False, parallelism=4),
            observation(success=True, parallelism=1, avg_mbps=50),
        ],
    )

    assert allocation.parallelism_cap == 1
    assert "parallel_failure_rate_high" in allocation.reasons
    assert "overall_failure_rate_high" in allocation.reasons


def test_https_transport_promotes_one_level_at_a_time() -> None:
    policy = TransferRatePolicy()
    snapshot = TransferLinkSnapshot(
        path_type="relay",
        rtt_ms=334,
        direction="consumer_to_provider",
    )

    cold = policy.allocate("provider-hk", snapshot=snapshot, transport_mode="https")
    two_stream = policy.allocate(
        "provider-hk",
        snapshot=snapshot,
        transport_mode="https",
        observations=[
            observation(success=True, parallelism=1, avg_mbps=20),
            observation(success=True, parallelism=1, avg_mbps=22),
        ],
    )
    four_stream = policy.allocate(
        "provider-hk",
        snapshot=snapshot,
        transport_mode="https",
        observations=[
            observation(success=True, parallelism=1, avg_mbps=20),
            observation(success=True, parallelism=1, avg_mbps=22),
            observation(success=True, parallelism=2, avg_mbps=32),
            observation(success=True, parallelism=2, avg_mbps=34),
        ],
    )

    assert (cold.parallelism_cap, two_stream.parallelism_cap, four_stream.parallelism_cap) == (
        1,
        2,
        4,
    )
    assert four_stream.path_type == "https"
    assert four_stream.network_path_type == "relay"
    assert four_stream.preferred_transport == "https"


def test_single_provider_https_policy_drives_automatic_parallelism() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-hk",
        snapshot=TransferLinkSnapshot(path_type="relay"),
        transport_mode="https",
        observations=[
            observation(success=True, parallelism=1, avg_mbps=20),
            observation(success=True, parallelism=1, avg_mbps=22),
        ],
    )
    automatic_plan = SimpleNamespace(
        strategy="single_provider_range",
        parallelism=1,
        providers=(SimpleNamespace(provider_id="provider-hk"),),
        chunks=tuple(range(8)),
    )
    assert TransferService._effective_rate_parallelism(
        automatic_plan,
        requested_parallelism=None,
        allocation=allocation,
    ) == 2
    assert TransferService._effective_rate_parallelism(
        automatic_plan,
        requested_parallelism=1,
        allocation=allocation,
    ) == 1


def test_low_effective_throughput_prevents_parallelism() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-direct",
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            direction="consumer_to_provider",
        ),
        observations=[observation(success=True, parallelism=1, avg_mbps=1.6081)],
    )

    assert allocation.parallelism_cap == 1
    assert "effective_throughput_cap" in allocation.reasons


def test_multi_provider_budget_sums_independent_single_stream_links() -> None:
    policy = TransferRatePolicy(max_parallelism=8)
    first = policy.allocate(
        "provider-a",
        observations=[observation(success=True, parallelism=1, avg_mbps=10)],
    )
    second = policy.allocate(
        "provider-b",
        observations=[observation(success=True, parallelism=1, avg_mbps=20)],
    )

    aggregate = policy.combine([first, second])

    # Consumer workers enforce per-Provider BoundedSemaphore(parallelism_cap),
    # so aggregate concurrency is the bounded sum of independent Provider caps.
    assert aggregate.parallelism_cap == 2
    assert aggregate.bandwidth_budget_mbps == 25.5
    assert aggregate.effective_throughput_mbps == 30
    assert aggregate.path_type == "unknown"
    assert aggregate.reasons == ("aggregate_provider_link_budgets",)


def test_multi_provider_combine_caps_sum_at_max_parallelism() -> None:
    policy = TransferRatePolicy(max_parallelism=6)
    first = policy.allocate(
        "provider-a",
        snapshot=TransferLinkSnapshot(path_type="direct", rtt_ms=20, direction="consumer_to_provider"),
        observations=[
            observation(success=True, parallelism=2, avg_mbps=80),
            observation(success=True, parallelism=2, avg_mbps=85),
        ],
    )
    second = policy.allocate(
        "provider-b",
        snapshot=TransferLinkSnapshot(path_type="direct", rtt_ms=25, direction="consumer_to_provider"),
        observations=[
            observation(success=True, parallelism=2, avg_mbps=90),
            observation(success=True, parallelism=2, avg_mbps=95),
        ],
    )

    assert first.parallelism_cap == 4
    assert second.parallelism_cap == 4
    aggregate = policy.combine([first, second])
    assert aggregate.parallelism_cap == 6


def test_endpoint_order_prefers_https_for_relay_or_open_circuit() -> None:
    policy = TransferRatePolicy()
    localapi = {
        "url": "http://100.96.0.6:18080/file",
        "transport_mode": "tailscale_localapi",
        "transport_security": "wireguard",
    }
    https = {
        "url": "https://provider.example/file",
        "transport_security": "tls",
    }
    relay = replace(
        policy.allocate(
            "provider-hk",
            snapshot=TransferLinkSnapshot(
                path_type="relay",
                direction="consumer_to_provider",
            ),
            transport_mode="https",
        ),
        reasons=(
            "path_https",
            "safe_https_candidate_available",
            "https_selected_for_overlay_relay",
        ),
    )

    ordered = TransferService._ordered_endpoint_candidates(
        [localapi, https],
        relay,
    )
    decision = TransferService._endpoint_order_decision(ordered, relay)

    assert ordered[0] == https
    assert decision == {
        "preferred_transport": "https",
        "preferred_path": "https",
        "reason_code": "https_selected_for_overlay_relay",
        "path_type": "https",
        "network_path_type": "relay",
        "circuit_open": False,
        "https_available": True,
        "localapi_available": True,
        "qos_guarantee": False,
    }


def test_endpoint_order_keeps_localapi_first_for_healthy_direct_path() -> None:
    policy = TransferRatePolicy()
    localapi = {
        "url": "http://100.96.0.6:18080/file",
        "transport_mode": "tailscale_localapi",
        "transport_security": "wireguard",
    }
    https = {
        "url": "https://provider.example/file",
        "transport_security": "tls",
    }
    direct = policy.allocate(
        "provider-hk",
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            direction="consumer_to_provider",
        ),
    )

    ordered = TransferService._ordered_endpoint_candidates(
        [localapi, https],
        direct,
    )

    assert ordered[0] == localapi
    assert TransferService._endpoint_order_decision(ordered, direct)[
        "reason_code"
    ] == "localapi_default"


def test_endpoint_cap_retains_https_and_localapi_transport_diversity() -> None:
    allocation = TransferRatePolicy().allocate(
        "provider-hk",
        snapshot=TransferLinkSnapshot(path_type="relay"),
        transport_mode="https",
    )
    localapi_candidates = [
        {
            "url": f"http://100.96.0.{index}:18080/file",
            "transport_mode": "tailscale_localapi",
            "transport_security": "wireguard",
        }
        for index in range(1, 10)
    ]
    https = {
        "url": "https://provider.example/file",
        "transport_security": "tls",
    }

    ordered = TransferService._ordered_endpoint_candidates(
        localapi_candidates + [https],
        allocation,
    )

    assert len(ordered) == 8
    assert ordered[0] == https
    assert any(item.get("transport_mode") == "tailscale_localapi" for item in ordered)


@pytest.mark.asyncio
async def test_history_is_attributed_by_verified_provider_evidence() -> None:
    service = TransferService.__new__(TransferService)
    provider_json = json.dumps(
        [
            {
                "provider_id": "provider-hk",
                "endpoint_candidates": [
                    {
                        "url": "http://100.96.0.6:18080/file",
                        "transport_mode": "tailscale_localapi",
                        "transport_security": "wireguard",
                        "expected_address": "100.96.0.6",
                    },
                    {
                        "url": "https://provider.example/file",
                        "transport_security": "tls",
                    },
                ],
            }
        ]
    )
    success_plan = SimpleNamespace(
        plan_id="plan-success",
        selected_providers_json=provider_json,
        parallelism=1,
    )
    failed_plan = SimpleNamespace(
        plan_id="plan-failed",
        selected_providers_json=provider_json,
        parallelism=4,
    )
    unrelated_failure = SimpleNamespace(
        plan_id="plan-control-error",
        selected_providers_json=provider_json,
        parallelism=8,
    )
    service.report_repo = SimpleNamespace(
        list_for_consumer_with_plans=AsyncMock(
            return_value=[
                (
                    SimpleNamespace(
                        success=True,
                        avg_mbps=1.6081,
                        bytes_transferred=1024 * MIB,
                        duration_ms=5_341_549,
                        metadata_json=json.dumps(
                            {
                                "chunk_count": 1,
                                "providers_used": {"chunk-a": "provider-hk"},
                                "endpoints_used": {
                                    "chunk-a": {
                                        "provider_id": "provider-hk",
                                        "candidate_index": 1,
                                        # Deliberately forged; persisted index wins.
                                        "transport_mode": "tailscale_localapi",
                                    }
                                },
                                "endpoint_failovers": [],
                            }
                        ),
                    ),
                    success_plan,
                ),
                (
                    SimpleNamespace(
                        success=False,
                        avg_mbps=0,
                        bytes_transferred=0,
                        duration_ms=5_903_288,
                        metadata_json=json.dumps(
                            {
                                "providers_failed": ["provider-hk"],
                                "endpoint_failovers": [
                                    {
                                        "provider_id": "provider-hk",
                                        "candidate_index": 0,
                                        # Deliberately forged; persisted index wins.
                                        "transport_mode": "https",
                                    }
                                ],
                            }
                        ),
                    ),
                    failed_plan,
                ),
                (
                    SimpleNamespace(
                        success=False,
                        avg_mbps=0,
                        bytes_transferred=0,
                        duration_ms=1000,
                        metadata_json=json.dumps(
                            {"providers_failed": ["provider-hk"]}
                        ),
                    ),
                    unrelated_failure,
                ),
            ]
        )
    )

    history = await service._provider_link_history(
        consumer_id="consumer-nas",
        provider_ids={"provider-hk"},
    )

    assert [
        (item.success, item.parallelism)
        for item in history["provider-hk"]["https"]
    ] == [(True, 1)]
    assert [
        (item.success, item.parallelism)
        for item in history["provider-hk"]["tailscale_localapi"]
    ] == [(False, 4)]
    assert [
        (item.success, item.parallelism)
        for item in history["provider-hk"]["unknown"]
    ] == [(False, 8)]


def test_https_success_requires_complete_clean_persisted_candidate_evidence() -> None:
    candidates = {"provider-hk": ("tailscale_localapi", "https")}
    complete = {
        "chunk_count": 2,
        "providers_used": {
            "chunk-a": "provider-hk",
            "chunk-b": "provider-hk",
        },
        "endpoints_used": {
            "chunk-a": {"candidate_index": 1, "transport_mode": "forged"},
            "chunk-b": {"candidate_index": 1, "transport_mode": "forged"},
        },
        "endpoint_failovers": [],
    }

    assert TransferService._report_transport_outcomes(
        complete,
        plan_provider_ids={"provider-hk"},
        relevant_provider_ids={"provider-hk"},
        report_success=True,
        candidate_transports=candidates,
    ) == {("provider-hk", "https"): True}

    missing_chunk = json.loads(json.dumps(complete))
    missing_chunk["endpoints_used"].pop("chunk-b")
    assert TransferService._report_transport_outcomes(
        missing_chunk,
        plan_provider_ids={"provider-hk"},
        relevant_provider_ids={"provider-hk"},
        report_success=True,
        candidate_transports=candidates,
    ) == {}

    failed_then_used = json.loads(json.dumps(complete))
    failed_then_used["endpoint_failovers"] = [
        {"provider_id": "provider-hk", "candidate_index": 1}
    ]
    assert TransferService._report_transport_outcomes(
        failed_then_used,
        plan_provider_ids={"provider-hk"},
        relevant_provider_ids={"provider-hk"},
        report_success=True,
        candidate_transports=candidates,
    ) == {("provider-hk", "https"): False}


def test_multi_provider_completion_cannot_promote_https() -> None:
    metadata = {
        "chunk_count": 2,
        "providers_used": {
            "chunk-a": "provider-a",
            "chunk-b": "provider-b",
        },
        "endpoints_used": {
            "chunk-a": {"provider_id": "provider-a", "candidate_index": 0},
            "chunk-b": {"provider_id": "provider-b", "candidate_index": 0},
        },
        "endpoint_failovers": [],
    }

    assert TransferService._report_transport_outcomes(
        metadata,
        plan_provider_ids={"provider-a", "provider-b"},
        relevant_provider_ids={"provider-a", "provider-b"},
        report_success=True,
        candidate_transports={"provider-a": ("https",), "provider-b": ("https",)},
    ) == {}


@pytest.mark.asyncio
async def test_relay_with_safe_https_uses_transport_specific_promotion() -> None:
    service = TransferService.__new__(TransferService)
    service._provider_link_history = AsyncMock(
        return_value={
            "provider-hk": {
                "tailscale_localapi": (
                    observation(success=False, parallelism=2),
                    observation(success=False, parallelism=4),
                ),
                "https": (
                    observation(success=True, parallelism=1, avg_mbps=20),
                    observation(success=True, parallelism=1, avg_mbps=22),
                ),
            }
        }
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="relay",
            rtt_ms=334,
            direction="consumer_to_provider",
        )
    )
    inventory = SimpleNamespace(
        provider_id="provider-hk",
        metadata_json="{}",
        endpoint_hint="https://provider.example/agent/files/object",
        max_bandwidth_mbps=100,
    )
    selected = (
        SimpleNamespace(
            inventory=inventory,
            node=SimpleNamespace(free_bandwidth_mbps=100),
        ),
    )

    allocations = await service._allocate_provider_link_rates(
        consumer_id="consumer-nas",
        selected=selected,
        policy=TransferRatePolicy(),
    )
    allocation = allocations["provider-hk"]

    assert allocation.preferred_transport == "https"
    assert allocation.path_type == "https"
    assert allocation.network_path_type == "relay"
    assert allocation.parallelism_cap == 2
    assert allocation.bandwidth_budget_mbps == 17
    assert "https_selected_for_localapi_circuit" in allocation.reasons
    decision = TransferService._endpoint_order_decision(
        [
            {
                "url": "http://100.96.0.6:18080/file",
                "transport_mode": "tailscale_localapi",
                "transport_security": "wireguard",
            },
            {
                "url": "https://provider.example/file",
                "transport_security": "tls",
            },
        ],
        allocation,
    )
    assert decision["preferred_transport"] == "https"
    assert decision["preferred_path"] == "https"
    assert decision["network_path_type"] == "relay"
    assert decision["reason_code"] == "https_selected_for_localapi_circuit"
    assert decision["circuit_open"] is True


@pytest.mark.asyncio
async def test_current_hk_without_safe_https_remains_single_stream() -> None:
    service = TransferService.__new__(TransferService)
    service._provider_link_history = AsyncMock(
        return_value={
            "provider-hk": {
                "tailscale_localapi": (
                    observation(
                        success=True,
                        parallelism=1,
                        avg_mbps=1.6081,
                        size_mib=1024,
                    ),
                    observation(success=False, parallelism=2),
                    observation(success=False, parallelism=4),
                    observation(success=False, parallelism=8),
                )
            }
        }
    )
    service._consumer_link_snapshot = AsyncMock(return_value=TransferLinkSnapshot())
    selected = (
        SimpleNamespace(
            inventory=SimpleNamespace(
                provider_id="provider-hk",
                metadata_json="{}",
                endpoint_hint="http://100.96.0.6:18080/agent/files/object",
                max_bandwidth_mbps=1000,
            ),
            node=SimpleNamespace(free_bandwidth_mbps=1000),
        ),
    )

    allocation = (
        await service._allocate_provider_link_rates(
            consumer_id="consumer-nas",
            selected=selected,
            policy=TransferRatePolicy(),
        )
    )["provider-hk"]

    assert allocation.preferred_transport == "tailscale_localapi"
    assert allocation.path_type == "unknown"
    assert allocation.parallelism_cap == 1
    assert allocation.bandwidth_budget_mbps == pytest.approx(1.3669)
    assert "safe_https_candidate_unavailable" in allocation.reasons


@pytest.mark.asyncio
async def test_healthy_direct_link_keeps_localapi_with_https_available() -> None:
    service = TransferService.__new__(TransferService)
    service._provider_link_history = AsyncMock(return_value={"provider-hk": {}})
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=30,
            direction="consumer_to_provider",
        )
    )
    selected = (
        SimpleNamespace(
            inventory=SimpleNamespace(
                provider_id="provider-hk",
                metadata_json="{}",
                endpoint_hint="https://provider.example/agent/files/object",
                max_bandwidth_mbps=100,
            ),
            node=SimpleNamespace(free_bandwidth_mbps=100),
        ),
    )

    allocation = (
        await service._allocate_provider_link_rates(
            consumer_id="consumer-nas",
            selected=selected,
            policy=TransferRatePolicy(),
        )
    )["provider-hk"]

    assert allocation.preferred_transport == "tailscale_localapi"
    assert allocation.path_type == "direct"
    assert allocation.parallelism_cap == 2
    assert "localapi_selected_for_healthy_direct" in allocation.reasons


@pytest.mark.asyncio
async def test_https_circuit_falls_back_to_serial_localapi() -> None:
    service = TransferService.__new__(TransferService)
    recent = datetime.utcnow() - timedelta(minutes=5)
    service._provider_link_history = AsyncMock(
        return_value={
            "provider-hk": {
                "https": (
                    observation(success=False, parallelism=1, observed_at=recent),
                    observation(success=False, parallelism=1, observed_at=recent),
                )
            }
        }
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="relay",
            rtt_ms=334,
            direction="consumer_to_provider",
        )
    )
    selected = (
        SimpleNamespace(
            inventory=SimpleNamespace(
                provider_id="provider-hk",
                metadata_json="{}",
                endpoint_hint="https://provider.example/agent/files/object",
                max_bandwidth_mbps=100,
            ),
            node=SimpleNamespace(free_bandwidth_mbps=100),
        ),
    )

    allocation = (
        await service._allocate_provider_link_rates(
            consumer_id="consumer-nas",
            selected=selected,
            policy=TransferRatePolicy(),
        )
    )["provider-hk"]

    assert allocation.preferred_transport == "tailscale_localapi"
    assert allocation.network_path_type == "relay"
    assert allocation.parallelism_cap == 1
    assert "https_circuit_open_localapi_fallback" in allocation.reasons
    decision = TransferService._endpoint_order_decision(
        [
            {
                "url": "https://provider.example/file",
                "transport_security": "tls",
            },
            {
                "url": "http://100.96.0.6:18080/file",
                "transport_mode": "tailscale_localapi",
                "transport_security": "wireguard",
            },
        ],
        allocation,
    )
    assert decision["preferred_transport"] == "tailscale_localapi"
    assert decision["reason_code"] == "https_circuit_open_localapi_fallback"


@pytest.mark.asyncio
async def test_https_circuit_enters_timed_single_stream_half_open() -> None:
    service = TransferService.__new__(TransferService)
    expired = datetime.utcnow() - timedelta(minutes=20)
    service._provider_link_history = AsyncMock(
        return_value={
            "provider-hk": {
                "https": (
                    observation(success=False, parallelism=1, observed_at=expired),
                    observation(success=False, parallelism=1, observed_at=expired),
                )
            }
        }
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="relay",
            direction="consumer_to_provider",
        )
    )
    selected = (
        SimpleNamespace(
            inventory=SimpleNamespace(
                provider_id="provider-hk",
                metadata_json="{}",
                endpoint_hint="https://provider.example/agent/files/object",
                max_bandwidth_mbps=100,
            ),
            node=SimpleNamespace(free_bandwidth_mbps=100),
        ),
    )

    allocation = (
        await service._allocate_provider_link_rates(
            consumer_id="consumer-nas",
            selected=selected,
            policy=TransferRatePolicy(),
        )
    )["provider-hk"]

    assert allocation.preferred_transport == "https"
    assert allocation.parallelism_cap == 1
    assert "https_timed_half_open_single_stream" in allocation.reasons
    decision = TransferService._endpoint_order_decision(
        [
            {
                "url": "http://100.96.0.6:18080/file",
                "transport_mode": "tailscale_localapi",
                "transport_security": "wireguard",
            },
            {
                "url": "https://provider.example/file",
                "transport_security": "tls",
            },
        ],
        allocation,
    )
    assert decision["preferred_transport"] == "https"
    assert decision["reason_code"] == "https_timed_half_open_single_stream"


def test_https_half_open_timer_resets_from_latest_failure() -> None:
    now = datetime.utcnow()
    observations = (
        observation(
            success=False,
            parallelism=1,
            observed_at=now - timedelta(hours=1),
        ),
        observation(
            success=False,
            parallelism=1,
            observed_at=now - timedelta(minutes=5),
        ),
    )

    assert TransferService._https_half_open_due(observations, now=now) is False


def test_https_half_open_interval_defaults_to_fifteen_minutes() -> None:
    assert settings.transfer.link_transport_half_open_seconds == 900


@pytest.mark.asyncio
async def test_link_snapshot_uses_consumer_direction_only() -> None:
    service = TransferService.__new__(TransferService)
    service.network_repo = SimpleNamespace(link_for_pair=AsyncMock(return_value=None))

    snapshot = await service._consumer_link_snapshot(
        consumer_id="consumer-nas",
        provider_id="provider-hk",
    )

    assert snapshot.path_type == "unknown"
    assert snapshot.direction == "unobserved"
    assert service.network_repo.link_for_pair.await_args_list == [
        call("consumer-nas", "provider-hk")
    ]


@pytest.mark.asyncio
async def test_plan_preview_exposes_aggregate_rate_allocation() -> None:
    service = TransferService.__new__(TransferService)
    request = SimpleNamespace(
        request_id="request-hk",
        content_hash="sha256:" + "a" * 64,
        consumer_id="consumer-nas",
    )
    manifest = SimpleNamespace(size_bytes=1024 * MIB)
    allocation = TransferRatePolicy().allocate(
        "provider-hk",
        snapshot=TransferLinkSnapshot(
            path_type="relay",
            rtt_ms=334,
            direction="consumer_to_provider",
        ),
        observations=[
            observation(success=True, parallelism=1, avg_mbps=1.6081),
            observation(success=False, parallelism=2),
            observation(success=False, parallelism=4),
            observation(success=False, parallelism=8),
        ],
    )
    plan = SimpleNamespace(
        requested_offset=0,
        requested_length=1024 * MIB,
        strategy="single_provider_range",
        providers=(SimpleNamespace(provider_id="provider-hk"),),
        chunk_size=32 * MIB,
        chunks=tuple(range(32)),
        parallelism=1,
        reason="link-rate policy path=relay",
    )
    service.request_repo = SimpleNamespace(
        get_by_request_id=AsyncMock(return_value=request)
    )
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service._require_manifest_access = AsyncMock()
    service._build_transfer_decision = AsyncMock(
        return_value=SimpleNamespace(
            manifest=manifest,
            plan=plan,
            aggregate_rate_allocation=allocation,
        )
    )

    preview = await service.preview_download_plan("request-hk")

    assert preview.parallelism == 1
    assert preview.rate_allocation["path_type"] == "relay"
    assert preview.rate_allocation["preferred_path"] == "relay"
    assert preview.rate_allocation["network_path_type"] == "relay"
    assert preview.rate_allocation["preferred_transport"] == "tailscale_localapi"
    assert preview.rate_allocation["parallelism_cap"] == 1
    assert preview.rate_allocation["bandwidth_budget_mbps"] == pytest.approx(1.3669)
    assert preview.rate_allocation["confidence"] == "measured"
    assert preview.rate_allocation["qos_guarantee"] is False


def test_multi_provider_completion_with_measured_rates_attributes_each_provider() -> None:
    metadata = {
        "chunk_count": 2,
        "providers_used": {
            "chunk-a": "provider-a",
            "chunk-b": "provider-b",
        },
        "endpoints_used": {
            "chunk-a": {"provider_id": "provider-a", "candidate_index": 0},
            "chunk-b": {"provider_id": "provider-b", "candidate_index": 0},
        },
        "endpoint_failovers": [],
        "scheduler": {
            "provider_rates_mbps": {
                "provider-a": 42.5,
                "provider-b": 11.2,
            }
        },
    }
    assert TransferService._report_transport_outcomes(
        metadata,
        plan_provider_ids={"provider-a", "provider-b"},
        relevant_provider_ids={"provider-a", "provider-b"},
        report_success=True,
        candidate_transports={"provider-a": ("https",), "provider-b": ("https",)},
    ) == {("provider-a", "https"): True, ("provider-b", "https"): True}


def test_aggregate_https_stream_budget_caps_ten_node_fanout() -> None:
    policy = TransferRatePolicy(https_cold_start_parallelism=4, max_aggregate_https_streams=16)
    three = [policy.allocate(f"p-{i}", transport_mode="https") for i in range(3)]
    ten = [policy.allocate(f"p-{i}", transport_mode="https") for i in range(10)]
    assert policy.combine(three).parallelism_cap == 12
    assert policy.combine(ten).parallelism_cap == 16
