"""Business rules for authenticated data-plane reports and freshness gates."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from app.core.config import settings
from app.models.data_plane import (
    NodeDataPlaneStatusORM,
    NodeDataPlaneStatusReport,
    NodeDataPlaneStatusResponse,
)
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository


class DataPlaneStatusError(RuntimeError):
    """Stable, non-sensitive rejection code for a data-plane operation."""

    def __init__(self, code: str, message: str = "data-plane status unavailable") -> None:
        super().__init__(message)
        self.code = code


def utcnow() -> datetime:
    return datetime.utcnow()


def _naive_from_unix(value: int | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError) as exc:
        raise DataPlaneStatusError("timestamp_out_of_range") from exc


def _status_generation(status: NodeDataPlaneStatusORM) -> tuple[str, int, int]:
    return (
        status.release_sha256,
        int(status.process_id),
        int(status.process_started_at_unix),
    )


class DataPlaneStatusService:
    def __init__(
        self,
        repository: DataPlaneStatusRepository,
        *,
        stale_after_seconds: int | None = None,
        observed_clock_skew_seconds: int | None = None,
    ) -> None:
        self.repository = repository
        self.stale_after = timedelta(
            seconds=stale_after_seconds
            if stale_after_seconds is not None
            else settings.data_plane.stale_after_seconds
        )
        self.observed_clock_skew = timedelta(
            seconds=observed_clock_skew_seconds
            if observed_clock_skew_seconds is not None
            else settings.data_plane.observed_clock_skew_seconds
        )

    @staticmethod
    def _direct_https_enabled() -> bool:
        return bool(getattr(settings.data_plane, "direct_https_enabled", False))

    async def _has_data_plane_authority(
        self,
        node_id: str,
        *,
        now: datetime,
    ) -> bool:
        if await self.repository.has_bound_network_identity(node_id, now=now):
            return True
        if not self._direct_https_enabled():
            return False
        checker = getattr(self.repository, "has_direct_node_authority", None)
        if callable(checker):
            return bool(await checker(node_id))
        return True

    @staticmethod
    def _legacy_compat_active(now: datetime, node_id: str) -> bool:
        cutoff = settings.data_plane.legacy_compat_until
        if cutoff is None:
            return False
        allowed = {
            value.strip()
            for value in settings.data_plane.legacy_compat_node_ids.split(",")
            if value.strip()
        }
        if node_id not in allowed:
            return False
        if cutoff.tzinfo is not None:
            cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
        return now < cutoff

    @staticmethod
    def _legacy_placeholder(status: NodeDataPlaneStatusORM | None) -> bool:
        return bool(
            status is not None
            and status.sequence == 0
            and status.release_sha256 == "0" * 64
            and status.process_id == 1
            and status.process_started_at_unix == 1
            and not status.reported_up
            and status.provider_status == "disabled"
            and status.consumer_status == "disabled"
            and status.promotion_status == "disabled"
        )

    def is_fresh(self, status: NodeDataPlaneStatusORM | None, *, now: datetime | None = None) -> bool:
        if status is None:
            return False
        now = now or utcnow()
        return status.server_received_at > now - self.stale_after

    def _validate_report_times(
        self,
        payload: NodeDataPlaneStatusReport,
        *,
        now: datetime,
    ) -> datetime | None:
        started = _naive_from_unix(payload.process_started_at_unix)
        if started is None or started > now + self.observed_clock_skew:
            raise DataPlaneStatusError("process_time_invalid")
        observed = _naive_from_unix(payload.observed_at_unix)
        if observed is not None and abs((observed - now).total_seconds()) > self.observed_clock_skew.total_seconds():
            raise DataPlaneStatusError("observed_time_out_of_bounds")
        return observed

    @staticmethod
    def _payload_fingerprint(payload: NodeDataPlaneStatusReport) -> tuple:
        return (
            payload.sequence,
            payload.release_sha256,
            payload.process_id,
            payload.process_started_at_unix,
            payload.observed_at_unix,
            tuple(payload.modes),
            payload.reported_up,
            payload.provider_status,
            payload.consumer_status,
            payload.promotion_status,
        )

    @staticmethod
    def _row_fingerprint(row: NodeDataPlaneStatusORM) -> tuple:
        observed = (
            int(row.observed_at.replace(tzinfo=timezone.utc).timestamp())
            if row.observed_at is not None
            else None
        )
        return (
            row.sequence,
            row.release_sha256,
            row.process_id,
            row.process_started_at_unix,
            observed,
            tuple(json.loads(row.modes_json or "[]")),
            row.reported_up,
            row.provider_status,
            row.consumer_status,
            row.promotion_status,
        )

    async def receive(
        self,
        node_id: str,
        payload: NodeDataPlaneStatusReport,
        *,
        now: datetime | None = None,
    ) -> NodeDataPlaneStatusResponse:
        now = now or utcnow()
        observed = self._validate_report_times(payload, now=now)
        if not await self.repository.lock_node_authority(node_id):
            raise DataPlaneStatusError("node_authority_missing")
        if not await self._has_data_plane_authority(node_id, now=now):
            # A node token authenticates the machine account, but only a live
            # provider binding (or explicit opt-in direct_https authority)
            # authorizes that machine to participate in the encrypted data
            # plane.  Identity revoke intentionally need not disable the
            # account, so this is an independent mandatory gate.
            raise DataPlaneStatusError("network_identity_unbound")
        row = await self.repository.get(node_id, for_update=True)

        if row is not None:
            previously_provider_verified = bool(row.provider_verified_up)
            existing_generation = _status_generation(row)
            incoming_generation = (
                payload.release_sha256,
                payload.process_id,
                payload.process_started_at_unix,
            )
            if incoming_generation == existing_generation:
                if payload.sequence == row.sequence:
                    if self._payload_fingerprint(payload) != self._row_fingerprint(row):
                        raise DataPlaneStatusError("sequence_replay_conflict")
                    # Idempotent retry must not extend liveness by replaying an
                    # already accepted heartbeat after a network timeout.
                    return self.to_response(row)
                if payload.sequence < row.sequence:
                    raise DataPlaneStatusError("sequence_out_of_order")
                generation_changed = False
            elif payload.process_started_at_unix < row.process_started_at_unix:
                raise DataPlaneStatusError("runtime_generation_old")
            elif payload.process_started_at_unix == row.process_started_at_unix:
                raise DataPlaneStatusError("runtime_generation_conflict")
            else:
                generation_changed = True

            stale_gap = now - row.server_received_at >= self.stale_after
            provider_verified = (
                bool(row.provider_verified_up)
                and not generation_changed
                and not stale_gap
                and payload.reported_up
                and payload.provider_status == "healthy"
            )
            promotion_verified = (
                bool(row.promotion_verified_up)
                and not generation_changed
                and not stale_gap
                and payload.reported_up
                and payload.promotion_status == "healthy"
            )
        else:
            generation_changed = True
            previously_provider_verified = False
            provider_verified = False
            promotion_verified = False

        consumer_verified = bool(payload.reported_up and payload.consumer_status == "healthy")
        if not payload.reported_up:
            provider_verified = consumer_verified = promotion_verified = False
        provider_inventory_invalidated = bool(
            row is not None
            and previously_provider_verified
            and not provider_verified
        )

        values = {
            "node_id": node_id,
            "sequence": payload.sequence,
            "release_sha256": payload.release_sha256,
            "process_id": payload.process_id,
            "process_started_at_unix": payload.process_started_at_unix,
            "observed_at": observed,
            "server_received_at": now,
            "modes_json": json.dumps(payload.modes, ensure_ascii=True, separators=(",", ":")),
            "reported_up": bool(payload.reported_up),
            "provider_status": payload.provider_status,
            "consumer_status": payload.consumer_status,
            "promotion_status": payload.promotion_status,
            "provider_verified_up": provider_verified,
            "consumer_verified_up": consumer_verified,
            "promotion_verified_up": promotion_verified,
            "provider_verified_at": row.provider_verified_at if row and provider_verified else None,
            "consumer_verified_at": now if consumer_verified else None,
            "promotion_verified_at": row.promotion_verified_at if row and promotion_verified else None,
            "stale_at": None,
            "updated_at": now,
        }
        if row is None:
            row = NodeDataPlaneStatusORM(created_at=now, **values)
            self.repository.session.add(row)
        else:
            for key, value in values.items():
                setattr(row, key, value)
        if provider_inventory_invalidated:
            # Verification belongs to one exact runtime/catalog generation.
            # Once it is lost, latch every old entry unavailable; a healthy
            # heartbeat cannot resurrect files that the new catalog omitted.
            await self.repository.mark_inventory_unavailable_for_nodes(
                (node_id,),
                now=now,
                reason="provider_status_unverified",
            )
        await self.repository.session.flush()
        return self.to_response(row)

    async def provider_gate(
        self,
        provider_id: str,
        *,
        now: datetime | None = None,
        require_verified: bool = True,
        inventory=None,
        generation: tuple[str, int, int] | None = None,
        status_row: NodeDataPlaneStatusORM | None = None,
    ) -> NodeDataPlaneStatusORM | None:
        now = now or utcnow()
        if not await self._has_data_plane_authority(provider_id, now=now):
            raise DataPlaneStatusError("provider_network_identity_unbound")
        status = status_row or await self.repository.get(provider_id)
        if status is None or self._legacy_placeholder(status):
            if self._legacy_compat_active(now, provider_id) and not require_verified:
                # Compatibility never grants provider authority; it only lets a
                # node with no row finish a controlled rolling migration.
                if provider_id not in await self.repository.authorized_provider_ids((provider_id,)):
                    raise DataPlaneStatusError("provider_storage_authority_missing")
                return None
            raise DataPlaneStatusError("provider_status_missing")
        if not self.is_fresh(status, now=now):
            raise DataPlaneStatusError("provider_status_stale")
        if not status.reported_up:
            raise DataPlaneStatusError("provider_not_reported_up")
        if status.provider_status != "healthy":
            raise DataPlaneStatusError("provider_status_unhealthy")
        if provider_id not in await self.repository.authorized_provider_ids((provider_id,)):
            raise DataPlaneStatusError("provider_storage_authority_missing")
        if generation is not None and _status_generation(status) != generation:
            raise DataPlaneStatusError("provider_runtime_generation_mismatch")
        if inventory is not None:
            if not self.repository.inventory_generation_matches(inventory, status):
                raise DataPlaneStatusError("provider_inventory_generation_mismatch")
        if require_verified and not status.provider_verified_up:
            raise DataPlaneStatusError("provider_status_unverified")
        return status

    async def consumer_gate(
        self,
        consumer_id: str,
        *,
        now: datetime | None = None,
    ) -> NodeDataPlaneStatusORM | None:
        now = now or utcnow()
        if not await self._has_data_plane_authority(consumer_id, now=now):
            raise DataPlaneStatusError("consumer_network_identity_unbound")
        status = await self.repository.get(consumer_id)
        if status is None or self._legacy_placeholder(status):
            if self._legacy_compat_active(now, consumer_id):
                return None
            raise DataPlaneStatusError("consumer_status_missing")
        if not self.is_fresh(status, now=now):
            raise DataPlaneStatusError("consumer_status_stale")
        if not status.reported_up:
            raise DataPlaneStatusError("consumer_not_reported_up")
        if status.consumer_status != "healthy":
            raise DataPlaneStatusError("consumer_status_unhealthy")
        if not status.consumer_verified_up:
            raise DataPlaneStatusError("consumer_status_unverified")
        return status

    async def verify_provider_inventory(
        self,
        provider_id: str,
        *,
        generation: tuple[str, int, int],
        declared_sequence: int,
        now: datetime | None = None,
    ) -> NodeDataPlaneStatusORM | None:
        now = now or utcnow()
        # Serialize catalog verification with heartbeat generation changes,
        # stale reconciliation, identity revocation, and node disable.
        locked = await self.repository.get(provider_id, for_update=True)
        if locked is None or self._legacy_placeholder(locked):
            raise DataPlaneStatusError("provider_status_missing")
        status = await self.provider_gate(
            provider_id,
            now=now,
            require_verified=False,
            generation=generation,
            status_row=locked,
        )
        if declared_sequence > status.sequence:
            raise DataPlaneStatusError("provider_inventory_sequence_unacknowledged")
        status.provider_verified_up = True
        status.provider_verified_at = now
        status.stale_at = None
        await self.repository.session.flush()
        return status

    async def reconcile_stale(self, *, now: datetime | None = None, limit: int | None = None) -> dict[str, int]:
        now = now or utcnow()
        limit = limit or settings.data_plane.worker_batch_size
        candidates = await self.repository.stale_candidates(
            stale_before=now - self.stale_after,
            limit=min(max(limit, 1), 500),
        )
        provider_ids: list[str] = []
        for row in candidates:
            row.stale_at = now
            row.provider_verified_up = False
            row.consumer_verified_up = False
            row.promotion_verified_up = False
            row.provider_verified_at = None
            row.consumer_verified_at = None
            row.promotion_verified_at = None
            row.updated_at = now
            provider_ids.append(row.node_id)
        inventory_count = await self.repository.mark_inventory_unavailable_for_nodes(
            provider_ids,
            now=now,
        )
        expired_count = await self.repository.mark_expired_inventory_unavailable(
            now=now,
            limit=min(max(limit, 1), 500),
        )
        await self.repository.session.flush()
        return {
            "stale_nodes": len(candidates),
            "inventory_unavailable": inventory_count,
            "inventory_expired": expired_count,
        }

    @staticmethod
    def to_response(row: NodeDataPlaneStatusORM) -> NodeDataPlaneStatusResponse:
        try:
            modes = json.loads(row.modes_json or "[]")
        except (TypeError, ValueError):
            modes = []
        return NodeDataPlaneStatusResponse(
            node_id=row.node_id,
            sequence=int(row.sequence),
            release_sha256=row.release_sha256,
            process_id=int(row.process_id),
            process_started_at_unix=int(row.process_started_at_unix),
            observed_at=row.observed_at,
            server_received_at=row.server_received_at,
            modes=modes if isinstance(modes, list) else [],
            reported_up=bool(row.reported_up),
            provider_status=row.provider_status,
            consumer_status=row.consumer_status,
            promotion_status=row.promotion_status,
            provider_verified_up=bool(row.provider_verified_up),
            consumer_verified_up=bool(row.consumer_verified_up),
            promotion_verified_up=bool(row.promotion_verified_up),
            provider_verified_at=row.provider_verified_at,
            consumer_verified_at=row.consumer_verified_at,
            promotion_verified_at=row.promotion_verified_at,
            stale_at=row.stale_at,
        )
