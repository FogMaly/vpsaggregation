"""Smoke check for configurable transfer scheduling knobs."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import settings
from app.core.enums import NodeStatus
from app.models.file import ProviderInventoryORM
from app.models.node import NodeORM
from app.services.provider_selection_service import ProviderSelectionService
from app.services.transfer_service import TransferService


class DummyNodeRepository:
    pass


def make_inventory(
    current_load: float = 0.0,
    max_bandwidth_mbps: float | None = None,
    reputation_score: float = 1.0,
) -> ProviderInventoryORM:
    return ProviderInventoryORM(
        inventory_id="inv_config_smoke",
        provider_id="provider_config_smoke",
        content_hash="sha256:" + "a" * 64,
        protocols="http_range",
        current_load=current_load,
        max_bandwidth_mbps=max_bandwidth_mbps,
        reputation_score=reputation_score,
        status="available",
        declared_sequence=1,
        declared_release_sha256="a" * 64,
        declared_process_id=1,
        declared_process_started_at_unix=1,
    )


def make_node(
    status: NodeStatus = NodeStatus.HEALTHY,
    bandwidth: float = 0.0,
    rtt_ms: float = 0.0,
    priority: int = 0,
) -> NodeORM:
    return NodeORM(
        node_id="provider_config_smoke",
        name="provider config smoke",
        ip_address="127.0.0.1",
        region="LOCAL",
        status=status,
        free_bandwidth_mbps=bandwidth,
        rtt_ms=rtt_ms,
        priority=priority,
    )


def main() -> None:
    transfer_service = TransferService.__new__(TransferService)
    original_base = settings.transfer.provider_cooldown_base_seconds
    original_max = settings.transfer.provider_cooldown_max_seconds
    original_cap = settings.transfer.provider_cooldown_exponent_cap
    original_global_reputation_weight = settings.transfer.provider_global_reputation_weight
    original_recovery_window = settings.transfer.provider_reputation_recovery_window_seconds
    original_health = settings.transfer.weight_health_score
    original_bandwidth = settings.transfer.weight_free_bandwidth
    original_latency = settings.transfer.weight_latency
    original_load = settings.transfer.weight_load
    original_reputation = settings.transfer.weight_reputation
    original_priority = settings.transfer.weight_manual_priority
    try:
        settings.transfer.provider_cooldown_base_seconds = 7
        settings.transfer.provider_cooldown_max_seconds = 50
        settings.transfer.provider_cooldown_exponent_cap = 3
        assert transfer_service._cooldown_seconds(0) == 7
        assert transfer_service._cooldown_seconds(2) == 28
        assert transfer_service._cooldown_seconds(10) == 50
        settings.transfer.provider_reputation_recovery_window_seconds = 100
        old_failure_at = datetime.utcnow() - timedelta(seconds=100)
        recent_failure_at = datetime.utcnow()
        selector = ProviderSelectionService(DummyNodeRepository())  # type: ignore[arg-type]
        assert selector.effective_reputation(0.2, last_failure_at=old_failure_at) == 1.0
        assert selector.effective_reputation(0.2, last_failure_at=recent_failure_at) < 0.3

        settings.transfer.weight_health_score = 0.0
        settings.transfer.weight_free_bandwidth = 0.0
        settings.transfer.weight_latency = 0.0
        settings.transfer.weight_load = 1.0
        settings.transfer.weight_reputation = 0.0
        settings.transfer.weight_manual_priority = 0.0
        high_load_score, high_load_reason = selector.score_provider(make_inventory(current_load=0.8), make_node())
        low_load_score, low_load_reason = selector.score_provider(make_inventory(current_load=0.1), make_node())
        assert low_load_score > high_load_score
        assert "load=0.10" in low_load_reason
        assert "load=0.80" in high_load_reason

        settings.transfer.weight_load = 0.0
        settings.transfer.provider_global_reputation_weight = 0.0
        settings.transfer.weight_reputation = 1.0
        low_reputation_score, low_reputation_reason = selector.score_provider(
            make_inventory(current_load=0.1, reputation_score=0.2),
            make_node(),
        )
        high_reputation_score, high_reputation_reason = selector.score_provider(
            make_inventory(current_load=0.8, reputation_score=0.9),
            make_node(),
        )
        assert high_reputation_score > low_reputation_score
        assert "reputation=0.90" in high_reputation_reason
        assert "reputation=0.20" in low_reputation_reason

        settings.transfer.weight_reputation = 0.0
        settings.transfer.weight_manual_priority = 1.0
        low_priority_score, _ = selector.score_provider(make_inventory(current_load=0.1), make_node(priority=10))
        high_priority_score, high_priority_reason = selector.score_provider(make_inventory(current_load=0.8), make_node(priority=90))
        assert high_priority_score > low_priority_score
        assert "priority=90" in high_priority_reason

        settings.transfer.weight_health_score = 1.0
        settings.transfer.weight_free_bandwidth = 1.0
        settings.transfer.weight_latency = 1.0
        settings.transfer.weight_load = 1.0
        settings.transfer.weight_reputation = 1.0
        settings.transfer.weight_manual_priority = 1.0
        breakdown = selector.score_breakdown(
            make_inventory(current_load=0.25, reputation_score=0.8),
            make_node(status=NodeStatus.HEALTHY, bandwidth=500, rtt_ms=25, priority=50),
        )
        assert breakdown["total"] > 0
        assert set(["health", "bandwidth", "latency", "load", "reputation", "priority"]).issubset(
            breakdown["components"].keys()
        )
        assert breakdown["components"]["bandwidth"]["detail"]["mbps"] == 500
        assert breakdown["components"]["reputation"]["detail"]["content_reputation"] == 0.8
        print("transfer_config_ok")
    finally:
        settings.transfer.provider_cooldown_base_seconds = original_base
        settings.transfer.provider_cooldown_max_seconds = original_max
        settings.transfer.provider_cooldown_exponent_cap = original_cap
        settings.transfer.provider_global_reputation_weight = original_global_reputation_weight
        settings.transfer.provider_reputation_recovery_window_seconds = original_recovery_window
        settings.transfer.weight_health_score = original_health
        settings.transfer.weight_free_bandwidth = original_bandwidth
        settings.transfer.weight_latency = original_latency
        settings.transfer.weight_load = original_load
        settings.transfer.weight_reputation = original_reputation
        settings.transfer.weight_manual_priority = original_priority


if __name__ == "__main__":
    main()
