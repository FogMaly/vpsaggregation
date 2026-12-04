"""Persistence helpers for durable node/identity lifecycle mutations."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import ProviderInventoryORM
from app.models.lifecycle import LifecycleMutationGuardORM, LifecycleMutationORM
from app.models.network import (
    NetworkEnrollmentORM,
    NetworkIdentityORM,
    NetworkRouteORM,
    NetworkServiceORM,
    RelayRegionORM,
)
from app.models.node import NodeORM
from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.node_fail_close import fail_close_node_resources


class LifecycleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    async def _acquire_lock(session: AsyncSession, resource_key: str) -> None:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": f"vpsaggregation:lifecycle:{resource_key}"},
            )

    async def lock_guard(self, resource_key: str) -> LifecycleMutationGuardORM:
        await self._acquire_lock(self.session, resource_key)
        stmt = (
            select(LifecycleMutationGuardORM)
            .where(LifecycleMutationGuardORM.resource_key == resource_key)
            .with_for_update()
        )
        guard = (await self.session.execute(stmt)).scalar_one_or_none()
        if guard is None:
            guard = LifecycleMutationGuardORM(
                resource_key=resource_key,
                active_mutation_id=None,
                updated_at=datetime.utcnow(),
            )
            try:
                async with self.session.begin_nested():
                    self.session.add(guard)
                    await self.session.flush()
            except IntegrityError:
                guard = (await self.session.execute(stmt)).scalar_one_or_none()
            if guard is None:
                raise RuntimeError("lifecycle mutation guard is unavailable")
        return guard

    async def mutation(self, mutation_id: str, *, for_update: bool = False):
        stmt = select(LifecycleMutationORM).where(
            LifecycleMutationORM.mutation_id == mutation_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def mutation_by_idempotency(
        self, idempotency_key: str, *, for_update: bool = False
    ):
        stmt = select(LifecycleMutationORM).where(
            LifecycleMutationORM.idempotency_key == idempotency_key
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def claim_mutation(
        self,
        mutation_id: str,
        *,
        lease_token: str,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        """Atomically ensure only one replica can enter the provider phase."""
        result = await self.session.execute(
            update(LifecycleMutationORM)
            .where(
                LifecycleMutationORM.mutation_id == mutation_id,
                LifecycleMutationORM.status.in_(
                    (
                        "pending",
                        "applying",
                        "failed",
                        "reconciliation_required",
                        "provider_applied",
                    )
                ),
                or_(
                    LifecycleMutationORM.lease_token.is_(None),
                    LifecycleMutationORM.lease_expires_at.is_(None),
                    LifecycleMutationORM.lease_expires_at <= now,
                ),
            )
            .values(
                status="applying",
                lease_token=lease_token,
                lease_expires_at=lease_expires_at,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def mutations(
        self,
        *,
        status: str | None = None,
        node_id: str | None = None,
        limit: int = 100,
    ):
        stmt = select(LifecycleMutationORM).order_by(
            LifecycleMutationORM.created_at.desc()
        ).limit(limit)
        if status:
            stmt = stmt.where(LifecycleMutationORM.status == status)
        if node_id:
            stmt = stmt.where(LifecycleMutationORM.node_id == node_id)
        return list((await self.session.execute(stmt)).scalars().all())

    async def reconcilable_mutation_ids(
        self,
        *,
        now: datetime,
        stale_before: datetime,
        limit: int = 10,
    ) -> list[str]:
        """List lifecycle outbox rows that a replica may safely retry.

        The service performs the authoritative CAS claim immediately before
        Provider I/O, so duplicate selections across workers are harmless.
        """
        eligible = or_(
            (
                LifecycleMutationORM.status.in_(
                    (
                        "pending",
                        "failed",
                        "provider_applied",
                        "reconciliation_required",
                    )
                )
                & (LifecycleMutationORM.updated_at <= stale_before)
                & or_(
                    LifecycleMutationORM.lease_token.is_(None),
                    LifecycleMutationORM.lease_expires_at.is_(None),
                    LifecycleMutationORM.lease_expires_at <= now,
                )
            ),
            (
                (LifecycleMutationORM.status == "applying")
                & or_(
                    LifecycleMutationORM.lease_expires_at.is_(None),
                    LifecycleMutationORM.lease_expires_at <= now,
                )
            ),
        )
        stmt = (
            select(LifecycleMutationORM.mutation_id)
            .where(eligible)
            .order_by(
                LifecycleMutationORM.updated_at,
                LifecycleMutationORM.created_at,
            )
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def node(self, node_id: str, *, for_update: bool = False):
        stmt = select(NodeORM).where(NodeORM.node_id == node_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def identity(self, identity_id: str, *, for_update: bool = False):
        stmt = select(NetworkIdentityORM).where(
            NetworkIdentityORM.identity_id == identity_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def revocable_identities(self, node_id: str):
        return list(
            (
                await self.session.execute(
                    select(NetworkIdentityORM)
                    .where(
                        NetworkIdentityORM.node_id == node_id,
                        NetworkIdentityORM.state.in_(("bound", "revocation_pending")),
                    )
                    .order_by(NetworkIdentityORM.identity_id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )

    async def revocable_enrollments(self, node_id: str):
        return list(
            (
                await self.session.execute(
                    select(NetworkEnrollmentORM)
                    .where(
                        NetworkEnrollmentORM.node_id == node_id,
                        NetworkEnrollmentORM.state.in_(
                            ("pending", "binding", "bound", "revoke_pending")
                        ),
                    )
                    .order_by(NetworkEnrollmentORM.enrollment_id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )

    async def revocable_enrollments_for_identity(self, identity_id: str):
        """Lock every live enrollment credential associated with an identity.

        There should normally be exactly one bound enrollment. Selecting all
        live rows is deliberately fail-safe for legacy or inconsistent data:
        revoking an identity must not leave an associated pre-auth key usable.
        """
        return list(
            (
                await self.session.execute(
                    select(NetworkEnrollmentORM)
                    .where(
                        NetworkEnrollmentORM.identity_id == identity_id,
                        NetworkEnrollmentORM.state.in_(("bound", "revoke_pending")),
                    )
                    .order_by(NetworkEnrollmentORM.enrollment_id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )

    async def revocable_routes(self, node_id: str):
        """Lock routes whose Provider state may still be enabled or in flight."""
        return list(
            (
                await self.session.execute(
                    select(NetworkRouteORM)
                    .where(
                        NetworkRouteORM.advertiser_node_id == node_id,
                        NetworkRouteORM.state.in_(("pending", "approved")),
                    )
                    .order_by(NetworkRouteORM.route_id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )

    async def fail_close_node(
        self,
        node_id: str,
        *,
        now: datetime,
        remote_exec_reason: str,
    ) -> None:
        await fail_close_node_resources(
            self.session,
            node_id,
            now=now,
            remote_exec_reason=remote_exec_reason,
        )

    async def cancel_remote_exec_tasks(
        self,
        node_id: str,
        *,
        now: datetime,
        reason: str,
    ) -> int:
        """Settle commands that must not survive a fail-closed lifecycle change."""
        result = await self.session.execute(
            update(RemoteExecTaskORM)
            .where(
                RemoteExecTaskORM.node_id == node_id,
                RemoteExecTaskORM.status.in_(("queued", "running")),
            )
            .values(
                status="finished",
                error=reason,
                finished_at=now,
                updated_at=now,
            )
        )
        return int(result.rowcount or 0)

    async def decommission_node_resources(self, node_id: str, *, now: datetime) -> None:
        # Revoking the node's only Overlay identity also removes the authority
        # behind data-plane heartbeats and Provider inventory. Keep the node
        # account itself enabled so it can be enrolled again deliberately.
        await self.session.execute(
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
        await self.session.execute(
            update(ProviderInventoryORM)
            .where(
                ProviderInventoryORM.provider_id == node_id,
                ProviderInventoryORM.status == "available",
            )
            .values(
                status="unavailable",
                unavailable_reason="overlay_identity_revoked",
                unavailable_at=now,
                updated_at=now,
            )
        )
        await self.session.execute(
            update(NetworkRouteORM)
            .where(
                NetworkRouteORM.advertiser_node_id == node_id,
                NetworkRouteORM.state.in_(("pending", "approved")),
            )
            .values(state="withdrawn", updated_at=now)
        )
        await self.session.execute(
            update(NetworkServiceORM)
            .where(
                NetworkServiceORM.target_node_id == node_id,
                NetworkServiceORM.state != "disabled",
            )
            .values(state="disabled", updated_at=now)
        )
        await self.session.execute(
            update(RelayRegionORM)
            .where(
                RelayRegionORM.node_id == node_id,
                RelayRegionORM.state != "disabled",
            )
            .values(state="disabled")
        )

    async def delete_node(self, node_id: str) -> bool:
        result = await self.session.execute(delete(NodeORM).where(NodeORM.node_id == node_id))
        return result.rowcount == 1

    async def clear_guard(self, resource_key: str, mutation_id: str) -> None:
        guard = (
            await self.session.execute(
                select(LifecycleMutationGuardORM)
                .where(LifecycleMutationGuardORM.resource_key == resource_key)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if guard is not None and guard.active_mutation_id == mutation_id:
            guard.active_mutation_id = None
            guard.updated_at = datetime.utcnow()

    async def recover_state(
        self,
        mutation_id: str,
        status: str,
        *,
        progress_json: str | None = None,
        observation_json: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        attempts: int | None = None,
        provider_applied: bool = False,
        clear_guard: bool = False,
        clear_lease: bool = False,
    ) -> bool:
        """Persist recovery evidence in a clean transaction after session failure."""
        bind = self.session.bind
        if bind is None:
            return False
        try:
            await self.session.rollback()
        except Exception:
            pass
        factory = async_sessionmaker(bind=bind, expire_on_commit=False)
        async with factory() as recovery:
            row = (
                await recovery.execute(
                    select(LifecycleMutationORM)
                    .where(LifecycleMutationORM.mutation_id == mutation_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                return False
            if row.status == "completed":
                return True
            resource_key = f"node:{row.node_id}"
            await self._acquire_lock(recovery, resource_key)
            row.status = status
            row.updated_at = datetime.utcnow()
            row.error_code = error_code
            row.error_message = (error_message or "")[:512] or None
            if progress_json is not None:
                row.provider_progress_json = progress_json
            if observation_json is not None:
                row.provider_observation_json = observation_json
            if attempts is not None:
                row.attempts = attempts
            if clear_lease:
                row.lease_token = None
                row.lease_expires_at = None
            if provider_applied or status == "provider_applied":
                row.provider_applied_at = row.provider_applied_at or datetime.utcnow()
            if status == "completed":
                row.completed_at = row.completed_at or datetime.utcnow()
                row.reconciled_at = row.reconciled_at or datetime.utcnow()
            elif status == "reconciliation_required":
                row.reconciled_at = None
            guard = await recovery.get(LifecycleMutationGuardORM, resource_key)
            if guard is not None:
                if clear_guard and guard.active_mutation_id == mutation_id:
                    guard.active_mutation_id = None
                elif not clear_guard:
                    guard.active_mutation_id = mutation_id
                guard.updated_at = datetime.utcnow()
            from app.core.db import commit_with_mutation_audit

            await commit_with_mutation_audit(recovery, include_unbound=False)
        return True

    def add(self, value) -> None:
        self.session.add(value)

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        from app.core.db import commit_with_mutation_audit

        await commit_with_mutation_audit(self.session)
