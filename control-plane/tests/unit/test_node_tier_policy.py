"""Unit tests for orthogonal node traffic-mode + tier policy parsing."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.core.enums import NodeStatus
from app.core.node_tier_policy import (
    NodeTierPolicy,
    is_premium_node,
    parse_node_tier_policy,
    resolve_request_max_node_tier,
)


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

    semicolon_kv = parse_node_tier_policy("tier=1;traffic_mode=unlimited;monthly_quota_gb=4000")
    assert semicolon_kv.tier == 1
    assert semicolon_kv.traffic_mode == "unlimited"
    assert semicolon_kv.monthly_quota_gb == 4000.0
    assert semicolon_kv.quota_exhausted is False

    colon_kv = parse_node_tier_policy("tier:3,quota:1000,rate:500")
    assert colon_kv.tier == 3
    assert colon_kv.traffic_mode == "metered"
    assert colon_kv.monthly_quota_gb == 1000.0
    assert colon_kv.used_quota_gb == 0.0
    assert colon_kv.quota_exhausted is False

    assert parse_node_tier_policy("tier=1;monthly_quota_gb=0").traffic_mode == "unlimited"
    assert parse_node_tier_policy("tier=1;traffic_limit_bytes=0").traffic_mode == "unlimited"
    assert parse_node_tier_policy("tier=1;traffic_limit_bytes=10737418240").traffic_mode == "metered"
    assert parse_node_tier_policy(json.dumps({"tier": 4, "unlimited_traffic": False})).traffic_mode == "metered"
    assert parse_node_tier_policy(json.dumps({"tier": 3, "unlimited_traffic": True})).traffic_mode == "unlimited"


def test_is_premium_node_flags_high_priority_and_higher_tiers() -> None:
    normal = _node("normal", priority=0, tags=json.dumps({"tier": 1}))
    assert is_premium_node(normal, parse_node_tier_policy(normal)) is False

    high_prio = _node("prio", priority=20, tags=json.dumps({"tier": 1}))
    assert is_premium_node(high_prio, parse_node_tier_policy(high_prio)) is True

    tier2 = _node("tier2", priority=0, tags=json.dumps({"tier": 2}))
    assert is_premium_node(tier2, parse_node_tier_policy(tier2)) is True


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
