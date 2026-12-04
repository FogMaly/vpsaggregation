"""Persistence for independent node data-plane liveness."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import NodeStatus
from app.core.node_egress_policy import node_egress_rejection, node_roles
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import ProviderInventoryORM
from app.models.network import NetworkIdentityORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM


class DataPlaneStatusRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _lock_node_key(self, node_id: str) -> None:
        bind = self.session.get_bind()
        if bind.dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"vpsaggregation:data-plane-status:{node_id}"},
            )

    async def lock_node_authority(self, node_id: str) -> bool:
        """Linearize status reports with identity/node lifecycle cleanup.

        The direct-node authentication dependency already locks this row, but
        the service also owns the invariant so an internal caller cannot omit
        it.  Lifecycle uses the same Node row before changing identity and
        invalidating status/inventory, including when no status row exists.
        """
        statement = (
            select(NodeORM.node_id)
            .where(NodeORM.node_id == node_id)
            .with_for_update()
        )
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def get(self, node_id: str, *, for_update: bool = False):
        stmt = select(NodeDataPlaneStatusORM).where(
            NodeDataPlaneStatusORM.node_id == node_id
        )
        if for_update:
            await self._lock_node_key(node_id)
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_many(
        self,
        node_ids: Iterable[str],
        *,
        for_update: bool = False,
    ) -> dict[str, NodeDataPlaneStatusORM]:
        values = tuple(sorted({str(value) for value in node_ids if value}))
        if not values:
            return {}
        stmt = select(NodeDataPlaneStatusORM).where(
            NodeDataPlaneStatusORM.node_id.in_(values)
        )
        if for_update:
            stmt = stmt.with_for_update()
        rows = list((await self.session.execute(stmt)).scalars().all())
        return {row.node_id: row for row in rows}

    async def authorized_provider_ids(
        self,
        node_ids: Iterable[str],
    ) -> set[str]:
        values = tuple(sorted({str(value) for value in node_ids if value}))
        if not values:
            return set()
        stmt = (
            select(NodeORM, ResourcePoolORM.pool_type)
            .join(ResourcePoolMemberORM, ResourcePoolMemberORM.node_id == NodeORM.node_id)
            .join(
                ResourcePoolORM,
                ResourcePoolORM.pool_id == ResourcePoolMemberORM.pool_id,
            )
            .where(
                ResourcePoolMemberORM.node_id.in_(values),
                ResourcePoolMemberORM.enabled.is_(True),
                ResourcePoolMemberORM.allocation_ratio > 0,
                or_(
                    ResourcePoolORM.pool_type == "storage",
                    and_(ResourcePoolORM.pool_type == "egress", NodeORM.role == "data"),
                ),
                ResourcePoolORM.enabled.is_(True),
            )
            .distinct()
        )
        rows = (await self.session.execute(stmt)).all()
        return {
            node.node_id
            for node, pool_type in rows
            if not node_egress_rejection(node)
            and (pool_type == "egress" or "data" not in node_roles(node))
        }

    async def has_bound_network_identity(
        self,
        node_id: str,
        *,
        now: datetime,
    ) -> bool:
        """Return whether the node still owns a live Overlay identity.

        Data-plane authority comes from the control-plane binding, never from
        a node-provided Overlay IP or a still-valid node token.  Checking the
        explicit expiry and revocation columns also fails closed if state drift
        leaves a row labelled ``bound`` after its authority ended.
        """
        stmt = (
            select(NetworkIdentityORM.id)
            .where(
                NetworkIdentityORM.node_id == node_id,
                NetworkIdentityORM.state == "bound",
                NetworkIdentityORM.revoked_at.is_(None),
                or_(
                    NetworkIdentityORM.expires_at.is_(None),
                    NetworkIdentityORM.expires_at > now,
                ),
            )
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def has_direct_node_authority(self, node_id: str) -> bool:
        """Return whether an active, non-revoked node may use direct_https mode.

        Used only when ``CP_DATA_PLANE_DIRECT_HTTPS_ENABLED=true`` and the node
        has no bound Headscale network identity.  Disabled/draft nodes and
        revoked node credentials still fail closed.
        """
        stmt = (
            select(NodeORM.status, NodeORM.access_token_revoked_at)
            .where(NodeORM.node_id == node_id)
            .limit(1)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return False
        raw_status, revoked_at = row
        if revoked_at is not None:
            return False
        status_value = (
            raw_status.value if hasattr(raw_status, "value") else str(raw_status)
        )
        return status_value not in {
            NodeStatus.DRAFT.value,
            NodeStatus.DISABLED.value,
        }

    async def stale_candidates(
        self,
        *,
        stale_before: datetime,
        limit: int,
    ) -> list[NodeDataPlaneStatusORM]:
        stmt = (
            select(NodeDataPlaneStatusORM)
            .where(
                NodeDataPlaneStatusORM.server_received_at <= stale_before,
                NodeDataPlaneStatusORM.stale_at.is_(None),
            )
            .order_by(NodeDataPlaneStatusORM.server_received_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def mark_inventory_unavailable_for_nodes(
        self,
        node_ids: Iterable[str],
        *,
        now: datetime,
        reason: str = "data_plane_stale",
    ) -> int:
        values = tuple(sorted({str(value) for value in node_ids if value}))
        if not values:
            return 0
        result = await self.session.execute(
            update(ProviderInventoryORM)
            .where(
                ProviderInventoryORM.provider_id.in_(values),
                ProviderInventoryORM.status == "available",
            )
            .values(
                status="unavailable",
                unavailable_reason=reason,
                unavailable_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)

    async def mark_expired_inventory_unavailable(
        self,
        *,
        now: datetime,
        limit: int,
    ) -> int:
        ids = list(
            (
                await self.session.execute(
                    select(ProviderInventoryORM.id)
                    .where(
                        ProviderInventoryORM.status == "available",
                        ProviderInventoryORM.expires_at.is_not(None),
                        ProviderInventoryORM.expires_at <= now,
                    )
                    .order_by(ProviderInventoryORM.expires_at.asc())
                    .limit(limit)
                )
            ).scalars().all()
        )
        if not ids:
            return 0
        result = await self.session.execute(
            update(ProviderInventoryORM)
            .where(
                ProviderInventoryORM.id.in_(ids),
                ProviderInventoryORM.status == "available",
                ProviderInventoryORM.expires_at.is_not(None),
                ProviderInventoryORM.expires_at <= now,
            )
            .values(
                status="unavailable",
                unavailable_reason="inventory_expired",
                unavailable_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)

    async def exact_current_inventory(
        self,
        *,
        inventory_id: str,
        provider_id: str,
        content_hash: str,
        for_update: bool = False,
    ):
        stmt = select(ProviderInventoryORM).where(
            ProviderInventoryORM.inventory_id == inventory_id,
            ProviderInventoryORM.provider_id == provider_id,
            ProviderInventoryORM.content_hash == content_hash,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    def inventory_generation_matches(
        inventory: ProviderInventoryORM,
        status: NodeDataPlaneStatusORM,
    ) -> bool:
        return (
            inventory.declared_release_sha256 == status.release_sha256
            and inventory.declared_process_id == status.process_id
            and inventory.declared_process_started_at_unix
            == status.process_started_at_unix
            and inventory.declared_sequence is not None
            and int(inventory.declared_sequence) <= int(status.sequence)
        )
