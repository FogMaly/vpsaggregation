from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.provider_selection_service import ProviderSelectionService
from app.services.transfer_planner import MIB, SizeAwareTransferPlanner, TransferProvider
from app.services.transfer_rate_policy import (
    TransferLinkObservation,
    TransferLinkSnapshot,
    TransferRatePolicy,
)
from app.services.transfer_service import TransferService, _TransferDecision
from app.core.config import settings
from app.services.file_access_service import TransferAuthorizationError


def _observation(
    rate: float,
    *,
    success: bool = True,
    size_mib: int = 32,
    observed_at: datetime,
    duration_ms: int = 60_000,
) -> TransferLinkObservation:
    return TransferLinkObservation(
        success=success,
        parallelism=1,
        avg_mbps=rate if success else None,
        bytes_transferred=size_mib * MIB if success else 0,
        duration_ms=duration_ms,
        observed_at=observed_at,
    )


def _candidate(
    provider_id: str,
    *,
    priority: int,
    score: float = 0.8,
) -> SimpleNamespace:
    priority_contribution = min(max(priority, 0), 100) / 100 * 0.05
    return SimpleNamespace(
        inventory=SimpleNamespace(
            provider_id=provider_id,
            inventory_id=f"inventory-{provider_id}",
            protocols="http_range",
            metadata_json="{}",
            endpoint_hint=None,
            max_bandwidth_mbps=10_000,
        ),
        node=SimpleNamespace(
            node_id=provider_id,
            priority=priority,
            free_bandwidth_mbps=0,
        ),
        score=score + priority_contribution,
        reason="eligible",
        score_breakdown={
            "components": {
                "priority": {"contribution": priority_contribution},
            }
        },
    )


def _allocation(
    provider_id: str,
    observations: tuple[TransferLinkObservation, ...],
    *,
    probe_success: bool = True,
) -> object:
    return TransferRatePolicy().allocate(
        provider_id,
        snapshot=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=40,
            packet_loss_pct=0,
            successful=probe_success,
            direction="consumer_to_provider",
        ),
        observations=observations,
    )


def test_manual_priority_cannot_promote_an_unmeasured_provider() -> None:
    now = datetime.utcnow()
    measured = _candidate("measured", priority=0)
    unmeasured = _candidate("unmeasured", priority=100, score=1.0)
    measured_history = (_observation(20, observed_at=now),)
    allocations = {
        "measured": _allocation("measured", measured_history),
        "unmeasured": _allocation("unmeasured", ()),
    }

    ranked, evidence = TransferService._rank_provider_primary_candidates(
        [unmeasured, measured],
        allocations=allocations,
        history={
            "measured": {"tailscale_localapi": measured_history},
            "unmeasured": {},
        },
        now=now,
    )

    assert [item.inventory.provider_id for item in ranked] == [
        "measured",
        "unmeasured",
    ]
    assert evidence["measured"].tier == "measured_healthy"
    assert evidence["unmeasured"].tier == "path_observed"


def test_manual_priority_applies_inside_measured_healthy_tier() -> None:
    now = datetime.utcnow()
    preferred = _candidate("preferred", priority=100, score=0.5)
    faster = _candidate("faster", priority=0, score=1.0)
    preferred_history = (_observation(40, observed_at=now),)
    faster_history = (_observation(80, observed_at=now),)

    ranked, evidence = TransferService._rank_provider_primary_candidates(
        [faster, preferred],
        allocations={
            "preferred": _allocation("preferred", preferred_history),
            "faster": _allocation("faster", faster_history),
        },
        history={
            "preferred": {"tailscale_localapi": preferred_history},
            "faster": {"tailscale_localapi": faster_history},
        },
        now=now,
    )

    assert [item.inventory.provider_id for item in ranked] == [
        "preferred",
        "faster",
    ]
    assert evidence["preferred"].measured_healthy is True
    assert evidence["faster"].measured_healthy is True


def test_failed_fresh_probe_demotes_a_measured_high_priority_provider() -> None:
    now = datetime.utcnow()
    preferred = _candidate("preferred", priority=100)
    healthy = _candidate("healthy", priority=0)
    preferred_history = (_observation(80, observed_at=now),)
    healthy_history = (_observation(20, observed_at=now),)

    ranked, evidence = TransferService._rank_provider_primary_candidates(
        [preferred, healthy],
        allocations={
            "preferred": _allocation(
                "preferred",
                preferred_history,
                probe_success=False,
            ),
            "healthy": _allocation("healthy", healthy_history),
        },
        history={
            "preferred": {"tailscale_localapi": preferred_history},
            "healthy": {"tailscale_localapi": healthy_history},
        },
        now=now,
    )

    assert [item.inventory.provider_id for item in ranked] == [
        "healthy",
        "preferred",
    ]
    assert evidence["preferred"].tier == "unhealthy"
    assert "latest_link_probe_failed" in evidence["preferred"].reasons


def test_stale_transport_sample_cannot_activate_manual_priority() -> None:
    now = datetime.utcnow()
    stale = _candidate("stale", priority=100, score=1.0)
    measured = _candidate("measured", priority=0, score=0.5)
    stale_history = (_observation(100, observed_at=now - timedelta(hours=1)),)
    measured_history = (_observation(10, observed_at=now),)

    ranked, evidence = TransferService._rank_provider_primary_candidates(
        [stale, measured],
        allocations={
            "stale": _allocation("stale", stale_history),
            "measured": _allocation("measured", measured_history),
        },
        history={
            "stale": {"tailscale_localapi": stale_history},
            "measured": {"tailscale_localapi": measured_history},
        },
        now=now,
    )

    assert ranked[0].inventory.provider_id == "measured"
    assert evidence["stale"].measured_healthy is False


def test_fast_32_mib_canary_is_valid_goodput_evidence() -> None:
    now = datetime.utcnow()
    candidate = _candidate("fast", priority=100)
    history = (
        _observation(2000, observed_at=now, duration_ms=150),
    )
    allocation = _allocation("fast", history)

    ranked, evidence = TransferService._rank_provider_primary_candidates(
        [candidate],
        allocations={"fast": allocation},
        history={"fast": {"tailscale_localapi": history}},
        now=now,
    )

    assert ranked[0].inventory.provider_id == "fast"
    assert evidence["fast"].measured_healthy is True
    assert allocation.effective_throughput_mbps == 2000


def test_zero_live_bandwidth_never_falls_through_to_nominal_capacity() -> None:
    node = SimpleNamespace(free_bandwidth_mbps=0)
    inventory = SimpleNamespace(max_bandwidth_mbps=10_000)

    assert TransferService._provider_declared_bandwidth(node, inventory) is None
    assert ProviderSelectionService._provider_bandwidth(inventory, node) == 0


@pytest.mark.asyncio
async def test_configured_policy_preserves_gb_nl_us_hk_source_tiers() -> None:
    """GB stays first while NL/US are measured candidates and HK is fallback."""
    gb = _candidate("gb-primary", priority=50)
    nl = _candidate("nl-candidate", priority=100)
    us_cc = _candidate("us-cc-candidate", priority=10)
    hk = _candidate("hk-emergency", priority=0)
    service = TransferService.__new__(TransferService)
    primary_provider_ids = TransferService._ordered_provider_ids(
        "gb-primary, nl-candidate, us-cc-candidate"
    )
    fallback_provider_ids = TransferService._ordered_provider_ids(
        "hk-emergency"
    )

    assert primary_provider_ids == (
        "gb-primary",
        "nl-candidate",
        "us-cc-candidate",
    )
    assert fallback_provider_ids == ("hk-emergency",)

    ordered = await service._configured_primary_candidates(
        # Deliberately reverse the scorer order. The explicit policy must win.
        [hk, us_cc, nl, gb],
        allocations={},
        evidence={
            "gb-primary": SimpleNamespace(measured_healthy=True),
            "nl-candidate": SimpleNamespace(measured_healthy=True),
            "us-cc-candidate": SimpleNamespace(measured_healthy=True),
        },
        primary_provider_ids=primary_provider_ids,
        fallback_provider_ids=fallback_provider_ids,
        require_configured_primary=True,
        link_canary=False,
        consumer_id="consumer",
        trust_domain="default",
    )

    assert [item.inventory.provider_id for item in ordered] == [
        "gb-primary",
        "nl-candidate",
        "us-cc-candidate",
        "hk-emergency",
    ]
    plan = SizeAwareTransferPlanner(max_providers=4).plan(
        file_size=1024 * MIB,
        providers=[
            TransferProvider(item.inventory.provider_id)
            for item in ordered
        ],
        primary_provider_limit=1,
    )
    assert {chunk.provider_id for chunk in plan.chunks} == {"gb-primary"}
    assert all(
        chunk.alternate_provider_ids
        == ("nl-candidate", "us-cc-candidate", "hk-emergency")
        for chunk in plan.chunks
    )

    nl_takeover = await service._configured_primary_candidates(
        [hk, us_cc, nl, gb],
        allocations={},
        evidence={
            "gb-primary": SimpleNamespace(measured_healthy=False),
            "nl-candidate": SimpleNamespace(measured_healthy=True),
            "us-cc-candidate": SimpleNamespace(measured_healthy=True),
        },
        primary_provider_ids=primary_provider_ids,
        fallback_provider_ids=fallback_provider_ids,
        require_configured_primary=True,
        link_canary=False,
        consumer_id="consumer",
        trust_domain="default",
    )
    assert [item.inventory.provider_id for item in nl_takeover] == [
        "nl-candidate",
        "us-cc-candidate",
        "hk-emergency",
    ]


@pytest.mark.asyncio
async def test_build_decision_uses_one_primary_and_primary_only_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "primary_provider_ids", "preferred")
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "fallback")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    now = datetime.utcnow()
    preferred = _candidate("preferred", priority=100)
    fallback = _candidate("fallback", priority=0)
    preferred_history = (_observation(50, observed_at=now),)
    fallback_history = (_observation(20, observed_at=now),)
    histories = {
        "preferred": {"tailscale_localapi": preferred_history},
        "fallback": {"tailscale_localapi": fallback_history},
    }
    content_hash = "sha256:" + "a" * 64
    manifest = SimpleNamespace(
        content_hash=content_hash,
        size_bytes=1024 * MIB,
        chunk_size=None,
        chunk_hashes_json=None,
    )
    request = SimpleNamespace(
        content_hash=content_hash,
        consumer_id="consumer",
        constraints_json=None,
        requested_offset=0,
        requested_length=None,
        max_parallelism=None,
    )
    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.inventory_repo = SimpleNamespace(
        list_available_for_content=AsyncMock(
            return_value=[preferred.inventory, fallback.inventory]
        )
    )
    service.provider_selector = SimpleNamespace(
        parse_constraints=lambda _raw: {},
        score_inventory=AsyncMock(return_value=[fallback, preferred]),
    )
    service._require_consumer_data_plane = AsyncMock()
    service._require_provider_domain_membership = AsyncMock()
    service._apply_active_strategy = AsyncMock()
    service._provider_link_history = AsyncMock(return_value=histories)
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=40,
            packet_loss_pct=0,
            successful=True,
            direction="consumer_to_provider",
        )
    )

    decision = await service._build_transfer_decision(request)

    assert decision.primary_provider_ids == frozenset({"preferred"})
    assert [item.inventory.provider_id for item in decision.selected] == [
        "preferred",
        "fallback",
    ]
    assert {chunk.provider_id for chunk in decision.plan.chunks} == {"preferred"}
    assert all(
        chunk.alternate_provider_ids == ("fallback",)
        for chunk in decision.plan.chunks
    )
    assert decision.aggregate_rate_allocation is not None
    assert decision.aggregate_rate_allocation.effective_throughput_mbps == 50
    assert decision.aggregate_rate_allocation.bandwidth_budget_mbps == 42.5
    assert decision.rate_allocations["fallback"].effective_throughput_mbps == 20

    preferred.inventory.protocols = "full_get"
    with pytest.raises(
        RuntimeError,
        match="Configured primary cannot serve",
    ):
        await service._build_transfer_decision(request)


@pytest.mark.asyncio
async def test_large_plan_fails_closed_without_fresh_transport_goodput(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "primary_provider_ids", "unmeasured")
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "fallback")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    candidate = _candidate("unmeasured", priority=100)
    fallback = _candidate("fallback", priority=0)
    now = datetime.utcnow()
    fallback_history = (_observation(20, observed_at=now),)
    content_hash = "sha256:" + "c" * 64
    manifest = SimpleNamespace(
        content_hash=content_hash,
        size_bytes=1024 * MIB,
        chunk_size=None,
        chunk_hashes_json=None,
    )
    request = SimpleNamespace(
        content_hash=content_hash,
        consumer_id="consumer",
        constraints_json=None,
        requested_offset=0,
        requested_length=None,
        max_parallelism=None,
    )
    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.inventory_repo = SimpleNamespace(
        list_available_for_content=AsyncMock(
            return_value=[candidate.inventory, fallback.inventory]
        )
    )
    service.provider_selector = SimpleNamespace(
        parse_constraints=lambda _raw: {},
        score_inventory=AsyncMock(return_value=[fallback, candidate]),
    )
    service._require_consumer_data_plane = AsyncMock()
    service._require_provider_domain_membership = AsyncMock()
    service._apply_active_strategy = AsyncMock()
    service._provider_link_history = AsyncMock(
        return_value={
            "unmeasured": {},
            "fallback": {"tailscale_localapi": fallback_history},
        }
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            successful=True,
            direction="consumer_to_provider",
        )
    )

    with pytest.raises(RuntimeError, match="fresh healthy transport"):
        await service._build_transfer_decision(request)


def _canary_build_context(
    *,
    requested_length: int,
    max_parallelism: int | None,
) -> tuple[TransferService, SimpleNamespace]:
    candidate = _candidate("canary-primary", priority=100)
    content_hash = "sha256:" + "d" * 64
    manifest = SimpleNamespace(
        content_hash=content_hash,
        size_bytes=1024 * MIB,
        chunk_size=None,
        chunk_hashes_json=None,
        trust_domain="default",
    )
    request = SimpleNamespace(
        content_hash=content_hash,
        consumer_id="consumer",
        constraints_json=json.dumps(
            {"target_region": "GB", "link_canary": True}
        ),
        requested_offset=0,
        requested_length=requested_length,
        max_parallelism=max_parallelism,
    )
    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.inventory_repo = SimpleNamespace(
        list_available_for_content=AsyncMock(return_value=[candidate.inventory])
    )
    service.provider_selector = SimpleNamespace(
        parse_constraints=lambda raw: json.loads(raw),
        score_inventory=AsyncMock(return_value=[candidate]),
    )
    service._require_consumer_data_plane = AsyncMock()
    service._require_provider_domain_membership = AsyncMock()
    service._apply_active_strategy = AsyncMock()
    service._provider_link_history = AsyncMock(
        return_value={"canary-primary": {}}
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            # Long-distance RTT must keep the canary at one stream, not block
            # the first bounded goodput measurement.
            rtt_ms=400,
            packet_loss_pct=0,
            successful=True,
            direction="consumer_to_provider",
        )
    )
    service._headscale_identity_binding = AsyncMock(
        return_value=SimpleNamespace(
            provider_peer_id="1",
            consumer_peer_id="2",
            provider_addresses=("100.64.0.1",),
        )
    )
    return service, request


@pytest.mark.asyncio
async def test_primary_fallback_overlap_fails_closed_before_hk_can_be_promoted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, request = _canary_build_context(
        requested_length=MIB,
        max_parallelism=1,
    )
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(
        settings.transfer,
        "fallback_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)

    with pytest.raises(
        RuntimeError,
        match="cannot be both primary and fallback",
    ):
        await service._build_transfer_decision(request)

    service._provider_link_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_link_canary_bootstraps_one_provider_one_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "fallback")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )

    decision = await service._build_transfer_decision(request)

    assert decision.primary_provider_ids == frozenset({"canary-primary"})
    assert [item.inventory.provider_id for item in decision.selected] == [
        "canary-primary"
    ]
    assert decision.plan.parallelism == 1
    assert decision.primary_evidence["canary-primary"].measured_healthy is False
    service._headscale_identity_binding.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rtt_ms", "jitter_ms"),
    [(300, 10), (40, 120)],
)
async def test_link_canary_allows_high_latency_or_jitter_at_one_stream(
    monkeypatch: pytest.MonkeyPatch,
    rtt_ms: float,
    jitter_ms: float,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=rtt_ms,
            jitter_ms=jitter_ms,
            packet_loss_pct=0,
            successful=True,
            direction="consumer_to_provider",
        )
    )

    decision = await service._build_transfer_decision(request)

    assert decision.primary_provider_ids == frozenset({"canary-primary"})
    assert decision.plan.parallelism == 1


@pytest.mark.asyncio
async def test_link_canary_can_remeasure_after_prior_transport_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )
    now = datetime.utcnow()
    failures = (
        _observation(0, success=False, observed_at=now),
        _observation(0, success=False, observed_at=now),
    )
    service._provider_link_history = AsyncMock(
        return_value={
            "canary-primary": {"tailscale_localapi": failures},
        }
    )

    decision = await service._build_transfer_decision(request)

    assert decision.plan.parallelism == 1
    assert "overall_failure_rate_high" in decision.rate_allocations[
        "canary-primary"
    ].reasons


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probe_success", "packet_loss_pct"),
    [(False, 0), (True, 2)],
)
async def test_link_canary_rejects_failed_or_lossy_probe(
    monkeypatch: pytest.MonkeyPatch,
    probe_success: bool,
    packet_loss_pct: float,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            rtt_ms=40,
            jitter_ms=10,
            packet_loss_pct=packet_loss_pct,
            successful=probe_success,
            direction="consumer_to_provider",
        )
    )

    with pytest.raises(RuntimeError, match="fresh healthy Consumer link probe"):
        await service._build_transfer_decision(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_length", "max_parallelism", "message"),
    [
        (32 * MIB + 1, 1, "at most 32 MiB"),
        (32 * MIB, 2, "one stream"),
        (32 * MIB, None, "one stream"),
    ],
)
async def test_link_canary_rejects_oversize_or_parallel_requests(
    monkeypatch: pytest.MonkeyPatch,
    requested_length: int,
    max_parallelism: int | None,
    message: str,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=requested_length,
        max_parallelism=max_parallelism,
    )

    with pytest.raises(RuntimeError, match=message):
        await service._build_transfer_decision(request)


@pytest.mark.asyncio
async def test_link_canary_without_bound_identity_stays_unplanned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )
    service._headscale_identity_binding = AsyncMock(
        side_effect=TransferAuthorizationError("identity missing")
    )

    with pytest.raises(RuntimeError, match="bound Provider and Consumer identities"):
        await service._build_transfer_decision(request)


@pytest.mark.asyncio
async def test_link_canary_rejects_failed_probe_before_identity_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings.transfer,
        "primary_provider_ids",
        "canary-primary",
    )
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", True)
    service, request = _canary_build_context(
        requested_length=32 * MIB,
        max_parallelism=1,
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot(
            path_type="direct",
            packet_loss_pct=5,
            successful=False,
            direction="consumer_to_provider",
        )
    )

    with pytest.raises(RuntimeError, match="fresh healthy Consumer link probe"):
        await service._build_transfer_decision(request)
    service._headscale_identity_binding.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfigured_default_keeps_legacy_multi_primary_planning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "primary_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", False)
    first = _candidate("first", priority=0)
    second = _candidate("second", priority=0)
    content_hash = "sha256:" + "e" * 64
    manifest = SimpleNamespace(
        content_hash=content_hash,
        size_bytes=1024 * MIB,
        chunk_size=None,
        chunk_hashes_json=None,
    )
    request = SimpleNamespace(
        content_hash=content_hash,
        consumer_id="consumer",
        constraints_json=None,
        requested_offset=0,
        requested_length=None,
        max_parallelism=None,
    )
    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.inventory_repo = SimpleNamespace(
        list_available_for_content=AsyncMock(
            return_value=[first.inventory, second.inventory]
        )
    )
    service.provider_selector = SimpleNamespace(
        parse_constraints=lambda _raw: {},
        score_inventory=AsyncMock(return_value=[first, second]),
    )
    service._require_consumer_data_plane = AsyncMock()
    service._require_provider_domain_membership = AsyncMock()
    service._apply_active_strategy = AsyncMock()
    service._provider_link_history = AsyncMock(
        return_value={"first": {}, "second": {}}
    )
    service._consumer_link_snapshot = AsyncMock(
        return_value=TransferLinkSnapshot()
    )

    decision = await service._build_transfer_decision(request)

    assert decision.plan.strategy == "multi_provider_range"
    assert decision.primary_provider_ids == frozenset({"first", "second"})


@pytest.mark.asyncio
async def test_persisted_provider_payload_marks_primary_and_fallback() -> None:
    providers = [
        TransferProvider("preferred"),
        TransferProvider("fallback"),
    ]
    plan = SizeAwareTransferPlanner().plan(
        file_size=128 * MIB,
        providers=providers,
        primary_provider_limit=1,
    )
    selected = tuple(
        _candidate(provider.provider_id, priority=100 if index == 0 else 0)
        for index, provider in enumerate(plan.providers)
    )
    decision = _TransferDecision(
        manifest=SimpleNamespace(
            size_bytes=128 * MIB,
            trust_domain="default",
        ),
        plan=plan,
        selected=selected,
        rate_allocations={},
        primary_provider_ids=frozenset({"preferred"}),
        primary_evidence={},
    )
    request = SimpleNamespace(
        request_id="request",
        consumer_id="consumer",
        content_hash="sha256:" + "b" * 64,
    )
    now = datetime.utcnow()

    async def create_plan(**values):
        return SimpleNamespace(
            id=1,
            attempt_count=0,
            claimed_by=None,
            lease_expires_at=None,
            started_at=None,
            completed_at=None,
            cancelled_at=None,
            created_at=now,
            updated_at=now,
            **values,
        )

    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=decision.manifest)
    )
    service._require_manifest_access = AsyncMock()
    service._require_consumer_data_plane = AsyncMock()
    service._build_transfer_decision = AsyncMock(return_value=decision)
    service._provider_endpoint_candidates = AsyncMock(
        side_effect=lambda _inventory, node, *_args, **_kwargs: [
            {
                "url": f"https://{node.node_id}.example/file",
                "transport_security": "tls",
            }
        ]
    )
    service.plan_repo = SimpleNamespace(create=AsyncMock(side_effect=create_plan))
    service.chunk_repo = SimpleNamespace(create=AsyncMock())
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())

    await service._create_download_plan_for_request(request)

    payload = json.loads(
        service.plan_repo.create.await_args.kwargs["selected_providers_json"]
    )
    assert [(item["provider_id"], item["scheduling_role"]) for item in payload] == [
        ("preferred", "primary"),
        ("fallback", "fallback"),
    ]


def test_fallback_only_plan_success_still_records_primary_transport_history() -> None:
    metadata = {
        "chunk_count": 2,
        "providers_used": {
            "chunk-a": "preferred",
            "chunk-b": "preferred",
        },
        "endpoints_used": {
            "chunk-a": {"provider_id": "preferred", "candidate_index": 0},
            "chunk-b": {"provider_id": "preferred", "candidate_index": 0},
        },
        "endpoint_failovers": [],
    }

    assert TransferService._report_transport_outcomes(
        metadata,
        plan_provider_ids={"preferred", "fallback"},
        relevant_provider_ids={"preferred", "fallback"},
        report_success=True,
        candidate_transports={
            "preferred": ("tailscale_localapi",),
            "fallback": ("tailscale_localapi",),
        },
    ) == {("preferred", "tailscale_localapi"): True}
