"""Shared fail-closed cleanup for every node revocation path.

The device-enrollment and lifecycle state machines must settle the same local
resources.  Keeping the SQL in one helper prevents a provider retry from
finishing with a disabled node whose routes, services, relay, or queued remote
commands are still live.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import ProviderInventoryORM
from app.models.network import NetworkRouteORM, NetworkServiceORM, RelayRegionORM
from app.models.node import NodeORM
from app.models.remote_exec import RemoteExecTaskORM


async def fail_close_node_resources(
    session: AsyncSession,
    node_id: str,
    *,
    now: datetime,
    remote_exec_reason: str,
) -> None:
    """Disable every local control/data-plane resource owned by one node."""
    await session.execute(
        update(NodeORM)
        .where(NodeORM.node_id == node_id)
        .values(
            status="disabled",
            access_token_revoked_at=now,
            updated_at=now,
        )
    )
    await invalidate_node_data_plane(
        session,
        node_id,
        now=now,
        reason="node_revoked",
    )
    await session.execute(
        update(RemoteExecTaskORM)
        .where(
            RemoteExecTaskORM.node_id == node_id,
            RemoteExecTaskORM.status.in_(("queued", "running")),
        )
        .values(
            status="finished",
            error=remote_exec_reason,
            finished_at=now,
            updated_at=now,
        )
    )
    await session.execute(
        update(NetworkRouteORM)
        .where(
            NetworkRouteORM.advertiser_node_id == node_id,
            NetworkRouteORM.state.in_(("pending", "approved")),
        )
        .values(state="withdrawn", updated_at=now)
    )
    await session.execute(
        update(NetworkServiceORM)
        .where(
            NetworkServiceORM.target_node_id == node_id,
            NetworkServiceORM.state != "disabled",
        )
        .values(state="disabled", updated_at=now)
    )
    await session.execute(
        update(RelayRegionORM)
        .where(
            RelayRegionORM.node_id == node_id,
            RelayRegionORM.state != "disabled",
        )
        .values(state="disabled")
    )


async def invalidate_node_data_plane(
    session: AsyncSession,
    node_id: str,
    *,
    now: datetime,
    reason: str,
) -> None:
    """Invalidate runtime authority without disabling the node account."""
    await session.execute(
        update(NodeDataPlaneStatusORM)
        .where(NodeDataPlaneStatusORM.node_id == node_id)
        .values(
            reported_up=False,
            provider_status="disabled",
            consumer_status="disabled",
            promotion_status="disabled",
            provider_verified_up=False,
            consumer_verified_up=False,
            promotion_verified_up=False,
            provider_verified_at=None,
            consumer_verified_at=None,
            promotion_verified_at=None,
            stale_at=now,
            updated_at=now,
        )
    )
    await session.execute(
        update(ProviderInventoryORM)
        .where(
            ProviderInventoryORM.provider_id == node_id,
            ProviderInventoryORM.status == "available",
        )
        .values(
            status="unavailable",
            unavailable_reason=reason,
            unavailable_at=now,
            updated_at=now,
        )
    )
