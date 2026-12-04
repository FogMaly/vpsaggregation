"""Durable orchestration for provider-backed identity and node revocation."""
from __future__ import annotations

import json
import ipaddress
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.models.lifecycle import (
    LifecycleMutationORM,
    LifecycleMutationResponse,
    LifecycleMutationState,
    LifecycleOperation,
    LifecycleProviderTarget,
)
from app.models.network import NetworkEnrollmentORM
from app.repositories.lifecycle_repo import LifecycleRepository


ProviderExpire = Callable[[str, str, str], Awaitable[None]]
ProviderReadback = Callable[[str, str, str], Awaitable[bool]]


class LifecycleNotFoundError(Exception):
    pass


class LifecycleConflictError(Exception):
    pass


class LifecycleProviderError(Exception):
    def __init__(
        self,
        message: str,
        *,
        mutation_id: str | None = None,
        reconciliation_required: bool = False,
    ) -> None:
        super().__init__(message)
        self.mutation_id = mutation_id
        self.reconciliation_required = reconciliation_required


class _ProviderReadbackMismatch(Exception):
    pass


def _utcnow() -> datetime:
    return datetime.utcnow()


def _json_dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _json_load_object(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _public_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class LifecycleService:
    """Run lifecycle mutations with a durable checkpoint before every side effect."""

    IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:@/-]{1,128}$")

    def __init__(
        self,
        repo: LifecycleRepository,
        *,
        provider_expire: ProviderExpire | None = None,
        provider_readback: ProviderReadback | None = None,
    ) -> None:
        self.repo = repo
        self.provider_expire = provider_expire
        self.provider_readback = provider_readback

    @staticmethod
    def _resource_key(node_id: str) -> str:
        # Identity revocation and node deletion share this lock so they cannot race.
        return f"node:{node_id}"

    @classmethod
    def _idempotency_key(cls, value: str | None) -> str:
        if value is None:
            return _public_id("lcm_idem")
        value = value.strip()
        if not cls.IDEMPOTENCY_RE.fullmatch(value):
            raise LifecycleConflictError("invalid lifecycle idempotency key")
        return value

    @staticmethod
    def _target(kind: str, local_id: str, provider: str, provider_id: str) -> dict[str, str]:
        return {
            "target_key": f"{kind}:{local_id}",
            "kind": kind,
            "local_id": local_id,
            "provider": provider,
            "provider_resource_id": provider_id,
        }

    @staticmethod
    def _route_target(
        route_id: str,
        provider: str,
        provider_node_id: str,
        prefix: str,
    ) -> dict[str, str]:
        provider_resource = _json_dump(
            {"node_id": provider_node_id, "prefix": prefix}
        )
        return {
            "target_key": f"route:{route_id}:{provider_node_id}",
            "kind": "route",
            "local_id": route_id,
            "provider": provider,
            "provider_resource_id": provider_resource,
        }

    @staticmethod
    def _targets(row: LifecycleMutationORM) -> list[LifecycleProviderTarget]:
        try:
            raw = json.loads(row.provider_targets_json)
        except (TypeError, ValueError):
            raw = []
        if not isinstance(raw, list):
            raise LifecycleConflictError("lifecycle provider target snapshot is invalid")
        try:
            return [LifecycleProviderTarget.model_validate(item) for item in raw]
        except Exception:
            raise LifecycleConflictError("lifecycle provider target snapshot is invalid") from None

    @staticmethod
    def _same_request(
        row: LifecycleMutationORM,
        *,
        resource_type: str,
        resource_id: str,
        operation: LifecycleOperation,
    ) -> bool:
        return (
            row.resource_type == resource_type
            and row.resource_id == resource_id
            and row.operation == operation.value
        )

    async def _prepare(
        self,
        *,
        resource_type: str,
        resource_id: str,
        operation: LifecycleOperation,
        actor: str,
        idempotency_key: str | None,
    ) -> LifecycleMutationORM:
        requested_key = self._idempotency_key(idempotency_key)
        existing = await self.repo.mutation_by_idempotency(requested_key)
        if existing is not None:
            if not self._same_request(
                existing,
                resource_type=resource_type,
                resource_id=resource_id,
                operation=operation,
            ):
                raise LifecycleConflictError("idempotency key belongs to another lifecycle mutation")
            return existing

        if resource_type == "identity":
            identity = await self.repo.identity(resource_id)
            if identity is None:
                raise LifecycleNotFoundError(f"Network identity {resource_id} not found")
            node_id = identity.node_id
        else:
            node_id = resource_id

        resource_key = self._resource_key(node_id)
        guard = await self.repo.lock_guard(resource_key)
        if guard.active_mutation_id:
            active = await self.repo.mutation(guard.active_mutation_id, for_update=True)
            if active is not None and active.status != LifecycleMutationState.COMPLETED.value:
                raise LifecycleConflictError(
                    f"node lifecycle mutation {active.mutation_id} is still active"
                )
            guard.active_mutation_id = None

        node = await self.repo.node(node_id, for_update=True)
        if node is None:
            raise LifecycleNotFoundError(f"Node {node_id} not found")

        targets: list[dict[str, str]] = []
        now = _utcnow()
        if resource_type == "identity":
            identity = await self.repo.identity(resource_id, for_update=True)
            if identity is None:
                raise LifecycleNotFoundError(f"Network identity {resource_id} not found")
            enrollments = await self.repo.revocable_enrollments_for_identity(
                identity.identity_id
            )
            routes = await self.repo.revocable_routes(node_id)
            for route in routes:
                targets.append(
                    self._route_target(
                        route.route_id,
                        identity.provider,
                        identity.provider_node_id,
                        route.prefix,
                    )
                )
            # Withdraw approved routes before revoking the PAK: enrollment
            # cleanup also expires nodes created by that PAK, and Headscale may
            # no longer accept a route mutation after node expiration.
            for enrollment in enrollments:
                targets.append(
                    self._target(
                        "enrollment",
                        enrollment.enrollment_id,
                        enrollment.provider,
                        enrollment.provider_key_id,
                    )
                )
                enrollment.state = "revoke_pending"
            # Always include the provider node, even if local state already says
            # revoked/expired. Provider drift can resurrect the same resource ID;
            # read-back makes this safe and idempotent without blind replay.
            targets.append(
                self._target(
                    "identity",
                    identity.identity_id,
                    identity.provider,
                    identity.provider_node_id,
                )
            )
            if identity.state not in {"revoked", "expired"}:
                identity.state = "revocation_pending"
            await self.repo.cancel_remote_exec_tasks(
                node_id,
                now=now,
                reason="remote execution canceled by node lifecycle: identity_revoke",
            )
            await self.repo.decommission_node_resources(node_id, now=now)
        else:
            enrollments = await self.repo.revocable_enrollments(node_id)
            identities = await self.repo.revocable_identities(node_id)
            routes = await self.repo.revocable_routes(node_id)
            for route in routes:
                for identity in identities:
                    targets.append(
                        self._route_target(
                            route.route_id,
                            identity.provider,
                            identity.provider_node_id,
                            route.prefix,
                        )
                    )
            for enrollment in enrollments:
                targets.append(
                    self._target(
                        "enrollment",
                        enrollment.enrollment_id,
                        enrollment.provider,
                        enrollment.provider_key_id,
                    )
                )
                enrollment.state = "revoke_pending"
            for identity in identities:
                targets.append(
                    self._target(
                        "identity",
                        identity.identity_id,
                        identity.provider,
                        identity.provider_node_id,
                    )
                )
                identity.state = "revocation_pending"
            await self.repo.fail_close_node(
                node_id,
                now=now,
                remote_exec_reason=(
                    f"remote execution canceled by node lifecycle: {operation.value}"
                ),
            )

        mutation = LifecycleMutationORM(
            mutation_id=_public_id("lcm"),
            resource_type=resource_type,
            resource_id=resource_id,
            node_id=node_id,
            operation=operation.value,
            status=LifecycleMutationState.PENDING.value,
            actor=actor,
            idempotency_key=requested_key,
            provider_targets_json=_json_dump(targets),
            provider_progress_json="{}",
            created_at=now,
            updated_at=now,
        )
        self.repo.add(mutation)
        guard.active_mutation_id = mutation.mutation_id
        guard.updated_at = now
        await self.repo.flush()
        mutation_id = mutation.mutation_id
        try:
            # This commit also applies the local fail-closed state. No provider
            # call is permitted until it has succeeded.
            await self.repo.commit()
        except Exception as exc:
            try:
                await self.repo.session.rollback()
            except Exception:
                pass
            raise LifecycleProviderError(
                "could not persist pending lifecycle mutation",
                mutation_id=mutation_id,
            ) from exc
        return mutation

    async def revoke_identity(
        self,
        identity_id: str,
        *,
        actor: str,
        idempotency_key: str | None = None,
    ) -> LifecycleMutationResponse:
        mutation = await self._prepare(
            resource_type="identity",
            resource_id=identity_id,
            operation=LifecycleOperation.IDENTITY_REVOKE,
            actor=actor,
            idempotency_key=idempotency_key,
        )
        return await self._run(mutation.mutation_id)

    async def mutate_node(
        self,
        node_id: str,
        *,
        operation: LifecycleOperation,
        actor: str,
        idempotency_key: str | None = None,
    ) -> LifecycleMutationResponse:
        if operation not in {
            LifecycleOperation.NODE_DISABLE,
            LifecycleOperation.NODE_REJECT,
            LifecycleOperation.NODE_DELETE,
        }:
            raise LifecycleConflictError("unsupported node lifecycle operation")
        mutation = await self._prepare(
            resource_type="node",
            resource_id=node_id,
            operation=operation,
            actor=actor,
            idempotency_key=idempotency_key,
        )
        return await self._run(mutation.mutation_id)

    async def _checkpoint_target(
        self,
        row: LifecycleMutationORM,
        *,
        progress: dict[str, Any],
        observations: dict[str, Any],
    ) -> None:
        row.provider_progress_json = _json_dump(progress)
        row.provider_observation_json = _json_dump(observations)
        row.updated_at = _utcnow()
        mutation_id = row.mutation_id
        attempts = row.attempts
        progress_json = _json_dump(progress)
        observation_json = _json_dump(observations)
        await self.repo.flush()
        try:
            await self.repo.commit()
        except Exception as exc:
            await self.repo.recover_state(
                mutation_id,
                LifecycleMutationState.RECONCILIATION_REQUIRED.value,
                progress_json=progress_json,
                observation_json=observation_json,
                error_code="database_checkpoint_failed",
                error_message="provider result requires local reconciliation",
                attempts=attempts,
                clear_lease=True,
            )
            raise LifecycleProviderError(
                "provider result requires local reconciliation",
                mutation_id=mutation_id,
                reconciliation_required=True,
            ) from exc

    async def _readback(self, target: LifecycleProviderTarget) -> bool:
        if target.provider != "headscale" or self.provider_readback is None:
            raise LifecycleProviderError("lifecycle provider read-back is unavailable")
        return await self.provider_readback(
            target.provider,
            target.kind,
            target.provider_resource_id,
        )

    async def _expire(self, target: LifecycleProviderTarget) -> None:
        if target.provider != "headscale" or self.provider_expire is None:
            raise LifecycleProviderError("lifecycle provider mutation is unavailable")
        await self.provider_expire(
            target.provider,
            target.kind,
            target.provider_resource_id,
        )

    async def _apply_provider_targets(self, row: LifecycleMutationORM) -> None:
        mutation_id = row.mutation_id
        progress = _json_load_object(row.provider_progress_json)
        observations = _json_load_object(row.provider_observation_json)
        for target in self._targets(row):
            prior = progress.get(target.target_key)
            prior_applied = isinstance(prior, dict) and prior.get("status") == "provider_applied"
            provider_attempted = False
            try:
                revoked = await self._readback(target)
                observations[target.target_key] = {
                    "revoked": revoked,
                    "checked_at": _utcnow().isoformat(),
                }
                if prior_applied and not revoked:
                    # A durable success checkpoint is never replayed blindly.
                    raise _ProviderReadbackMismatch
                if not revoked:
                    row.attempts += 1
                    provider_attempted = True
                    await self._expire(target)
                    revoked = await self._readback(target)
                    observations[target.target_key] = {
                        "revoked": revoked,
                        "checked_at": _utcnow().isoformat(),
                    }
                    if not revoked:
                        raise _ProviderReadbackMismatch
                progress[target.target_key] = {
                    "status": "provider_applied",
                    "checked_at": _utcnow().isoformat(),
                }
                await self._checkpoint_target(
                    row,
                    progress=progress,
                    observations=observations,
                )
            except LifecycleProviderError:
                raise
            except _ProviderReadbackMismatch as exc:
                raise LifecycleProviderError(
                    "provider read-back does not confirm revocation",
                    mutation_id=mutation_id,
                    reconciliation_required=True,
                ) from exc
            except Exception as exc:
                raise LifecycleProviderError(
                    "provider lifecycle operation failed",
                    mutation_id=mutation_id,
                    reconciliation_required=provider_attempted or bool(progress),
                ) from exc

    async def _persist_provider_failure(
        self,
        row: LifecycleMutationORM,
        exc: LifecycleProviderError,
    ) -> None:
        mismatch = exc.reconciliation_required
        state = (
            LifecycleMutationState.RECONCILIATION_REQUIRED.value
            if mismatch
            else LifecycleMutationState.FAILED.value
        )
        code = "provider_outcome_unknown" if mismatch else "provider_operation_failed"
        message = (
            "provider state requires reconciliation"
            if mismatch
            else "provider lifecycle operation failed"
        )
        try:
            current = await self.repo.mutation(row.mutation_id, for_update=True)
            if current is None:
                return
            current.status = state
            current.error_code = code
            current.error_message = message
            current.updated_at = _utcnow()
            current.lease_token = None
            current.lease_expires_at = None
            await self.repo.flush()
            await self.repo.commit()
        except Exception:
            await self.repo.recover_state(
                row.mutation_id,
                state,
                progress_json=row.provider_progress_json,
                observation_json=row.provider_observation_json,
                error_code=code,
                error_message=message,
                attempts=row.attempts,
                clear_lease=True,
            )

    async def _mark_provider_applied(self, row: LifecycleMutationORM) -> None:
        current = await self.repo.mutation(row.mutation_id, for_update=True)
        if current is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {row.mutation_id} not found")
        current.status = LifecycleMutationState.PROVIDER_APPLIED.value
        current.provider_applied_at = current.provider_applied_at or _utcnow()
        current.error_code = None
        current.error_message = None
        current.updated_at = _utcnow()
        current.lease_token = None
        current.lease_expires_at = None
        mutation_id = current.mutation_id
        progress_json = current.provider_progress_json
        observation_json = current.provider_observation_json
        attempts = current.attempts
        await self.repo.flush()
        try:
            await self.repo.commit()
        except Exception as exc:
            await self.repo.recover_state(
                mutation_id,
                LifecycleMutationState.RECONCILIATION_REQUIRED.value,
                progress_json=progress_json,
                observation_json=observation_json,
                error_code="database_checkpoint_failed",
                error_message="provider success requires local reconciliation",
                attempts=attempts,
                provider_applied=True,
                clear_lease=True,
            )
            raise LifecycleProviderError(
                "provider success requires local reconciliation",
                mutation_id=mutation_id,
                reconciliation_required=True,
            ) from exc

    async def _complete(self, mutation_id: str) -> LifecycleMutationResponse:
        row = await self.repo.mutation(mutation_id, for_update=True)
        if row is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {mutation_id} not found")
        now = _utcnow()
        for target in self._targets(row):
            if target.kind == "identity":
                identity = await self.repo.identity(target.local_id, for_update=True)
                if identity is not None:
                    identity.state = "revoked"
                    identity.revoked_at = now
            elif target.kind == "enrollment":
                enrollment = (
                    await self.repo.session.execute(
                        select(NetworkEnrollmentORM)
                        .where(
                            NetworkEnrollmentORM.enrollment_id == target.local_id
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if enrollment is not None:
                    enrollment.state = "revoked"
                    enrollment.completed_at = now

        if row.operation in {
            LifecycleOperation.NODE_REJECT.value,
            LifecycleOperation.NODE_DELETE.value,
        }:
            await self.repo.delete_node(row.node_id)

        row.status = LifecycleMutationState.COMPLETED.value
        row.completed_at = now
        row.reconciled_at = now
        row.updated_at = now
        row.error_code = None
        row.error_message = None
        row.lease_token = None
        row.lease_expires_at = None
        await self.repo.clear_guard(self._resource_key(row.node_id), mutation_id)
        progress_json = row.provider_progress_json
        observation_json = row.provider_observation_json
        attempts = row.attempts
        await self.repo.flush()
        try:
            await self.repo.commit()
        except Exception as exc:
            await self.repo.recover_state(
                mutation_id,
                LifecycleMutationState.RECONCILIATION_REQUIRED.value,
                progress_json=progress_json,
                observation_json=observation_json,
                error_code="database_commit_failed",
                error_message="provider success requires local reconciliation",
                attempts=attempts,
                provider_applied=True,
                clear_lease=True,
            )
            raise LifecycleProviderError(
                "provider success requires local reconciliation",
                mutation_id=mutation_id,
                reconciliation_required=True,
            ) from exc
        return self.response(row)

    async def _run(self, mutation_id: str) -> LifecycleMutationResponse:
        row = await self.repo.mutation(mutation_id)
        if row is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {mutation_id} not found")
        if row.status == LifecycleMutationState.COMPLETED.value:
            return self.response(row)
        lease_token = uuid.uuid4().hex
        now = _utcnow()
        if not await self.repo.claim_mutation(
            mutation_id,
            lease_token=lease_token,
            now=now,
            lease_expires_at=now + timedelta(minutes=5),
        ):
            raise LifecycleConflictError("lifecycle mutation is already applying")
        await self.repo.commit()
        row = await self.repo.mutation(mutation_id)
        if row is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {mutation_id} not found")
        try:
            await self._apply_provider_targets(row)
            await self._mark_provider_applied(row)
            return await self._complete(mutation_id)
        except LifecycleProviderError as exc:
            # Checkpoint failures already persist their stronger reconciliation state.
            current = await self.repo.mutation(mutation_id)
            if current is not None and current.status not in {
                LifecycleMutationState.RECONCILIATION_REQUIRED.value,
                LifecycleMutationState.PROVIDER_APPLIED.value,
            }:
                await self._persist_provider_failure(current, exc)
            elif current is not None and current.lease_token is not None:
                current.lease_token = None
                current.lease_expires_at = None
                await self.repo.flush()
                await self.repo.commit()
            if exc.mutation_id is None:
                exc.mutation_id = mutation_id
            raise

    async def reconcile(
        self,
        mutation_id: str,
        *,
        actor: str,
    ) -> LifecycleMutationResponse:
        del actor  # Authentication is required by the route; original actor remains immutable.
        row = await self.repo.mutation(mutation_id)
        if row is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {mutation_id} not found")
        guard = await self.repo.lock_guard(self._resource_key(row.node_id))
        if guard.active_mutation_id not in {None, mutation_id}:
            raise LifecycleConflictError(
                f"node lifecycle mutation {guard.active_mutation_id} is still active"
            )
        guard.active_mutation_id = mutation_id
        guard.updated_at = _utcnow()
        await self.repo.flush()
        return await self._run(mutation_id)

    async def get(self, mutation_id: str) -> LifecycleMutationResponse:
        row = await self.repo.mutation(mutation_id)
        if row is None:
            raise LifecycleNotFoundError(f"Lifecycle mutation {mutation_id} not found")
        return self.response(row)

    async def list(
        self,
        *,
        status: LifecycleMutationState | None = None,
        node_id: str | None = None,
        limit: int = 100,
    ) -> list[LifecycleMutationResponse]:
        rows = await self.repo.mutations(
            status=status.value if status else None,
            node_id=node_id,
            limit=limit,
        )
        return [self.response(row) for row in rows]

    @classmethod
    def response(cls, row: LifecycleMutationORM) -> LifecycleMutationResponse:
        return LifecycleMutationResponse(
            mutation_id=row.mutation_id,
            resource_type=row.resource_type,
            resource_id=row.resource_id,
            node_id=row.node_id,
            operation=LifecycleOperation(row.operation),
            status=LifecycleMutationState(row.status),
            actor=row.actor,
            idempotency_key=row.idempotency_key,
            provider_targets=cls._targets(row),
            provider_progress=_json_load_object(row.provider_progress_json),
            error_code=row.error_code,
            error_message=row.error_message,
            attempts=row.attempts,
            created_at=row.created_at,
            updated_at=row.updated_at,
            provider_applied_at=row.provider_applied_at,
            completed_at=row.completed_at,
            reconciled_at=row.reconciled_at,
        )


async def expire_overlay_lifecycle_target(
    overlay: Any,
    provider: str,
    kind: str,
    provider_resource_id: str,
) -> None:
    """Narrow provider adapter used by both node and network API routes."""
    if provider != "headscale" or getattr(overlay.config, "provider", None) != "headscale":
        raise LifecycleProviderError("lifecycle provider is not configured")
    if kind == "identity":
        await overlay.expire_node_verified(provider_resource_id)
        return
    if kind == "enrollment":
        await overlay.revoke_enrollment_verified(provider_resource_id)
        return
    if kind == "route":
        node_id, prefix = _parse_route_provider_resource(provider_resource_id)
        await overlay.set_route_approval(node_id, prefix, enabled=False)
        return
    raise LifecycleProviderError("unsupported lifecycle provider target")


async def read_overlay_lifecycle_target(
    overlay: Any,
    provider: str,
    kind: str,
    provider_resource_id: str,
) -> bool:
    if provider != "headscale" or getattr(overlay.config, "provider", None) != "headscale":
        raise LifecycleProviderError("lifecycle provider is not configured")
    if kind == "identity":
        return await overlay.node_is_expired_or_absent(provider_resource_id)
    if kind == "enrollment":
        return await overlay.enrollment_is_revoked(provider_resource_id)
    if kind == "route":
        node_id, prefix = _parse_route_provider_resource(provider_resource_id)
        observed = next(
            (item for item in await overlay.list_nodes() if item.id == node_id),
            None,
        )
        return observed is None or prefix not in set(observed.approved_routes)
    raise LifecycleProviderError("unsupported lifecycle provider target")


def _parse_route_provider_resource(value: str) -> tuple[str, str]:
    """Decode one bounded lifecycle route target without accepting ambiguity."""
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        raise LifecycleProviderError("lifecycle route target is invalid") from None
    if not isinstance(payload, dict) or set(payload) != {"node_id", "prefix"}:
        raise LifecycleProviderError("lifecycle route target is invalid")
    node_id = payload.get("node_id")
    prefix = payload.get("prefix")
    if (
        not isinstance(node_id, str)
        or not node_id.isdigit()
        or len(node_id) > 20
        or not isinstance(prefix, str)
        or len(prefix) > 64
    ):
        raise LifecycleProviderError("lifecycle route target is invalid")
    try:
        canonical = str(ipaddress.ip_network(prefix, strict=True))
    except ValueError:
        raise LifecycleProviderError("lifecycle route target is invalid") from None
    if canonical != prefix:
        raise LifecycleProviderError("lifecycle route target is invalid")
    return node_id, prefix
