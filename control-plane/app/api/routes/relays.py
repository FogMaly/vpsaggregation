"""Relay health, load summary, drain/undrain, and concurrency/rate policy routes (D8)."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TransferRoutePrincipal, require_admin_or_direct_node
from app.api.routes.relay_v2 import (
    env_excluded_relay_ids,
    is_relay_provider_node,
)
from app.core.auth import AdminPrincipal
from app.core.config import settings
from app.core.db import get_db
from app.core.enums import EventType, NodeStatus
from app.core.node_tier_policy import is_premium_node, parse_node_tier_policy
from app.core.principal import NodePrincipal
from app.core.rbac import (
    PERMISSION_TRANSFER_READ,
    PERMISSION_TRANSFER_WRITE,
    require_permissions,
)
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.event import EventORM
from app.models.node import NodeORM
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.node_repo import NodeRepository
from app.services.client_control_service import (
    record_control_event,
    set_relay_drain_state,
    set_relay_node_policy,
)
from app.services.relay_v2_service import (
    ensure_relay_policy_hydrated,
    relay_v2_policy,
    relay_v2_store,
)

router = APIRouter(prefix="/relays", tags=["relays"])


class RelayDrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=256)


class RelayNodePolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relay_parallelism_cap: Optional[int] = Field(default=None, ge=1, le=16)
    relay_rate_limit_mbps: Optional[float] = Field(default=None, gt=0.0, le=100_000.0)


class GlobalRelayPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_provider_parallelism_cap: Optional[int] = Field(default=None, ge=1, le=16)
    default_max_providers: Optional[int] = Field(default=None, ge=1, le=32)
    default_tail_mirror_ratio: Optional[float] = Field(default=None, ge=0.0, le=0.25)
    global_rate_limit_mbps: Optional[float] = Field(default=None, gt=0.0, le=100_000.0)
    clear_global_rate_limit: bool = False


@router.get("")
async def list_relays(
    principal: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    """Read-only summary of relay health, drain state, active sessions, and EWMA load."""
    is_admin = not isinstance(principal, NodePrincipal) or principal.is_admin
    now = datetime.utcnow()
    stale_after = int(settings.data_plane.stale_after_seconds)
    fresh_cutoff = now - timedelta(seconds=stale_after)

    all_nodes = list((await session.execute(select(NodeORM).limit(500))).scalars().all())
    relay_nodes = [n for n in all_nodes if is_relay_provider_node(n)]
    relay_ids = [n.node_id for n in relay_nodes]
    authorized_ids = await DataPlaneStatusRepository(session).authorized_provider_ids(relay_ids)
    dp_rows = (
        await session.execute(
            select(NodeDataPlaneStatusORM).where(NodeDataPlaneStatusORM.node_id.in_(relay_ids))
        )
    ).scalars().all() if relay_ids else []
    dp_by_node = {r.node_id: r for r in dp_rows}
    env_excluded = env_excluded_relay_ids()
    perf = relay_v2_store.provider_perf_snapshot()
    active_by_prov = relay_v2_store.active_sessions_by_provider()
    policy_snap = await ensure_relay_policy_hydrated(session)

    items = []
    online_count = 0
    healthy_count = 0
    drained_count = 0
    agg_ewma_mbps = 0.0

    for node in sorted(relay_nodes, key=lambda n: (str(n.region or ""), str(n.node_id or ""))):
        raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
        hb_online = bool(
            raw_status == NodeStatus.ACTIVE.value
            and node.last_heartbeat_at is not None
            and (now - node.last_heartbeat_at).total_seconds() <= 300
        )
        dp = dp_by_node.get(node.node_id)
        dp_fresh = bool(
            dp is not None
            and dp.stale_at is None
            and dp.server_received_at is not None
            and dp.server_received_at >= fresh_cutoff
        )
        dp_healthy = bool(dp_fresh and dp is not None and dp.reported_up and dp.provider_status == "healthy")
        in_pool = node.node_id in authorized_ids
        db_drained = bool(getattr(node, "relay_drained", False))
        env_excl = node.node_id in env_excluded
        effective_excl = db_drained or env_excl
        tier_pol = parse_node_tier_policy(node)
        premium = is_premium_node(node, tier_pol)

        if hb_online:
            online_count += 1
        if hb_online and dp_healthy and in_pool and not effective_excl and not premium:
            healthy_count += 1
        if effective_excl:
            drained_count += 1

        p_stat = perf.get(node.node_id) or {}
        ewma_mbps = float(p_stat.get("ewma_mbps") or 0.0)
        agg_ewma_mbps += ewma_mbps

        item = {
            "node_id": node.node_id,
            "name": node.name,
            "region": node.region,
            "status": raw_status,
            "tier": int(tier_pol.tier),
            "premium": premium,
            "heartbeat_online": hb_online,
            "storage_pool_authorized": in_pool,
            "data_plane_healthy": dp_healthy,
            "provider_status": dp.provider_status if dp else "missing",
            "relay_drained": db_drained,
            "env_excluded": env_excl,
            "effective_excluded": effective_excl,
            "relay_drained_at": node.relay_drained_at.isoformat() + "Z" if node.relay_drained_at else None,
            "relay_drain_reason": node.relay_drain_reason,
            "relay_drained_by": node.relay_drained_by,
            "relay_parallelism_cap": node.relay_parallelism_cap,
            "effective_parallelism_cap": (
                node.relay_parallelism_cap
                if isinstance(node.relay_parallelism_cap, int) and node.relay_parallelism_cap > 0
                else policy_snap["default_provider_parallelism_cap"]
            ),
            "relay_rate_limit_mbps": node.relay_rate_limit_mbps,
            "cpu_usage_pct": node.cpu_usage_pct,
            "memory_usage_pct": node.memory_usage_pct,
            "free_bandwidth_mbps": node.free_bandwidth_mbps,
            "rtt_ms": node.rtt_ms,
            "active_sessions": int(active_by_prov.get(node.node_id, 0)),
            "ewma_mbps": p_stat.get("ewma_mbps"),
            "ewma_fail_rate": p_stat.get("ewma_fail_rate"),
            "perf_samples": int(p_stat.get("samples") or 0),
            "last_heartbeat_at": node.last_heartbeat_at.isoformat() + "Z" if node.last_heartbeat_at else None,
            "live_endpoint": relay_v2_store.get_provider_endpoint(
                node.node_id, max_age_seconds=max(stale_after * 2, 180), now=now
            ),
        }
        if is_admin:
            item["ip_address"] = node.ip_address
            item["tags"] = node.tags
        items.append(item)

    live_sessions = relay_v2_store.list_sessions(status_filter="live", limit=500)
    return {
        "summary": {
            "total_relays": len(items),
            "online_relays": online_count,
            "schedulable_relays": healthy_count,
            "drained_relays": drained_count,
            "active_sessions": len(live_sessions),
            "aggregate_ewma_mbps": round(agg_ewma_mbps, 2),
        },
        "policy": policy_snap,
        "relays": items,
    }


@router.get("/events")
async def list_platform_events(
    limit: int = Query(default=50, ge=1, le=200),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_READ)),
    session: AsyncSession = Depends(get_db),
):
    """Recent platform audit/control events for the Ops console."""
    rows = list(
        (
            await session.execute(
                select(EventORM).order_by(EventORM.created_at.desc(), EventORM.id.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    items = []
    for row in rows:
        payload_obj = None
        if row.payload_json:
            try:
                payload_obj = json.loads(row.payload_json)
            except Exception:
                payload_obj = {"raw": row.payload_json}
        items.append(
            {
                "id": row.id,
                "event_id": row.event_id,
                "event_type": row.event_type.value if hasattr(row.event_type, "value") else str(row.event_type),
                "severity": row.severity,
                "source": row.source,
                "target": row.target,
                "payload": payload_obj,
                "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
            }
        )
    return {"events": items}


@router.get("/policy")
async def get_global_relay_policy(
    _: TransferRoutePrincipal = Depends(
        require_admin_or_direct_node(PERMISSION_TRANSFER_READ)
    ),
    session: AsyncSession = Depends(get_db),
):
    return await ensure_relay_policy_hydrated(session)


@router.patch("/policy")
async def update_global_relay_policy(
    payload: GlobalRelayPolicyUpdate,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    session: AsyncSession = Depends(get_db),
):
    await ensure_relay_policy_hydrated(session)
    updated = relay_v2_policy.update(
        default_provider_parallelism_cap=payload.default_provider_parallelism_cap,
        default_max_providers=payload.default_max_providers,
        default_tail_mirror_ratio=payload.default_tail_mirror_ratio,
        global_rate_limit_mbps=payload.global_rate_limit_mbps,
        clear_global_rate_limit=payload.clear_global_rate_limit,
    )
    await record_control_event(
        session,
        event_type=EventType.RELAY_POLICY_UPDATED,
        source=principal.actor_id,
        target="global",
        payload={**updated, "overrides": relay_v2_policy.overrides_snapshot()},
    )
    await session.commit()
    return updated


@router.post("/{relay_id}/drain")
async def drain_relay(
    relay_id: str,
    payload: RelayDrainRequest = RelayDrainRequest(),
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    session: AsyncSession = Depends(get_db),
):
    relay_node = await NodeRepository(session).get_by_node_id(relay_id)
    if relay_node is None or not is_relay_provider_node(relay_node):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Relay {relay_id} not found")
    updated = await set_relay_drain_state(
        session,
        relay_node=relay_node,
        drained=True,
        actor=principal.actor_id,
        reason=payload.reason,
    )
    return {
        "relay_id": updated.node_id,
        "relay_drained": True,
        "relay_drained_at": updated.relay_drained_at.isoformat() + "Z" if updated.relay_drained_at else None,
        "relay_drain_reason": updated.relay_drain_reason,
        "relay_drained_by": updated.relay_drained_by,
    }


@router.post("/{relay_id}/undrain")
async def undrain_relay(
    relay_id: str,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    session: AsyncSession = Depends(get_db),
):
    relay_node = await NodeRepository(session).get_by_node_id(relay_id)
    if relay_node is None or not is_relay_provider_node(relay_node):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Relay {relay_id} not found")
    updated = await set_relay_drain_state(
        session,
        relay_node=relay_node,
        drained=False,
        actor=principal.actor_id,
    )
    return {
        "relay_id": updated.node_id,
        "relay_drained": False,
        "relay_drained_at": None,
        "relay_drain_reason": None,
        "relay_drained_by": None,
    }


@router.patch("/{relay_id}/policy")
async def update_relay_node_policy(
    relay_id: str,
    payload: RelayNodePolicyUpdate,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_TRANSFER_WRITE)),
    session: AsyncSession = Depends(get_db),
):
    relay_node = await NodeRepository(session).get_by_node_id(relay_id)
    if relay_node is None or not is_relay_provider_node(relay_node):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Relay {relay_id} not found")
    updated = await set_relay_node_policy(
        session,
        relay_node=relay_node,
        actor=principal.actor_id,
        parallelism_cap=payload.relay_parallelism_cap,
        rate_limit_mbps=payload.relay_rate_limit_mbps,
        update_parallelism=("relay_parallelism_cap" in payload.model_fields_set),
        update_rate_limit=("relay_rate_limit_mbps" in payload.model_fields_set),
    )
    return {
        "relay_id": updated.node_id,
        "relay_parallelism_cap": updated.relay_parallelism_cap,
        "relay_rate_limit_mbps": updated.relay_rate_limit_mbps,
    }
