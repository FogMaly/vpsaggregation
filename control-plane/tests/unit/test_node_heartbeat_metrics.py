from app.core.enums import NodeStatus
from app.models.node import NodeHeartbeatUpdate
from app.services.node_service import NodeService


def test_legacy_fixed_rtt_is_not_used_for_node_metrics():
    service = NodeService(None, None)
    heartbeat = NodeHeartbeatUpdate(
        rtt_ms=1,
        packet_loss_pct=0,
        cpu_usage_pct=12,
        agent_version="bash-0.3",
    )

    normalized = service._normalize_legacy_heartbeat(heartbeat)

    assert normalized.rtt_ms is None
    assert normalized.packet_loss_pct is None
    assert normalized.cpu_usage_pct == 12


def test_current_agent_can_report_a_real_one_millisecond_rtt():
    service = NodeService(None, None)
    heartbeat = NodeHeartbeatUpdate(rtt_ms=1, packet_loss_pct=0, agent_version="bash-0.4")

    normalized = service._normalize_legacy_heartbeat(heartbeat)

    assert normalized.rtt_ms == 1
    assert normalized.packet_loss_pct == 0


def test_cross_region_rtt_does_not_mark_a_healthy_node_degraded():
    service = NodeService(None, None)
    heartbeat = NodeHeartbeatUpdate(
        rtt_ms=1500,
        packet_loss_pct=0,
        cpu_usage_pct=10,
        memory_usage_pct=20,
    )

    assert service._status_from_heartbeat(heartbeat, NodeStatus.HEALTHY.value) == NodeStatus.HEALTHY


def test_packet_loss_still_marks_a_node_degraded():
    service = NodeService(None, None)
    heartbeat = NodeHeartbeatUpdate(packet_loss_pct=10, cpu_usage_pct=10, memory_usage_pct=20)

    assert service._status_from_heartbeat(heartbeat, NodeStatus.HEALTHY.value) == NodeStatus.DEGRADED
