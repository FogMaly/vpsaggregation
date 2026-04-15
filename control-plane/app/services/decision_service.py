"""
Decision service for routing decision logic.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from app.core.config import settings
from app.core.enums import DecisionType, Direction, TrafficClass, NodeStatus, EventType, EventSeverity
from app.models.decision import DecisionORM, DecisionCreate, DecisionResponse
from app.models.node import NodeORM
from app.repositories.decision_repo import DecisionRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.event_repo import EventRepository


class DecisionService:
    """Service for routing decisions."""

    def __init__(
        self,
        decision_repo: DecisionRepository,
        node_repo: NodeRepository,
        event_repo: EventRepository,
    ):
        self.decision_repo = decision_repo
        self.node_repo = node_repo
        self.event_repo = event_repo

    async def select_best_node(
        self,
        direction: Direction,
        traffic_class: TrafficClass = TrafficClass.DEFAULT,
        target_region: Optional[str] = None,
        target_tags: Optional[List[str]] = None,
        service_name: Optional[str] = None,
    ) -> Optional[Tuple[str, float, str]]:
        """Select the best node for traffic routing.
        Returns (node_id, score, reason).
        """
        eligible_nodes = await self.node_repo.get_nodes_eligible_for_routing()

        if not eligible_nodes:
            await self._log_event(
                EventType.SELECTOR_NO_CANDIDATE,
                EventSeverity.WARNING,
                "decision_service",
                f"No eligible nodes for direction={direction.value}",
            )
            return None

        scored = []
        for node in eligible_nodes:
            score = self._calculate_score(node, direction, traffic_class, target_region, target_tags)
            scored.append((node, score))

        scored.sort(key=lambda x: x[1], reverse=True)
        best_node, best_score = scored[0]
        reason = f"Selected by scoring algorithm with score={best_score:.2f}"

        return (best_node.node_id, best_score, reason)

    async def make_decision(
        self,
        direction: Direction,
        ingress_path: Optional[str] = None,
        traffic_class: TrafficClass = TrafficClass.DEFAULT,
        target_region: Optional[str] = None,
        target_tags: Optional[List[str]] = None,
        service_name: Optional[str] = None,
    ) -> DecisionResponse:
        """Make a routing decision and persist it."""
        # Check for existing recent decision
        if ingress_path:
            recent = await self.decision_repo.get_latest_for_path(ingress_path)
            if recent and (datetime.utcnow() - recent.created_at).seconds < settings.selector.min_switch_interval_seconds:
                # Return existing decision if within min interval
                return self._to_response(recent)

        # Select best node
        result = await self.select_best_node(direction, traffic_class, target_region, target_tags, service_name)

        if not result:
            raise RuntimeError("No eligible nodes available for routing")

        node_id, score, reason = result

        # Get previous decision for this path
        previous_node_id = None
        if ingress_path:
            prev = await self.decision_repo.get_latest_for_path(ingress_path)
            if prev:
                previous_node_id = prev.selected_node_id

        decision_id = f"dec_{uuid.uuid4().hex[:12]}"
        expires_at = datetime.utcnow() + timedelta(seconds=settings.selector.decision_ttl_seconds)

        decision = await self.decision_repo.create(
            decision_id=decision_id,
            decision_type=DecisionType.PATH_SELECTION,
            ingress_path=ingress_path,
            selected_node_id=node_id,
            previous_node_id=previous_node_id,
            score=score,
            reason=reason,
            expires_at=expires_at,
        )

        await self._log_event(
            EventType.PATH_CHANGED if previous_node_id and previous_node_id != node_id else EventType.POLICY_EVALUATED,
            EventSeverity.INFO,
            "decision_service",
            f"Decision {decision_id}: {direction.value} -> {node_id} (score={score:.2f})",
        )

        return self._to_response(decision)

    async def get_active_decision(self, ingress_path: str) -> Optional[DecisionResponse]:
        """Get active (non-expired) decision for a path."""
        decision = await self.decision_repo.get_latest_for_path(ingress_path)
        if decision and decision.expires_at and decision.expires_at > datetime.utcnow():
            return self._to_response(decision)
        return None

    async def failover(self, failed_node_id: str, ingress_path: Optional[str] = None) -> Optional[DecisionResponse]:
        """Handle failover when a node fails."""
        # Mark failed node as down
        await self.node_repo.update_status(failed_node_id, NodeStatus.DOWN)

        await self._log_event(
            EventType.NODE_DOWN,
            EventSeverity.CRITICAL,
            failed_node_id,
            f"Node {failed_node_id} marked down for failover",
        )

        # Make new decision excluding failed node
        return await self.make_decision(
            direction=Direction.EGRESS,
            ingress_path=ingress_path,
        )

    def _calculate_score(
        self,
        node: NodeORM,
        direction: Direction,
        traffic_class: TrafficClass,
        target_region: Optional[str],
        target_tags: Optional[List[str]],
    ) -> float:
        """Calculate routing score for a node."""
        score = 0.0

        # Health score (0-100 normalized to 0-1)
        health_score = 1.0
        if node.cpu_usage_pct and node.cpu_usage_pct > settings.heartbeat.degraded_threshold_cpu:
            health_score *= 0.7
        if node.memory_usage_pct and node.memory_usage_pct > settings.heartbeat.degraded_threshold_mem:
            health_score *= 0.7
        if node.packet_loss_pct and node.packet_loss_pct > settings.heartbeat.degraded_threshold_packet_loss:
            health_score *= 0.5
        score += settings.selector.weight_health_score * health_score

        # Bandwidth score
        if node.free_bandwidth_mbps:
            bandwidth_score = min(node.free_bandwidth_mbps / 1000.0, 1.0)
            score += settings.selector.weight_free_bandwidth * bandwidth_score

        # Latency score (lower RTT is better)
        if node.rtt_ms:
            latency_score = max(0, 1 - (node.rtt_ms / settings.heartbeat.degraded_threshold_rtt_ms))
            score += settings.selector.weight_latency * latency_score

        # Role preference
        role_score = 0.0
        if direction == Direction.EGRESS and node.role in ("aggregation_primary", "aggregation_backup"):
            role_score = 1.0
        elif direction == Direction.INGRESS and node.role == "ingress_only":
            role_score = 1.0
        score += settings.selector.weight_role_preference * role_score

        # Priority score (normalized 0-1 based on priority 0-100)
        priority_score = min(node.priority / 100.0, 1.0)
        score += settings.selector.weight_manual_priority * priority_score

        return score

    async def _log_event(self, event_type: EventType, severity: EventSeverity, source: str, message: str):
        """Log an event."""
        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        await self.event_repo.create(
            event_id=event_id,
            event_type=event_type,
            source=source,
            severity=severity.value,
            payload_json=message,
        )

    def _to_response(self, orm_decision: DecisionORM) -> DecisionResponse:
        """Convert ORM to response schema."""
        return DecisionResponse(
            id=orm_decision.id,
            decision_id=orm_decision.decision_id,
            decision_type=orm_decision.decision_type,
            ingress_path=orm_decision.ingress_path,
            selected_node_id=orm_decision.selected_node_id,
            previous_node_id=orm_decision.previous_node_id,
            score=orm_decision.score,
            reason=orm_decision.reason,
            created_by=orm_decision.created_by,
            expires_at=orm_decision.expires_at,
            created_at=orm_decision.created_at,
        )
