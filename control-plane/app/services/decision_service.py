"""
Decision service for routing decision logic.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import List, Optional, Tuple, Set

from app.core.config import settings
from app.core.enums import DecisionType, Direction, TrafficClass, NodeStatus, EventType, EventSeverity
from app.core.node_egress_policy import node_egress_rejection, node_roles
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
        exclude_node_ids: Optional[Set[str]] = None,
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

        excluded = exclude_node_ids or set()
        heartbeat_cutoff = datetime.utcnow() - timedelta(seconds=settings.heartbeat.timeout_seconds)
        filtered_nodes = [
            node for node in eligible_nodes
            if node.node_id not in excluded and self._can_route(node, direction, heartbeat_cutoff)
        ]
        if target_region:
            normalized_region = target_region.strip().upper()
            filtered_nodes = [node for node in filtered_nodes if (node.region or "").upper() == normalized_region]
        if target_tags:
            wanted_tags = {tag.strip().lower() for tag in target_tags if tag and tag.strip()}
            if wanted_tags:
                filtered_nodes = [node for node in filtered_nodes if wanted_tags.issubset(self._node_tags(node))]

        if not filtered_nodes:
            await self._log_event(
                EventType.SELECTOR_NO_CANDIDATE,
                EventSeverity.WARNING,
                "decision_service",
                f"No eligible nodes after filters direction={direction.value} region={target_region or '-'} tags={target_tags or []}",
            )
            return None

        scored = []
        for node in filtered_nodes:
            score = self._calculate_score(node, direction, traffic_class, target_region, target_tags)
            scored.append((node, score))

        scored.sort(key=lambda x: x[1], reverse=True)
        best_node, best_score = scored[0]
        filters = []
        if target_region:
            filters.append(f"region={target_region.strip().upper()}")
        if target_tags:
            filters.append(f"tags={','.join(target_tags)}")
        if excluded:
            filters.append(f"excluded={len(excluded)}")
        reason_suffix = f" ({'; '.join(filters)})" if filters else ""
        reason = f"Selected by scoring algorithm with score={best_score:.2f}{reason_suffix}"

        return (best_node.node_id, best_score, reason)

    async def make_decision(
        self,
        direction: Direction,
        ingress_path: Optional[str] = None,
        traffic_class: TrafficClass = TrafficClass.DEFAULT,
        target_region: Optional[str] = None,
        target_tags: Optional[List[str]] = None,
        service_name: Optional[str] = None,
        exclude_node_ids: Optional[Set[str]] = None,
        force_new: bool = False,
    ) -> DecisionResponse:
        """Make a routing decision and persist it."""
        # Check for existing recent decision
        if ingress_path and not force_new:
            recent = await self.decision_repo.get_latest_for_path(ingress_path)
            if recent and (datetime.utcnow() - recent.created_at).total_seconds() < settings.selector.min_switch_interval_seconds:
                selected = await self.node_repo.get_by_node_id(recent.selected_node_id)
                heartbeat_cutoff = datetime.utcnow() - timedelta(seconds=settings.heartbeat.timeout_seconds)
                if selected and self._can_route(selected, direction, heartbeat_cutoff):
                    return self._to_response(recent)

        # Select best node
        result = await self.select_best_node(
            direction,
            traffic_class,
            target_region,
            target_tags,
            service_name,
            exclude_node_ids=exclude_node_ids,
        )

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

    @staticmethod
    def _can_route(node: NodeORM, direction: Direction, heartbeat_cutoff: datetime) -> bool:
        if direction == Direction.EGRESS and node_egress_rejection(node):
            return False
        if node_roles(node) & {"data", "nas"}:
            return bool(node.last_heartbeat_at and node.last_heartbeat_at > heartbeat_cutoff)
        return True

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

        # Make a fresh decision immediately and exclude the failed node.
        return await self.make_decision(
            direction=Direction.EGRESS,
            ingress_path=ingress_path,
            exclude_node_ids={failed_node_id},
            force_new=True,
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
        status = node.status.value if isinstance(node.status, NodeStatus) else str(node.status)
        health_score = 0.6 if status == NodeStatus.ENABLED.value else 1.0
        if status == NodeStatus.DEGRADED.value:
            health_score = 0.7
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


    def _node_tags(self, node: NodeORM) -> set[str]:
        raw_tags = node.tags or ""
        normalized: set[str] = set()
        for part in raw_tags.replace(",", ";").split(";"):
            value = part.strip().lower()
            if not value:
                continue
            normalized.add(value)
            if "=" in value:
                key, raw_value = value.split("=", 1)
                normalized.add(key.strip())
                for tag in raw_value.replace(",", "|").split("|"):
                    if tag.strip():
                        normalized.add(tag.strip())
        return normalized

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
