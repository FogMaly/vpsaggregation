"""Persistence operations for normalized network-control resources."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.exc import IntegrityError

from app.models.network import (
    NetworkEnrollmentORM,
    NetworkIdentityORM,
    NetworkLinkORM,
    NetworkPolicyAuditORM,
    NetworkPolicyDeploymentGuardORM,
    NetworkPolicyDeploymentORM,
    NetworkPolicyORM,
    NetworkRouteMutationGuardORM,
    NetworkRouteMutationORM,
    NetworkRouteORM,
    NetworkServiceORM,
    RelayRegionORM,
)


class NetworkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    async def _acquire_provider_policy_lock(session: AsyncSession) -> None:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            await session.execute(
                __import__("sqlalchemy").text(
                    "SELECT pg_advisory_xact_lock(hashtext('vpsaggregation:network-policy'))"
                )
            )

    @staticmethod
    async def _acquire_route_mutation_lock(session: AsyncSession, route_id: str) -> None:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            await session.execute(
                __import__("sqlalchemy").text(
                    "SELECT pg_advisory_xact_lock(hashtext(:lock_key))"
                ),
                {"lock_key": f"vpsaggregation:network-route:{route_id}"},
            )

    async def identity_for_provider_node(self, provider: str, provider_node_id: str):
        result = await self.session.execute(
            select(NetworkIdentityORM).where(
                NetworkIdentityORM.provider == provider,
                NetworkIdentityORM.provider_node_id == provider_node_id,
            )
        )
        return result.scalar_one_or_none()

    async def enrollment(self, enrollment_id: str, *, for_update: bool = False):
        stmt = select(NetworkEnrollmentORM).where(
            NetworkEnrollmentORM.enrollment_id == enrollment_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def claim_pending_enrollment(
        self,
        enrollment_id: str,
        *,
        now: datetime,
    ) -> bool:
        result = await self.session.execute(
            update(NetworkEnrollmentORM)
            .where(
                NetworkEnrollmentORM.enrollment_id == enrollment_id,
                NetworkEnrollmentORM.state == "pending",
                NetworkEnrollmentORM.expires_at > now,
            )
            .values(state="binding")
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def enrollments(
        self,
        *,
        node_id: str,
        states: tuple[str, ...] = ("pending", "revoke_pending"),
        limit: int = 1000,
    ):
        return list(
            (
                await self.session.execute(
                    select(NetworkEnrollmentORM)
                    .where(
                        NetworkEnrollmentORM.node_id == node_id,
                        NetworkEnrollmentORM.state.in_(states),
                    )
                    .order_by(NetworkEnrollmentORM.created_at)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def enrollments_for_identities(
        self,
        identity_ids: tuple[str, ...],
        *,
        states: tuple[str, ...],
        limit: int = 20_000,
    ):
        if not identity_ids:
            return []
        stmt = (
            select(NetworkEnrollmentORM)
            .where(
                NetworkEnrollmentORM.identity_id.in_(identity_ids),
                NetworkEnrollmentORM.state.in_(states),
            )
            .order_by(
                NetworkEnrollmentORM.identity_id,
                NetworkEnrollmentORM.enrollment_id,
            )
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def identities(
        self,
        *,
        node_id: str | None = None,
        limit: int = 500,
        for_update: bool = False,
    ):
        stmt = select(NetworkIdentityORM).order_by(NetworkIdentityORM.last_seen_at.desc()).limit(limit)
        if node_id:
            stmt = stmt.where(NetworkIdentityORM.node_id == node_id)
        # Claiming a transfer and revoking an Overlay identity must serialize
        # on the same row.  PostgreSQL honours FOR UPDATE; SQLite (used by the
        # unit suite) safely ignores it, preserving the same read semantics.
        if for_update:
            stmt = stmt.with_for_update()
        return list((await self.session.execute(stmt)).scalars().all())

    async def identity(self, identity_id: str):
        return (
            await self.session.execute(
                select(NetworkIdentityORM).where(NetworkIdentityORM.identity_id == identity_id)
            )
        ).scalar_one_or_none()

    async def link_for_pair(self, source_node_id: str, target_node_id: str):
        result = await self.session.execute(
            select(NetworkLinkORM).where(
                NetworkLinkORM.source_node_id == source_node_id,
                NetworkLinkORM.target_node_id == target_node_id,
            )
        )
        return result.scalar_one_or_none()

    async def links(self, *, source_node_id: str | None = None, limit: int = 1000):
        stmt = select(NetworkLinkORM).order_by(NetworkLinkORM.observed_at.desc()).limit(limit)
        if source_node_id:
            stmt = stmt.where(NetworkLinkORM.source_node_id == source_node_id)
        return list((await self.session.execute(stmt)).scalars().all())

    async def route(self, route_id: str, *, for_update: bool = False):
        stmt = select(NetworkRouteORM).where(NetworkRouteORM.route_id == route_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def active_route_by_intent(
        self,
        *,
        advertiser_node_id: str,
        site_id: str,
        prefix: str,
    ):
        """Return an existing live advertisement for installer retry safety."""
        return (
            await self.session.execute(
                select(NetworkRouteORM)
                .where(
                    NetworkRouteORM.advertiser_node_id == advertiser_node_id,
                    NetworkRouteORM.site_id == site_id,
                    NetworkRouteORM.prefix == prefix,
                    NetworkRouteORM.state.in_(("pending", "approved")),
                )
                .order_by(NetworkRouteORM.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def lock_route_mutation(self, route_id: str) -> NetworkRouteMutationGuardORM:
        """Serialize mutations for one route, including its first mutation."""
        await self._acquire_route_mutation_lock(self.session, route_id)
        stmt = select(NetworkRouteMutationGuardORM).where(
            NetworkRouteMutationGuardORM.route_id == route_id
        ).with_for_update()
        guard = (await self.session.execute(stmt)).scalar_one_or_none()
        if guard is None:
            guard = NetworkRouteMutationGuardORM(
                route_id=route_id,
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
                raise RuntimeError("route mutation guard is unavailable")
        return guard

    async def route_mutation(self, mutation_id: str, *, for_update: bool = False):
        stmt = select(NetworkRouteMutationORM).where(
            NetworkRouteMutationORM.mutation_id == mutation_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def route_mutation_by_idempotency(
        self, idempotency_key: str, *, for_update: bool = False
    ):
        stmt = select(NetworkRouteMutationORM).where(
            NetworkRouteMutationORM.idempotency_key == idempotency_key
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def route_mutations(
        self,
        *,
        status: str | None = None,
        route_id: str | None = None,
        limit: int = 100,
    ):
        stmt = select(NetworkRouteMutationORM).order_by(
            NetworkRouteMutationORM.created_at.desc()
        ).limit(limit)
        if status:
            stmt = stmt.where(NetworkRouteMutationORM.status == status)
        if route_id:
            stmt = stmt.where(NetworkRouteMutationORM.route_id == route_id)
        return list((await self.session.execute(stmt)).scalars().all())

    async def reconcilable_route_mutation_ids(
        self,
        *,
        now: datetime,
        stale_before: datetime,
        limit: int = 10,
    ) -> list[str]:
        """Return retryable outbox IDs without claiming Provider work.

        The worker subsequently claims each row with a CAS lease.  Keeping
        selection and claiming separate avoids holding row locks across a
        network call while remaining safe when multiple replicas select the
        same candidate.
        """
        stmt = (
            select(NetworkRouteMutationORM.mutation_id)
            .where(
                NetworkRouteMutationORM.status.in_(
                    (
                        "pending",
                        "provider_applied",
                        "failed",
                        "reconciliation_required",
                    )
                ),
                NetworkRouteMutationORM.updated_at <= stale_before,
                or_(
                    NetworkRouteMutationORM.lease_token.is_(None),
                    NetworkRouteMutationORM.lease_expires_at.is_(None),
                    NetworkRouteMutationORM.lease_expires_at <= now,
                ),
            )
            .order_by(
                NetworkRouteMutationORM.updated_at,
                NetworkRouteMutationORM.created_at,
            )
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def authoritative_route_ids(self, *, limit: int = 5000) -> list[str]:
        """Return bounded route IDs for continuous Provider drift checks."""
        stmt = (
            select(NetworkRouteORM.route_id)
            .order_by(NetworkRouteORM.route_id)
            .limit(max(1, min(limit, 5000)))
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def claim_route_mutation(
        self,
        mutation_id: str,
        *,
        lease_token: str,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        """CAS-claim one route mutation across API and worker replicas."""
        result = await self.session.execute(
            update(NetworkRouteMutationORM)
            .where(
                NetworkRouteMutationORM.mutation_id == mutation_id,
                NetworkRouteMutationORM.status.in_(
                    (
                        "pending",
                        "provider_applied",
                        "failed",
                        "reconciliation_required",
                    )
                ),
                or_(
                    NetworkRouteMutationORM.lease_token.is_(None),
                    NetworkRouteMutationORM.lease_expires_at.is_(None),
                    NetworkRouteMutationORM.lease_expires_at <= now,
                ),
            )
            .values(
                lease_token=lease_token,
                lease_expires_at=lease_expires_at,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    async def clear_route_mutation_lock(
        self, route_id: str, mutation_id: str | None = None
    ) -> None:
        stmt = select(NetworkRouteMutationGuardORM).where(
            NetworkRouteMutationGuardORM.route_id == route_id
        ).with_for_update()
        guard = (await self.session.execute(stmt)).scalar_one_or_none()
        if guard is not None and (
            mutation_id is None or guard.active_mutation_id == mutation_id
        ):
            guard.active_mutation_id = None
            guard.updated_at = datetime.utcnow()
            await self.session.flush()

    async def recover_route_mutation(
        self,
        mutation_id: str,
        state: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        provider_revision: str | None = None,
        provider_observation_json: str | None = None,
        attempts: int | None = None,
        provider_applied: bool = False,
        clear_guard: bool = False,
        clear_lease: bool = True,
    ) -> bool:
        """Checkpoint a route mutation using a clean recovery transaction."""
        bind = self.session.bind
        if bind is None:
            return False
        try:
            await self.session.rollback()
        except Exception:
            pass
        recovery_factory = async_sessionmaker(bind=bind, expire_on_commit=False)
        async with recovery_factory() as recovery:
            route_id = await recovery.scalar(
                select(NetworkRouteMutationORM.route_id).where(
                    NetworkRouteMutationORM.mutation_id == mutation_id
                )
            )
            if route_id is None:
                return False
            await self._acquire_route_mutation_lock(recovery, route_id)
            row = (
                await recovery.execute(
                    select(NetworkRouteMutationORM)
                    .where(NetworkRouteMutationORM.mutation_id == mutation_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                return False
            if row.status in {"completed", "superseded"}:
                return True
            row.status = state
            row.updated_at = datetime.utcnow()
            row.error_code = error_code
            row.error_message = (error_message or "")[:2000] or None
            if provider_revision is not None:
                row.provider_revision = provider_revision
            if provider_observation_json is not None:
                row.provider_observation_json = provider_observation_json
            if attempts is not None:
                row.attempts = attempts
            if clear_lease:
                row.lease_token = None
                row.lease_expires_at = None
            if provider_applied or state == "provider_applied":
                row.provider_applied_at = row.provider_applied_at or datetime.utcnow()
            if state == "completed":
                row.completed_at = row.completed_at or datetime.utcnow()
                row.reconciled_at = row.reconciled_at or datetime.utcnow()
            elif state == "reconciliation_required":
                row.reconciled_at = None
            guard = (
                await recovery.execute(
                    select(NetworkRouteMutationGuardORM).where(
                        NetworkRouteMutationGuardORM.route_id == row.route_id
                    )
                )
            ).scalar_one_or_none()
            if guard is not None:
                if clear_guard and guard.active_mutation_id == mutation_id:
                    guard.active_mutation_id = None
                elif not clear_guard:
                    guard.active_mutation_id = mutation_id
                guard.updated_at = datetime.utcnow()
            from app.core.db import commit_with_mutation_audit

            await commit_with_mutation_audit(recovery, include_unbound=False)
        return True

    async def routes(self, *, state: str | None = None, limit: int = 500):
        stmt = select(NetworkRouteORM).order_by(NetworkRouteORM.created_at.desc()).limit(limit)
        if state:
            stmt = stmt.where(NetworkRouteORM.state == state)
        return list((await self.session.execute(stmt)).scalars().all())

    async def relay(self, relay_id: str):
        return (
            await self.session.execute(select(RelayRegionORM).where(RelayRegionORM.relay_id == relay_id))
        ).scalar_one_or_none()

    async def relays(self, limit: int = 500):
        return list(
            (
                await self.session.execute(
                    select(RelayRegionORM)
                    .order_by(RelayRegionORM.region_code, RelayRegionORM.relay_id)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def services(self, *, trust_domain: str | None = None, limit: int = 500):
        stmt = select(NetworkServiceORM).order_by(NetworkServiceORM.name).limit(limit)
        if trust_domain:
            stmt = stmt.where(NetworkServiceORM.trust_domain == trust_domain)
        return list((await self.session.execute(stmt)).scalars().all())

    async def service(self, service_id: str):
        return (
            await self.session.execute(
                select(NetworkServiceORM).where(NetworkServiceORM.service_id == service_id)
            )
        ).scalar_one_or_none()

    async def decommission_node_resources(self, node_id: str) -> None:
        now = datetime.utcnow()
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
        await self.session.flush()

    async def next_policy_version(self, name: str) -> int:
        value = await self.session.scalar(
            select(func.max(NetworkPolicyORM.version)).where(NetworkPolicyORM.name == name)
        )
        return int(value or 0) + 1

    async def policy(self, policy_id: str, *, for_update: bool = False):
        stmt = select(NetworkPolicyORM).where(NetworkPolicyORM.policy_id == policy_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def active_policy(self, *, for_update: bool = False):
        stmt = (
            select(NetworkPolicyORM)
            .where(NetworkPolicyORM.state == "active")
            .order_by(NetworkPolicyORM.activated_at.desc())
            .limit(1)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def lock_policy_activation(self) -> NetworkPolicyDeploymentGuardORM:
        """Serialize policy activations, including the first activation.

        PostgreSQL gets an advisory transaction lock in addition to the
        durable guard row.  The row is required for SQLite and for recovery
        after a worker crashes between provider and database phases.
        """
        await self._acquire_provider_policy_lock(self.session)
        stmt = select(NetworkPolicyDeploymentGuardORM).where(
            NetworkPolicyDeploymentGuardORM.guard_name == "active-policy"
        ).with_for_update()
        guard = (await self.session.execute(stmt)).scalar_one_or_none()
        if guard is None:
            # Lightweight/local databases created from ORM metadata do not run
            # the migration seed.  A savepoint makes the lazy insert race safe
            # without poisoning the caller's transaction on a unique conflict.
            guard = NetworkPolicyDeploymentGuardORM(
                guard_name="active-policy",
                active_deployment_id=None,
                updated_at=datetime.utcnow(),
            )
            try:
                async with self.session.begin_nested():
                    self.session.add(guard)
                    await self.session.flush()
            except IntegrityError:
                guard = (await self.session.execute(stmt)).scalar_one_or_none()
            if guard is None:
                raise RuntimeError("policy deployment guard is unavailable")
        return guard

    async def deployment(self, deployment_id: str, *, for_update: bool = False):
        stmt = select(NetworkPolicyDeploymentORM).where(
            NetworkPolicyDeploymentORM.deployment_id == deployment_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def deployment_by_idempotency(self, idempotency_key: str, *, for_update: bool = False):
        stmt = select(NetworkPolicyDeploymentORM).where(
            NetworkPolicyDeploymentORM.idempotency_key == idempotency_key
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def active_deployment(self, *, for_update: bool = False):
        stmt = (
            select(NetworkPolicyDeploymentORM)
            .where(
                NetworkPolicyDeploymentORM.status.in_(
                    ("pending", "provider_applied", "reconciliation_required")
                )
            )
            .order_by(NetworkPolicyDeploymentORM.created_at)
            .limit(1)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def deployments(
        self,
        *,
        status: str | None = None,
        policy_id: str | None = None,
        limit: int = 100,
    ):
        stmt = select(NetworkPolicyDeploymentORM).order_by(
            NetworkPolicyDeploymentORM.created_at.desc()
        ).limit(limit)
        if status:
            stmt = stmt.where(NetworkPolicyDeploymentORM.status == status)
        if policy_id:
            stmt = stmt.where(NetworkPolicyDeploymentORM.policy_id == policy_id)
        return list((await self.session.execute(stmt)).scalars().all())

    async def clear_policy_activation_lock(self, deployment_id: str | None = None) -> None:
        stmt = select(NetworkPolicyDeploymentGuardORM).where(
            NetworkPolicyDeploymentGuardORM.guard_name == "active-policy"
        ).with_for_update()
        guard = (await self.session.execute(stmt)).scalar_one_or_none()
        if guard is not None and (
            deployment_id is None or guard.active_deployment_id == deployment_id
        ):
            guard.active_deployment_id = None
            guard.updated_at = datetime.utcnow()
            await self.session.flush()

    async def recover_policy_deployment(
        self,
        deployment_id: str,
        state: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        provider_revision: str | None = None,
        provider_artifact_json: str | None = None,
        attempts: int | None = None,
        clear_guard: bool = True,
    ) -> bool:
        """Persist a deployment state from an independent transaction.

        This is used only after the request transaction reports a flush/commit
        failure.  It gives the outbox a durable checkpoint even when the
        original SQLAlchemy session is unusable.  Repositories backed by a
        test double may simply return ``False`` when no bind is available.
        """
        bind = self.session.bind
        if bind is None:
            return False
        try:
            await self.session.rollback()
        except Exception:
            pass
        recovery_factory = async_sessionmaker(bind=bind, expire_on_commit=False)
        async with recovery_factory() as recovery:
            # The request commit releases its advisory lock before the
            # external provider call.  Re-acquire the same lock for recovery
            # so another activation cannot race this checkpoint update.
            await self._acquire_provider_policy_lock(recovery)
            row = (
                await recovery.execute(
                    select(NetworkPolicyDeploymentORM).where(
                        NetworkPolicyDeploymentORM.deployment_id == deployment_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return False
            row.status = state
            row.updated_at = datetime.utcnow()
            row.error_code = error_code
            row.error_message = (error_message or "")[:2000] or None
            if provider_revision is not None:
                row.provider_revision = provider_revision
            if provider_artifact_json is not None:
                row.provider_artifact_json = provider_artifact_json
            if attempts is not None:
                row.attempts = attempts
            if state == "provider_applied":
                row.provider_applied_at = row.provider_applied_at or datetime.utcnow()
            elif state == "completed":
                row.completed_at = row.completed_at or datetime.utcnow()
            elif state == "reconciliation_required":
                row.reconciled_at = None
            if clear_guard:
                guard = (
                    await recovery.execute(
                        select(NetworkPolicyDeploymentGuardORM).where(
                            NetworkPolicyDeploymentGuardORM.guard_name == "active-policy"
                        )
                    )
                ).scalar_one_or_none()
                if guard is not None and guard.active_deployment_id == deployment_id:
                    guard.active_deployment_id = None
                    guard.updated_at = datetime.utcnow()
            from app.core.db import commit_with_mutation_audit

            await commit_with_mutation_audit(recovery, include_unbound=False)
        return True

    async def policies(self, limit: int = 100):
        return list(
            (
                await self.session.execute(
                    select(NetworkPolicyORM).order_by(NetworkPolicyORM.created_at.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )

    def add(self, value) -> None:
        self.session.add(value)

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        from app.core.db import commit_with_mutation_audit

        await commit_with_mutation_audit(self.session)

    async def audit(self, entry: NetworkPolicyAuditORM) -> None:
        self.session.add(entry)
        await self.session.flush()
