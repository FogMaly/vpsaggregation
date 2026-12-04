"""Unit tests for orthogonal node traffic-mode + tier policy and fail-closed scheduling."""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.enums import NodeStatus
from app.core.node_tier_policy import (
    NodeTierPolicy,
    is_premium_node,
    parse_node_tier_policy,
    resolve_request_max_node_tier,
)
from app.services.provider_selection_service import ProviderSelectionService
from app.services.transfer_planner import MIB
from app.services.transfer_service import TransferService


def _node(
    node_id: str,
    *,
    tags: str | None = None,
    free_bandwidth_mbps: float = 500.0,
    rtt_ms: float = 20.0,
    priority: int = 0,
    region: str = "US",
    status: NodeStatus = NodeStatus.HEALTHY,
) -> SimpleNamespace:
    return SimpleNamespace(
        node_id=node_id,
        name=node_id,
        ip_address="198.51.100.10",
        region=region,
        status=status,
        free_bandwidth_mbps=free_bandwidth_mbps,
        rtt_ms=rtt_ms,
        priority=priority,
        role="worker",
        roles="provider",
        tags=tags,
    )


def _inventory(
    provider_id: str,
    *,
    current_load: float = 0.1,
    max_bandwidth_mbps: float | None = None,
    reputation_score: float = 1.0,
) -> SimpleNamespace:
    return SimpleNamespace(
        inventory_id=f"inv_{provider_id}",
        provider_id=provider_id,
        content_hash="sha256:" + "a" * 64,
        protocols="http_range",
        status="available",
        expires_at=None,
        cooldown_until=None,
        current_load=current_load,
        max_bandwidth_mbps=max_bandwidth_mbps,
        reputation_score=reputation_score,
        last_failure_at=None,
        declared_release_sha256="a" * 64,
        declared_process_id=100,
        declared_process_started_at_unix=1700000000,
        declared_sequence=1,
        metadata_json="{}",
        endpoint_hint=f"https://{provider_id}.example.test/files/obj",
    )


def _selector_for_nodes(nodes: list[SimpleNamespace]) -> ProviderSelectionService:
    now = datetime.utcnow()
    nodes_by_id = {node.node_id: node for node in nodes}
    provider_ids = set(nodes_by_id.keys())
    statuses = {
        pid: SimpleNamespace(
            release_sha256="a" * 64,
            process_id=100,
            process_started_at_unix=1700000000,
            sequence=1,
            server_received_at=now,
            reported_up=True,
            provider_status="healthy",
            provider_verified_up=True,
        )
        for pid in provider_ids
    }
    node_repo = SimpleNamespace(
        session=None,
        get_many=AsyncMock(
            side_effect=lambda ids: {nid: nodes_by_id[nid] for nid in ids if nid in nodes_by_id}
        ),
    )
    data_plane_repo = SimpleNamespace(
        get_many=AsyncMock(return_value=statuses),
        authorized_provider_ids=AsyncMock(return_value=set(provider_ids)),
    )
    return ProviderSelectionService(node_repo, data_plane_repo=data_plane_repo)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Tag parsing across JSON, semicolon KV, legacy colon KV, and untagged nodes
# ---------------------------------------------------------------------------


def test_parse_untagged_node_defaults_to_tier_1_and_unknown_traffic() -> None:
    assert parse_node_tier_policy(None) == NodeTierPolicy(
        tier=1,
        traffic_mode="unknown",
        monthly_quota_gb=None,
        used_quota_gb=0.0,
        quota_exhausted=False,
    )
    assert parse_node_tier_policy(_node("plain", tags=None)) == NodeTierPolicy(
        tier=1,
        traffic_mode="unknown",
        monthly_quota_gb=None,
        used_quota_gb=0.0,
        quota_exhausted=False,
    )
    # Mock objects missing .tags attribute altogether remain backward-compatible.
    assert parse_node_tier_policy(SimpleNamespace(node_id="mock-no-tags")).tier == 1
    assert parse_node_tier_policy(SimpleNamespace(node_id="mock-no-tags")).traffic_mode == "unknown"


def test_parse_json_semicolon_and_legacy_colon_tag_formats() -> None:
    json_unlimited = parse_node_tier_policy(
        json.dumps({"tier": 2, "traffic_mode": "unlimited", "monthly_quota_gb": 0})
    )
    assert json_unlimited == NodeTierPolicy(
        tier=2,
        traffic_mode="unlimited",
        monthly_quota_gb=0.0,
        used_quota_gb=0.0,
        quota_exhausted=False,
    )

    # Explicit traffic_mode=unlimited wins even if a legacy quota value is also present.
    semicolon_kv = parse_node_tier_policy(
        "tier=1;traffic_mode=unlimited;monthly_quota_gb=4000"
    )
    assert semicolon_kv.tier == 1
    assert semicolon_kv.traffic_mode == "unlimited"
    assert semicolon_kv.monthly_quota_gb == 4000.0
    assert semicolon_kv.quota_exhausted is False

    # Legacy colon KV format: tier:3,quota:1000,rate:500
    colon_kv = parse_node_tier_policy("tier:3,quota:1000,rate:500")
    assert colon_kv.tier == 3
    assert colon_kv.traffic_mode == "metered"
    assert colon_kv.monthly_quota_gb == 1000.0
    assert colon_kv.used_quota_gb == 0.0
    assert colon_kv.quota_exhausted is False

    # Zero quota / traffic_limit_bytes infers unlimited; positive infers metered.
    assert parse_node_tier_policy("tier=1;monthly_quota_gb=0").traffic_mode == "unlimited"
    assert parse_node_tier_policy("tier=1;traffic_limit_bytes=0").traffic_mode == "unlimited"
    assert parse_node_tier_policy("tier=1;traffic_limit_bytes=10737418240").traffic_mode == "metered"
    assert parse_node_tier_policy(json.dumps({"tier": 4, "unlimited_traffic": False})).traffic_mode == "metered"
    assert parse_node_tier_policy(json.dumps({"tier": 3, "unlimited_traffic": True})).traffic_mode == "unlimited"


# ---------------------------------------------------------------------------
# 2. Request priority & constraint -> max_node_tier mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("priority", "constraints", "expected"),
    [
        (-10, None, 1),
        (0, None, 1),
        (49, None, 1),
        (50, None, 2),
        (79, None, 2),
        (80, None, 3),
        (94, None, 3),
        (95, None, 4),
        (100, None, 4),
        (0, {"task_level": 2}, 2),
        (0, {"task_level": 3}, 3),
        (0, {"task_level": 4}, 4),
        (0, {"max_node_tier": 3}, 3),
        (99, {"max_node_tier": 1}, 1),
        (0, {"task_level": 99}, 4),
        (0, {"task_level": -5}, 1),
    ],
)
def test_resolve_request_max_node_tier(
    priority: int,
    constraints: dict | None,
    expected: int,
) -> None:
    assert resolve_request_max_node_tier(priority, constraints) == expected


# ---------------------------------------------------------------------------
# 3. Fail-closed tier enforcement (no silent escalation!)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_priority_strictly_rejects_l2_l3_l4_even_when_l3_is_only_provider() -> None:
    l3_only = _node(
        "gia-l3",
        tags=json.dumps({"tier": 3, "traffic_mode": "metered", "monthly_quota_gb": 1000}),
        free_bandwidth_mbps=1000.0,
        rtt_ms=10.0,
    )
    selector = _selector_for_nodes([l3_only])

    scored, rejected = await selector.score_inventory_with_rejections(
        [_inventory("gia-l3")],
        request_priority=0,
    )

    assert scored == []
    assert len(rejected) == 1
    assert rejected[0].reason_code == "tier_exceeds_task_level"
    assert rejected[0].detail == {
        "provider_tier": 3,
        "max_node_tier": 1,
        "traffic_mode": "metered",
    }

    # Verify L2, L3, L4 all fail closed for default T1 requests.
    nodes = [
        _node("n-l2", tags="tier=2;traffic_mode=metered;monthly_quota_gb=2000"),
        _node("n-l3", tags="tier:3,quota:1000,rate:500"),
        _node("n-l4", tags=json.dumps({"tier": 4, "traffic_mode": "metered", "monthly_quota_gb": 500})),
    ]
    selector_multi = _selector_for_nodes(nodes)
    scored_all, rejected_all = await selector_multi.score_inventory_with_rejections(
        [_inventory(n.node_id) for n in nodes],
        request_priority=0,
    )
    assert scored_all == []
    assert {r.inventory.provider_id: r.reason_code for r in rejected_all} == {
        "n-l2": "tier_exceeds_task_level",
        "n-l3": "tier_exceeds_task_level",
        "n-l4": "tier_exceeds_task_level",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_priority", "constraints", "expected_allowed", "expected_rejected"),
    [
        (50, None, {"n-l1", "n-l2"}, {"n-l3", "n-l4"}),
        (80, None, {"n-l1", "n-l2", "n-l3"}, {"n-l4"}),
        (95, None, {"n-l1", "n-l2", "n-l3", "n-l4"}, set()),
        (0, {"task_level": 2}, {"n-l1", "n-l2"}, {"n-l3", "n-l4"}),
        (0, {"task_level": 3}, {"n-l1", "n-l2", "n-l3"}, {"n-l4"}),
        (0, {"task_level": 4}, {"n-l1", "n-l2", "n-l3", "n-l4"}, set()),
    ],
)
async def test_high_priority_and_explicit_task_level_unlock_exact_tiers(
    request_priority: int,
    constraints: dict | None,
    expected_allowed: set[str],
    expected_rejected: set[str],
) -> None:
    nodes = [
        _node("n-l1", tags=json.dumps({"tier": 1, "traffic_mode": "unlimited", "monthly_quota_gb": 0})),
        _node("n-l2", tags=json.dumps({"tier": 2, "traffic_mode": "metered", "monthly_quota_gb": 2000})),
        _node("n-l3", tags=json.dumps({"tier": 3, "traffic_mode": "metered", "monthly_quota_gb": 1000})),
        _node("n-l4", tags=json.dumps({"tier": 4, "traffic_mode": "metered", "monthly_quota_gb": 500})),
    ]
    selector = _selector_for_nodes(nodes)
    scored, rejected = await selector.score_inventory_with_rejections(
        [_inventory(n.node_id) for n in nodes],
        constraints=constraints,
        request_priority=request_priority,
    )
    assert {item.inventory.provider_id for item in scored} == expected_allowed
    assert {item.inventory.provider_id for item in rejected} == expected_rejected
    assert all(item.reason_code == "tier_exceeds_task_level" for item in rejected)


# ---------------------------------------------------------------------------
# 4. unlimited_only constraint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unlimited_only_constraint_excludes_metered_and_unknown_nodes() -> None:
    nodes = [
        _node("unlimited-l1", tags=json.dumps({"tier": 1, "traffic_mode": "unlimited", "monthly_quota_gb": 0})),
        _node("metered-l1", tags=json.dumps({"tier": 1, "traffic_mode": "metered", "monthly_quota_gb": 2000})),
        _node("untagged-l1", tags=None),
    ]
    selector = _selector_for_nodes(nodes)

    scored, rejected = await selector.score_inventory_with_rejections(
        [_inventory(n.node_id) for n in nodes],
        constraints={"unlimited_only": True},
        request_priority=0,
    )

    assert [item.inventory.provider_id for item in scored] == ["unlimited-l1"]
    assert {item.inventory.provider_id: item.reason_code for item in rejected} == {
        "metered-l1": "metered_traffic_excluded",
        "untagged-l1": "metered_traffic_excluded",
    }


# ---------------------------------------------------------------------------
# 5. Orthogonal L1+unlimited (slow) vs metered (fast) & L3+metered (fast)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_orthogonal_unlimited_slow_vs_metered_fast_across_task_levels() -> None:
    slow_l1_unlimited = _node(
        "l1-unlimited-slow",
        tags=json.dumps({"tier": 1, "traffic_mode": "unlimited", "monthly_quota_gb": 0}),
        free_bandwidth_mbps=300.0,
        rtt_ms=40.0,
    )
    faster_l1_metered = _node(
        "l1-metered-faster",
        tags=json.dumps({"tier": 1, "traffic_mode": "metered", "monthly_quota_gb": 2000}),
        free_bandwidth_mbps=500.0,
        rtt_ms=40.0,
    )
    fast_l3_metered = _node(
        "l3-metered-fast",
        tags=json.dumps({"tier": 3, "traffic_mode": "metered", "monthly_quota_gb": 1000}),
        free_bandwidth_mbps=1000.0,
        rtt_ms=10.0,
    )
    selector = _selector_for_nodes([slow_l1_unlimited, faster_l1_metered, fast_l3_metered])
    inventories = [
        _inventory("l1-unlimited-slow"),
        _inventory("l1-metered-faster"),
        _inventory("l3-metered-fast"),
    ]

    # Routine T1 request: L3 is strictly rejected; within L1, unlimited slower beats metered faster.
    t1_scored, t1_rejected = await selector.score_inventory_with_rejections(
        inventories,
        request_priority=0,
    )
    assert [item.inventory.provider_id for item in t1_scored] == [
        "l1-unlimited-slow",
        "l1-metered-faster",
    ]
    assert [item.inventory.provider_id for item in t1_rejected] == ["l3-metered-fast"]
    assert t1_rejected[0].reason_code == "tier_exceeds_task_level"

    top_breakdown = t1_scored[0].score_breakdown
    assert top_breakdown is not None
    assert top_breakdown["provider_tier"] == 1
    assert top_breakdown["traffic_mode"] == "unlimited"
    assert top_breakdown["max_node_tier"] == 1
    assert top_breakdown["components"]["traffic_mode"]["contribution"] == pytest.approx(0.08)

    # High-priority T3 request: unlocks L3 AND does not penalize fast metered nodes!
    t3_scored, t3_rejected = await selector.score_inventory_with_rejections(
        inventories,
        request_priority=80,
    )
    assert t3_rejected == []
    assert [item.inventory.provider_id for item in t3_scored] == [
        "l3-metered-fast",
        "l1-metered-faster",
        "l1-unlimited-slow",
    ]
    for item in t3_scored:
        assert item.score_breakdown is not None
        assert item.score_breakdown["max_node_tier"] == 3
        assert item.score_breakdown["components"]["traffic_mode"]["contribution"] == 0.0


# ---------------------------------------------------------------------------
# 6. Monthly quota exhaustion protection (overridable only at T4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quota_exhausted_blocks_t1_to_t3_and_allows_t4_override() -> None:
    exhausted_l1 = _node(
        "l1-exhausted",
        tags=json.dumps({
            "tier": 1,
            "traffic_mode": "metered",
            "monthly_quota_gb": 1000,
            "used_quota_gb": 1000,
        }),
    )
    selector = _selector_for_nodes([exhausted_l1])

    for priority in (0, 50, 80):
        scored, rejected = await selector.score_inventory_with_rejections(
            [_inventory("l1-exhausted")],
            request_priority=priority,
        )
        assert scored == []
        assert len(rejected) == 1
        assert rejected[0].reason_code == "monthly_quota_exhausted"
        assert rejected[0].detail == {
            "monthly_quota_gb": 1000.0,
            "used_quota_gb": 1000.0,
        }

    # T4 emergency request overrides quota exhaustion.
    t4_scored, t4_rejected = await selector.score_inventory_with_rejections(
        [_inventory("l1-exhausted")],
        request_priority=95,
    )
    assert t4_rejected == []
    assert [item.inventory.provider_id for item in t4_scored] == ["l1-exhausted"]


# ---------------------------------------------------------------------------
# 7. TransferService threads request.priority into ProviderSelectionService
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transfer_service_threads_request_priority_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "primary_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", False)
    monkeypatch.setattr(settings.transfer, "rate_policy_enabled", False)
    l3_node = _node(
        "gia-l3",
        tags=json.dumps({"tier": 3, "traffic_mode": "metered", "monthly_quota_gb": 1000}),
        free_bandwidth_mbps=900.0,
        rtt_ms=12.0,
    )
    l3_inv = _inventory("gia-l3")
    content_hash = "sha256:" + "a" * 64
    manifest = SimpleNamespace(
        content_hash=content_hash,
        size_bytes=4 * MIB,
        chunk_size=None,
        chunk_hashes_json=None,
        trust_domain="default",
    )

    service = TransferService.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(get_by_content_hash=AsyncMock(return_value=manifest))
    service.inventory_repo = SimpleNamespace(
        list_available_for_content=AsyncMock(return_value=[l3_inv]),
        list_for_content=AsyncMock(return_value=[l3_inv]),
    )
    service.provider_selector = _selector_for_nodes([l3_node])
    service._require_consumer_data_plane = AsyncMock()
    service._require_provider_domain_membership = AsyncMock()
    service._apply_active_strategy = AsyncMock()

    low_priority_request = SimpleNamespace(
        request_id="req_low",
        content_hash=content_hash,
        consumer_id="consumer-1",
        constraints_json=None,
        requested_offset=0,
        requested_length=None,
        priority=0,
        max_parallelism=None,
    )
    with pytest.raises(RuntimeError, match="No available provider"):
        await service._build_transfer_decision(low_priority_request)

    high_priority_request = SimpleNamespace(
        request_id="req_high",
        content_hash=content_hash,
        consumer_id="consumer-1",
        constraints_json=None,
        requested_offset=0,
        requested_length=None,
        priority=80,
        max_parallelism=None,
    )
    decision = await service._build_transfer_decision(high_priority_request)
    assert [item.inventory.provider_id for item in decision.selected] == ["gia-l3"]

    # Also verify candidate inspection threads request.priority accurately.
    service.request_repo = SimpleNamespace(
        get_by_request_id=AsyncMock(
            side_effect=lambda rid: low_priority_request if rid == "req_low" else high_priority_request
        )
    )
    service.plan_repo = SimpleNamespace(list_for_request=AsyncMock(return_value=[]))
    service.manifest_access_authorizer = SimpleNamespace(
        require_access=AsyncMock(),
        require_domain_membership=AsyncMock(),
    )

    low_candidates = await service._score_candidate_providers("req_low")
    assert low_candidates.candidates == []
    assert len(low_candidates.rejected) == 1
    assert low_candidates.rejected[0].reason_code == "tier_exceeds_task_level"

    high_candidates = await service._score_candidate_providers("req_high")
    assert [c.provider_id for c in high_candidates.candidates] == ["gia-l3"]
    assert high_candidates.rejected == []
    assert high_candidates.candidates[0].score_breakdown["provider_tier"] == 3
    assert high_candidates.candidates[0].score_breakdown["max_node_tier"] == 3


@pytest.mark.asyncio
async def test_console_premium_priority_nodes_strictly_excluded_from_routine_t1() -> None:
    """Nodes flagged as 高级节点 in the console (priority > 0) must never enter routine T1 even with legacy tier=1 tags."""
    hk_premium_legacy_tag = _node(
        "fs-hk-rfc-huajuan",
        priority=100,
        tags=json.dumps({"source": "finalshell", "ssh_port": 22, "tier": 1}),
    )
    jp_premium_untagged = _node("fs-jp-rfc-20", priority=100, tags=None)
    kr_priority_20 = _node("fs-kr-seoul-bgp", priority=20, tags=None)
    ordinary = _node("fs-hk-big-sad-79", priority=0, tags=json.dumps({"tier": 1}))

    assert parse_node_tier_policy(hk_premium_legacy_tag).tier == 3
    assert parse_node_tier_policy(jp_premium_untagged).tier == 3
    assert parse_node_tier_policy(kr_priority_20).tier == 2
    assert parse_node_tier_policy(ordinary).tier == 1
    assert is_premium_node(hk_premium_legacy_tag) is True
    assert is_premium_node(jp_premium_untagged) is True
    assert is_premium_node(kr_priority_20) is True
    assert is_premium_node(ordinary) is False

    selector = _selector_for_nodes([hk_premium_legacy_tag, jp_premium_untagged, kr_priority_20, ordinary])
    invs = [_inventory(n.node_id) for n in (hk_premium_legacy_tag, jp_premium_untagged, kr_priority_20, ordinary)]

    t1_scored, t1_rejected = await selector.score_inventory_with_rejections(invs, request_priority=0)
    assert [item.inventory.provider_id for item in t1_scored] == ["fs-hk-big-sad-79"]
    assert {r.inventory.provider_id: r.reason_code for r in t1_rejected} == {
        "fs-hk-rfc-huajuan": "tier_exceeds_task_level",
        "fs-jp-rfc-20": "tier_exceeds_task_level",
        "fs-kr-seoul-bgp": "tier_exceeds_task_level",
    }

    t3_scored, t3_rejected = await selector.score_inventory_with_rejections(invs, request_priority=80)
    assert t3_rejected == []
    assert {item.inventory.provider_id for item in t3_scored} == {
        "fs-hk-rfc-huajuan",
        "fs-jp-rfc-20",
        "fs-kr-seoul-bgp",
        "fs-hk-big-sad-79",
    }
