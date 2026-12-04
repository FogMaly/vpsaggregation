"""
Shared provider scoring and selection logic.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import select

from app.core.config import settings
from app.core.enums import NodeStatus
from app.core.node_egress_policy import node_egress_rejection
from app.core.node_tier_policy import (
    parse_node_tier_policy,
    resolve_request_max_node_tier,
)
from app.models.file import ProviderInventoryORM, ProviderReputationORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.repositories.file_repo import ProviderReputationRepository
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.services.data_plane_status_service import DataPlaneStatusService


@dataclass(frozen=True)
class ScoredProvider:
    inventory: ProviderInventoryORM
    node: NodeORM
    score: float
    reason: str
    global_reputation: ProviderReputationORM | None = None
    score_breakdown: dict | None = None


@dataclass(frozen=True)
class RejectedProvider:
    inventory: ProviderInventoryORM
    node: NodeORM | None
    reason_code: str
    reason: str
    detail: dict | None = None


class ProviderSelectionService:
    _ROUTINE_UNLIMITED_TRAFFIC_BONUS = 0.08

    def __init__(
        self,
        node_repo: NodeRepository,
        reputation_repo: ProviderReputationRepository | None = None,
        data_plane_repo: DataPlaneStatusRepository | None = None,
    ):
        self.node_repo = node_repo
        self.reputation_repo = reputation_repo
        session = getattr(node_repo, "session", None)
        self.data_plane_repo = (
            data_plane_repo
            if data_plane_repo is not None
            else DataPlaneStatusRepository(session) if session is not None else None
        )
        self.weight_multipliers = self.default_weight_multipliers()

    def set_weight_multipliers(self, weights) -> None:
        if not weights:
            self.weight_multipliers = self.default_weight_multipliers()
            return
        self.weight_multipliers = {
            "health": float(getattr(weights, "health", 1.0)),
            "bandwidth": float(getattr(weights, "bandwidth", 1.0)),
            "latency": float(getattr(weights, "latency", 1.0)),
            "load": float(getattr(weights, "load", 1.0)),
            "reputation": float(getattr(weights, "reputation", 1.0)),
            "priority": float(getattr(weights, "priority", 1.0)),
        }

    def default_weight_multipliers(self) -> dict[str, float]:
        return {
            "health": 1.0,
            "bandwidth": 1.0,
            "latency": 1.0,
            "load": 1.0,
            "reputation": 1.0,
            "priority": 1.0,
        }

    def effective_weight(self, key: str, base_weight: float) -> float:
        return float(base_weight or 0) * float(self.weight_multipliers.get(key, 1.0))

    async def score_inventory(
        self,
        inventory_items: Iterable[ProviderInventoryORM],
        exclude_provider_ids: Optional[set[str]] = None,
        constraints: Optional[dict] = None,
        request_priority: int = 0,
    ) -> list[ScoredProvider]:
        scored, _ = await self.score_inventory_with_rejections(
            inventory_items,
            exclude_provider_ids=exclude_provider_ids,
            constraints=constraints,
            request_priority=request_priority,
        )
        return scored

    async def score_inventory_with_rejections(
        self,
        inventory_items: Iterable[ProviderInventoryORM],
        exclude_provider_ids: Optional[set[str]] = None,
        constraints: Optional[dict] = None,
        request_priority: int = 0,
    ) -> tuple[list[ScoredProvider], list[RejectedProvider]]:
        constraints = constraints or {}
        items = list(inventory_items)
        reputation_by_provider = (
            await self.reputation_repo.get_many({item.provider_id for item in items})
            if self.reputation_repo
            else {}
        )
        request_excluded = exclude_provider_ids or set()
        constraint_excluded = self._string_set(constraints.get("exclude_providers"))
        resource_pool_id = str(constraints.get("resource_pool_id") or "").strip()
        resource_pool_member_ids = (
            await self._enabled_resource_pool_member_ids(resource_pool_id)
            if resource_pool_id
            else None
        )
        now = datetime.utcnow()
        provider_ids = {item.provider_id for item in items}
        if self.data_plane_repo is None:
            data_plane_by_provider = {}
            authorized_provider_ids: set[str] = set()
        else:
            data_plane_by_provider = await self.data_plane_repo.get_many(provider_ids)
            authorized_provider_ids = (
                await self.data_plane_repo.authorized_provider_ids(provider_ids)
            )
        scored: list[ScoredProvider] = []
        rejected: list[RejectedProvider] = []
        nodes_by_id = await self.node_repo.get_many(provider_ids)
        for inventory in items:
            node = nodes_by_id.get(inventory.provider_id)
            rejection = self.rejection_reason(
                inventory,
                node,
                constraints,
                request_excluded=request_excluded,
                constraint_excluded=constraint_excluded,
                resource_pool_id=resource_pool_id,
                resource_pool_member_ids=resource_pool_member_ids,
                data_plane_status=data_plane_by_provider.get(inventory.provider_id),
                storage_authorized=(inventory.provider_id in authorized_provider_ids),
                legacy_missing_allowed=DataPlaneStatusService._legacy_compat_active(
                    now,
                    inventory.provider_id,
                ),
                now=now,
                request_priority=request_priority,
            )
            if rejection:
                reason_code, reason, detail = rejection
                rejected.append(RejectedProvider(inventory, node, reason_code, reason, detail))
                continue
            if not node:
                rejected.append(RejectedProvider(inventory, node, "node_missing", "Provider node is not registered", {}))
                continue
            global_reputation = reputation_by_provider.get(inventory.provider_id)
            score, reason = self.score_provider(
                inventory,
                node,
                global_reputation=global_reputation,
                constraints=constraints,
                request_priority=request_priority,
            )
            breakdown = self.score_breakdown(
                inventory,
                node,
                global_reputation=global_reputation,
                constraints=constraints,
                request_priority=request_priority,
            )
            scored.append(
                ScoredProvider(
                    inventory=inventory,
                    node=node,
                    score=score,
                    reason=reason,
                    global_reputation=global_reputation,
                    score_breakdown=breakdown,
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored, rejected

    async def select_best(
        self,
        inventory_items: Iterable[ProviderInventoryORM],
        exclude_provider_ids: Optional[set[str]] = None,
        constraints: Optional[dict] = None,
        request_priority: int = 0,
    ) -> Optional[ScoredProvider]:
        scored = await self.score_inventory(
            inventory_items,
            exclude_provider_ids=exclude_provider_ids,
            constraints=constraints,
            request_priority=request_priority,
        )
        return scored[0] if scored else None

    def parse_constraints(self, raw: Optional[str | dict]) -> dict:
        if not raw:
            return {}
        if isinstance(raw, dict):
            return raw
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def matches_constraints(
        self,
        inventory: ProviderInventoryORM,
        node: NodeORM,
        constraints: dict,
        request_priority: int = 0,
    ) -> bool:
        return (
            self.constraint_rejection(
                inventory,
                node,
                constraints,
                request_priority=request_priority,
            )
            is None
        )

    def rejection_reason(
        self,
        inventory: ProviderInventoryORM,
        node: NodeORM | None,
        constraints: dict,
        request_excluded: set[str],
        constraint_excluded: set[str],
        now: datetime,
        resource_pool_id: str = "",
        resource_pool_member_ids: set[str] | None = None,
        data_plane_status=None,
        storage_authorized: bool = False,
        legacy_missing_allowed: bool = False,
        request_priority: int = 0,
    ) -> tuple[str, str, dict] | None:
        if inventory.provider_id in request_excluded:
            return "request_excluded", "Provider is excluded for this request", {"provider_id": inventory.provider_id}
        if inventory.provider_id in constraint_excluded:
            return "constraint_excluded", "Provider is excluded by request constraints", {"provider_id": inventory.provider_id}
        if resource_pool_member_ids is not None and inventory.provider_id not in resource_pool_member_ids:
            return "resource_pool_mismatch", "Provider is not an enabled member of the requested resource pool", {
                "provider_id": inventory.provider_id,
                "resource_pool_id": resource_pool_id,
            }
        if inventory.status != "available":
            return "inventory_unavailable", f"Inventory status is {inventory.status}", {"status": inventory.status}
        if inventory.expires_at and inventory.expires_at <= now:
            return "inventory_expired", "Inventory declaration has expired", {"expires_at": inventory.expires_at.isoformat()}
        if inventory.cooldown_until and inventory.cooldown_until > now:
            return "provider_cooldown", "Provider is cooling down after recent failures", {"cooldown_until": inventory.cooldown_until.isoformat()}
        if not node:
            return "node_missing", "Provider node is not registered", {}
        if reason := node_egress_rejection(node):
            return reason, "Node policy prohibits serving file data", {"provider_id": inventory.provider_id}
        if not self.is_usable_node(node):
            return "node_unusable", f"Provider node status is {self.status_value(node.status)}", {"node_status": self.status_value(node.status)}
        if not storage_authorized:
            return (
                "provider_storage_authority_missing",
                "Provider is not an enabled member of a pool that authorizes file serving",
                {},
            )
        if data_plane_status is None or DataPlaneStatusService._legacy_placeholder(
            data_plane_status
        ):
            if not legacy_missing_allowed:
                return (
                    "provider_data_plane_missing",
                    "Provider has no authenticated data-plane status",
                    {},
                )
        else:
            stale_before = now - timedelta(
                seconds=settings.data_plane.stale_after_seconds
            )
            if data_plane_status.server_received_at <= stale_before:
                return (
                    "provider_data_plane_stale",
                    "Provider data-plane status is stale",
                    {"server_received_at": data_plane_status.server_received_at.isoformat()},
                )
            if not data_plane_status.reported_up:
                return (
                    "provider_data_plane_down",
                    "Provider data plane did not report up",
                    {},
                )
            if data_plane_status.provider_status != "healthy":
                return (
                    "provider_data_plane_unhealthy",
                    "Provider data plane is not healthy",
                    {"provider_status": data_plane_status.provider_status},
                )
            if not data_plane_status.provider_verified_up:
                return (
                    "provider_data_plane_unverified",
                    "Provider has not completed a current inventory verification",
                    {},
                )
            if not DataPlaneStatusRepository.inventory_generation_matches(
                inventory,
                data_plane_status,
            ):
                return (
                    "provider_inventory_generation_mismatch",
                    "Provider inventory belongs to another data-plane generation",
                    {},
                )
        return self.constraint_rejection(
            inventory,
            node,
            constraints,
            request_priority=request_priority,
        )

    async def _enabled_resource_pool_member_ids(self, pool_id: str) -> set[str]:
        stmt = (
            select(ResourcePoolMemberORM.node_id)
            .join(ResourcePoolORM, ResourcePoolORM.pool_id == ResourcePoolMemberORM.pool_id)
            .where(
                ResourcePoolORM.pool_id == pool_id,
                ResourcePoolORM.enabled.is_(True),
                ResourcePoolMemberORM.enabled.is_(True),
                ResourcePoolMemberORM.allocation_ratio > 0,
            )
        )
        result = await self.node_repo.session.execute(stmt)
        return set(result.scalars().all())

    def constraint_rejection(
        self,
        inventory: ProviderInventoryORM,
        node: NodeORM,
        constraints: dict | None,
        request_priority: int = 0,
    ) -> tuple[str, str, dict] | None:
        constraints = constraints or {}
        policy = parse_node_tier_policy(node)
        max_node_tier = resolve_request_max_node_tier(request_priority, constraints)
        if policy.tier > max_node_tier:
            return (
                "tier_exceeds_task_level",
                f"Provider tier L{policy.tier} requires request task level T{policy.tier}+",
                {
                    "provider_tier": policy.tier,
                    "max_node_tier": max_node_tier,
                    "traffic_mode": policy.traffic_mode,
                },
            )

        if constraints.get("unlimited_only") is True and policy.traffic_mode != "unlimited":
            return (
                "metered_traffic_excluded",
                "Request requires unlimited-traffic providers only",
                {"traffic_mode": policy.traffic_mode},
            )

        if policy.quota_exhausted and max_node_tier < 4:
            return (
                "monthly_quota_exhausted",
                "Provider monthly traffic quota is exhausted",
                {
                    "monthly_quota_gb": policy.monthly_quota_gb,
                    "used_quota_gb": policy.used_quota_gb,
                },
            )

        target_region = constraints.get("target_region") or constraints.get("region")
        if target_region and (node.region or "").upper() != str(target_region).upper():
            return "region_mismatch", "Provider region does not match target region", {
                "target_region": str(target_region),
                "provider_region": node.region,
            }

        allowed_regions = self._string_set(constraints.get("allowed_regions"))
        if allowed_regions and (node.region or "").upper() not in {region.upper() for region in allowed_regions}:
            return "region_not_allowed", "Provider region is not in allowed regions", {
                "allowed_regions": sorted(allowed_regions),
                "provider_region": node.region,
            }

        required_protocols = self._string_set(constraints.get("required_protocols") or constraints.get("protocols"))
        inventory_protocols = self._string_set(inventory.protocols)
        if required_protocols and not required_protocols.issubset(inventory_protocols):
            return "protocol_mismatch", "Provider does not support required protocols", {
                "required_protocols": sorted(required_protocols),
                "provider_protocols": sorted(inventory_protocols),
            }

        max_load = constraints.get("max_provider_load")
        if max_load is not None and inventory.current_load > float(max_load):
            return "load_too_high", "Provider load exceeds max_provider_load", {
                "max_provider_load": float(max_load),
                "current_load": float(inventory.current_load),
            }

        min_bandwidth = constraints.get("min_bandwidth_mbps")
        bandwidth = self._provider_bandwidth(inventory, node)
        if min_bandwidth is not None and bandwidth < float(min_bandwidth):
            return "bandwidth_too_low", "Provider bandwidth is below min_bandwidth_mbps", {
                "min_bandwidth_mbps": float(min_bandwidth),
                "provider_bandwidth_mbps": float(bandwidth),
            }

        max_rtt = constraints.get("max_rtt_ms")
        if max_rtt is not None and node.rtt_ms is not None and node.rtt_ms > float(max_rtt):
            return "rtt_too_high", "Provider RTT exceeds max_rtt_ms", {
                "max_rtt_ms": float(max_rtt),
                "provider_rtt_ms": float(node.rtt_ms),
            }

        return None

    def score_provider(
        self,
        inventory: ProviderInventoryORM,
        node: NodeORM,
        global_reputation: ProviderReputationORM | None = None,
        constraints: Optional[dict] = None,
        request_priority: int = 0,
    ) -> tuple[float, str]:
        breakdown = self.score_breakdown(
            inventory,
            node,
            global_reputation=global_reputation,
            constraints=constraints,
            request_priority=request_priority,
        )
        reasons = list(breakdown["reason_parts"])
        return breakdown["total"], ", ".join(reasons) or "available"

    def score_breakdown(
        self,
        inventory: ProviderInventoryORM,
        node: NodeORM,
        global_reputation: ProviderReputationORM | None = None,
        constraints: Optional[dict] = None,
        request_priority: int = 0,
    ) -> dict:
        reason_parts: list[str] = []
        components: dict[str, dict] = {}

        status = self.status_value(node.status)
        health_raw = 0.0
        if status == NodeStatus.HEALTHY.value:
            health_raw = 1.0
            reason_parts.append("healthy")
        elif status == NodeStatus.ENABLED.value:
            health_raw = 0.75
            reason_parts.append("enabled")
        elif status == NodeStatus.DEGRADED.value:
            health_raw = 0.50
            reason_parts.append("degraded")
        self._add_score_component(components, "health", health_raw, self.effective_weight("health", settings.transfer.weight_health_score), {"status": status})

        bandwidth = self._provider_bandwidth(inventory, node)
        bandwidth_raw = min(float(bandwidth) / 1000.0, 1.0) if bandwidth else 0.0
        bandwidth_source = (
            "node"
            if node.free_bandwidth_mbps is not None
            else "inventory"
            if inventory.max_bandwidth_mbps is not None
            else "missing"
        )
        self._add_score_component(
            components,
            "bandwidth",
            bandwidth_raw,
            self.effective_weight("bandwidth", settings.transfer.weight_free_bandwidth),
            {"mbps": float(bandwidth or 0), "source": bandwidth_source},
        )
        if bandwidth:
            source = (
                "bandwidth"
                if node.free_bandwidth_mbps is not None
                else "declared_bandwidth"
            )
            reason_parts.append(f"{source}={float(bandwidth):.1f}Mbps")

        latency_raw = 0.0
        if node.rtt_ms:
            latency_raw = max(0.0, 1 - float(node.rtt_ms) / settings.heartbeat.degraded_threshold_rtt_ms)
            reason_parts.append(f"rtt={float(node.rtt_ms):.1f}ms")
        self._add_score_component(
            components,
            "latency",
            latency_raw,
            self.effective_weight("latency", settings.transfer.weight_latency),
            {"rtt_ms": float(node.rtt_ms or 0)},
        )

        load_raw = max(0.0, 1 - min(float(inventory.current_load), 1.0))
        self._add_score_component(components, "load", load_raw, self.effective_weight("load", settings.transfer.weight_load), {"current_load": float(inventory.current_load)})
        reason_parts.append(f"load={float(inventory.current_load):.2f}")

        content_reputation_score = self.effective_reputation(
            inventory.reputation_score,
            last_failure_at=inventory.last_failure_at,
        )
        global_reputation_score = (
            self.effective_reputation(
                global_reputation.reputation_score,
                last_failure_at=global_reputation.last_failure_at,
            )
            if global_reputation
            else settings.transfer.provider_reputation_initial_score
        )
        global_weight = min(max(settings.transfer.provider_global_reputation_weight, 0.0), 1.0)
        reputation_raw = (content_reputation_score * (1 - global_weight)) + (global_reputation_score * global_weight)
        self._add_score_component(
            components,
            "reputation",
            reputation_raw,
            self.effective_weight("reputation", settings.transfer.weight_reputation),
            {
                "content_reputation": content_reputation_score,
                "global_reputation": global_reputation_score,
                "global_weight": global_weight,
            },
        )
        reason_parts.append(f"reputation={reputation_raw:.2f}")
        reason_parts.append(f"content_reputation={content_reputation_score:.2f}")
        reason_parts.append(f"global_reputation={global_reputation_score:.2f}")

        priority_raw = min(max(node.priority, 0), 100) / 100.0
        self._add_score_component(components, "priority", priority_raw, self.effective_weight("priority", settings.transfer.weight_manual_priority), {"priority": node.priority})
        if node.priority:
            reason_parts.append(f"priority={node.priority}")

        policy = parse_node_tier_policy(node)
        max_node_tier = resolve_request_max_node_tier(request_priority, constraints)
        routine_request = max_node_tier <= 2
        traffic_weight = self._ROUTINE_UNLIMITED_TRAFFIC_BONUS if routine_request else 0.0
        traffic_raw = 1.0 if (routine_request and policy.traffic_mode == "unlimited") else 0.0
        self._add_score_component(
            components,
            "traffic_mode",
            traffic_raw,
            traffic_weight,
            {
                "provider_tier": policy.tier,
                "traffic_mode": policy.traffic_mode,
                "max_node_tier": max_node_tier,
                "monthly_quota_gb": policy.monthly_quota_gb,
                "used_quota_gb": policy.used_quota_gb,
                "quota_exhausted": policy.quota_exhausted,
            },
        )
        reason_parts.append(f"tier=L{policy.tier}")
        if policy.traffic_mode != "unknown":
            reason_parts.append(f"traffic_mode={policy.traffic_mode}")

        total = sum(component["contribution"] for component in components.values())
        return {
            "total": total,
            "provider_tier": policy.tier,
            "traffic_mode": policy.traffic_mode,
            "max_node_tier": max_node_tier,
            "components": components,
            "reason_parts": reason_parts,
        }

    def _add_score_component(self, components: dict[str, dict], name: str, raw: float, weight: float, detail: dict) -> None:
        normalized = max(0.0, min(float(raw or 0), 1.0))
        numeric_weight = float(weight or 0)
        components[name] = {
            "raw": normalized,
            "weight": numeric_weight,
            "contribution": normalized * numeric_weight,
            "detail": detail,
        }

    def effective_reputation(self, raw_score: float | None, last_failure_at: datetime | None = None) -> float:
        initial_score = min(max(settings.transfer.provider_reputation_initial_score, 0.0), 1.0)
        score = min(max(raw_score if raw_score is not None else initial_score, 0.0), 1.0)
        if score >= initial_score or not last_failure_at:
            return score

        window_seconds = settings.transfer.provider_reputation_recovery_window_seconds
        if window_seconds <= 0:
            return score

        elapsed_seconds = (datetime.utcnow() - last_failure_at).total_seconds()
        if elapsed_seconds <= 0:
            return score
        recovery_ratio = min(elapsed_seconds / window_seconds, 1.0)
        return min(initial_score, score + ((initial_score - score) * recovery_ratio))

    @staticmethod
    def _provider_bandwidth(
        inventory: ProviderInventoryORM,
        node: NodeORM,
    ) -> float:
        """Return available bandwidth without upgrading an explicit zero.

        Current managed Agents report ``0`` when no live free-bandwidth
        measurement exists.  Falling through from that value to a nominal
        inventory capacity (for example 10 Gbps) would turn an unknown live
        condition into a fabricated availability signal.  A declaration is
        used only when the node did not report the field at all.
        """
        if node.free_bandwidth_mbps is not None:
            return max(float(node.free_bandwidth_mbps), 0.0)
        if inventory.max_bandwidth_mbps is not None:
            return max(float(inventory.max_bandwidth_mbps), 0.0)
        return 0.0

    def is_usable_node(self, node: NodeORM) -> bool:
        return self.status_value(node.status) in {
            NodeStatus.HEALTHY.value,
            NodeStatus.ENABLED.value,
            NodeStatus.DEGRADED.value,
        }

    def status_value(self, status: NodeStatus | str | None) -> str:
        return status.value if isinstance(status, NodeStatus) else str(status) if status is not None else ""

    def _string_set(self, value) -> set[str]:
        if value is None:
            return set()
        if isinstance(value, str):
            return {item.strip() for item in value.split(",") if item.strip()}
        if isinstance(value, (list, tuple, set)):
            return {str(item).strip() for item in value if str(item).strip()}
        return {str(value).strip()} if str(value).strip() else set()
