"""Managed background workers for cleanup, node health, and core reconciliation."""
from __future__ import annotations

import asyncio
import logging
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Any, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import update

from app.core.config import ENV_FILES, settings
from app.core.db import async_session_factory
from app.core.enums import EventSeverity, EventType, NodeStatus
from app.core.overlay_config import overlay_settings
from app.core.request_context import bind_request_id, reset_request_id
from app.core.worker_lease import leased_session_factory
from app.models.node import NodeORM
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.decision_repo import DecisionRepository
from app.repositories.event_repo import EventRepository
from app.repositories.ingress_repo import IngressRepository
from app.repositories.lifecycle_repo import LifecycleRepository
from app.repositories.network_domain_repo import NetworkDomainRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.data_plane_status_service import DataPlaneStatusService
from app.services.lifecycle_service import (
    LifecycleConflictError,
    LifecycleNotFoundError,
    LifecycleProviderError,
    LifecycleService,
    expire_overlay_lifecycle_target,
    read_overlay_lifecycle_target,
)
from app.services.network_domain_service import NetworkDomainService
from app.services.network_identity_reconciliation import (
    NetworkIdentityReconciliationService,
)
from app.services.network_service import (
    NetworkAuthorizationError,
    NetworkConflictError,
    NetworkNotFoundError,
    NetworkRouteMutationError,
    NetworkService,
)
from app.services.overlay_control_health import (
    OverlayControlHealthCache,
    overlay_control_health_cache,
)
from app.services.overlay_provider import (
    HeadscaleProvider,
    OverlayCapability,
    OverlayCapabilityError,
)
from app.services.overlay_service import OverlayService, OverlayServiceError

logger = logging.getLogger(__name__)


class BackgroundWorkerSettings(BaseSettings):
    """Runtime switches for in-process workers."""

    enabled: bool = True
    health_monitor_enabled: bool = True
    cleanup_enabled: bool = True
    ingress_refresh_enabled: bool = False
    remote_exec_timeout_enabled: bool = True
    network_identity_reconciliation_enabled: bool = True
    lifecycle_reconciliation_enabled: bool = True
    route_mutation_reconciliation_enabled: bool = True
    data_plane_status_reconciliation_enabled: bool = True
    distribution_reconciliation_enabled: bool = True
    network_domain_dns_reconciliation_enabled: bool = True
    overlay_control_health_enabled: bool = True
    health_interval_seconds: float = 30.0
    overlay_control_health_interval_seconds: float = 15.0
    cleanup_interval_seconds: float = 3600.0
    ingress_refresh_interval_seconds: float = 60.0
    remote_exec_timeout_interval_seconds: float = 30.0
    remote_exec_timeout_grace_seconds: int = 30
    network_identity_reconciliation_interval_seconds: float = 30.0
    network_identity_reconciliation_missing_grace_seconds: int = 120
    lifecycle_reconciliation_interval_seconds: float = 15.0
    lifecycle_reconciliation_stale_seconds: int = 30
    lifecycle_reconciliation_batch_size: int = 10
    route_mutation_reconciliation_interval_seconds: float = 15.0
    route_mutation_reconciliation_stale_seconds: int = 30
    route_mutation_reconciliation_batch_size: int = 10
    route_authority_scan_batch_size: int = 5000
    network_domain_dns_reconciliation_interval_seconds: float = 15.0
    network_domain_dns_reconciliation_batch_size: int = 10

    model_config = SettingsConfigDict(
        env_prefix="CP_WORKERS_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )


background_worker_settings = BackgroundWorkerSettings()


class PeriodicWorker(ABC):
    """Base class with idempotent start and graceful cancellation."""

    distributed_safe = False

    def __init__(self, name: str, interval_seconds: float) -> None:
        if interval_seconds <= 0:
            raise ValueError("worker interval must be positive")
        self.name = name
        self.interval = interval_seconds
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None
        self.run_count = 0
        self.last_error: Optional[str] = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> bool:
        if self.running:
            return False
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name=f"vpsagg-{self.name}")
        logger.info("%s worker started", self.name)
        return True

    async def stop(self) -> bool:
        task = self._task
        if task is None:
            return False
        if self._stop_event is not None:
            self._stop_event.set()
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            self._task = None
            self._stop_event = None
        logger.info("%s worker stopped", self.name)
        return True

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "interval_seconds": self.interval,
            "run_count": self.run_count,
            "last_error": self.last_error,
        }

    async def _run(self) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.run_once()
                self.run_count += 1
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = type(exc).__name__
                logger.exception("%s worker iteration failed", self.name)

            if self._stop_event is None or self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    @abstractmethod
    async def run_once(self) -> None:
        """Run one worker iteration."""


class CleanupWorker(PeriodicWorker):
    """Periodically remove expired routing state and old events."""

    def __init__(self, interval_seconds: float = 3600) -> None:
        super().__init__("cleanup", interval_seconds)

    async def run_once(self) -> None:
        async with async_session_factory() as session:
            expired_ingress = await IngressRepository(session).cleanup_expired()
            expired_decisions = await DecisionRepository(session).cleanup_expired()
            deleted_events = await EventRepository(session).cleanup_old(
                settings.cleanup.event_retention_days
            )
            deleted_metrics = await NodeMetricSampleRepository(session).cleanup_old(
                max(settings.cleanup.heartbeat_retention_days, 30)
            )
            await session.commit()

        if expired_ingress:
            logger.info("Cleaned up %s expired ingresses", expired_ingress)
        if expired_decisions:
            logger.info("Cleaned up %s expired decisions", expired_decisions)
        if deleted_events:
            logger.info("Cleaned up %s old events", deleted_events)
        if deleted_metrics:
            logger.info("Cleaned up %s old metric samples", deleted_metrics)


class HealthMonitor(PeriodicWorker):
    """Mark eligible nodes offline after their heartbeat expires."""

    def __init__(self, interval_seconds: float = 30, timeout_seconds: int = 45) -> None:
        super().__init__("health_monitor", interval_seconds)
        if timeout_seconds <= 0:
            raise ValueError("heartbeat timeout must be positive")
        self.timeout = timeout_seconds

    async def run_once(self) -> None:
        cutoff = datetime.utcnow() - timedelta(seconds=self.timeout)
        async with async_session_factory() as session:
            event_repo = EventRepository(session)
            result = await session.execute(
                update(NodeORM)
                .where(
                    NodeORM.status.in_([
                        NodeStatus.ACTIVE,
                        NodeStatus.ENABLED,
                        NodeStatus.DEGRADED,
                    ]),
                    NodeORM.last_heartbeat_at.is_not(None),
                    NodeORM.last_heartbeat_at < cutoff,
                )
                .values(status=NodeStatus.OFFLINE, updated_at=datetime.utcnow())
                .returning(NodeORM.node_id, NodeORM.last_heartbeat_at)
            )
            for node_id, last_heartbeat_at in result.all():
                await event_repo.create(
                    event_id=f"evt_{uuid.uuid4().hex}",
                    event_type=EventType.NODE_DOWN,
                    source=node_id,
                    severity=EventSeverity.CRITICAL.value,
                    payload_json=(
                        f"Node {node_id} marked offline: "
                        f"no heartbeat since {last_heartbeat_at}"
                    ),
                )
                logger.warning("Node %s marked offline", node_id)
            await session.commit()


class OverlayControlHealthWorker(PeriodicWorker):
    """Publish a bounded deep Headscale preflight for cheap readiness reads."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 15,
        *,
        overlay_service: OverlayService | None = None,
        health_cache: OverlayControlHealthCache | None = None,
    ) -> None:
        super().__init__("overlay_control_health", interval_seconds)
        self.overlay_service = overlay_service or OverlayService()
        self.health_cache = (
            overlay_control_health_cache if health_cache is None else health_cache
        )
        self.last_report: dict[str, Any] | None = None

    async def run_once(self) -> None:
        try:
            preflight = await self.overlay_service.require_control_ready()
        except OverlayServiceError as exc:
            snapshot = self.health_cache.publish_failure(type(exc).__name__)
            self.last_report = {
                "status": "up" if snapshot.healthy else "down",
                "provider": "headscale",
                "error_code": snapshot.error_code,
                "consecutive_failures": snapshot.consecutive_failures,
            }
            return
        except Exception as exc:
            snapshot = self.health_cache.publish_failure(type(exc).__name__)
            self.last_report = {
                "status": "down",
                "provider": "headscale",
                "error_code": snapshot.error_code,
                "consecutive_failures": snapshot.consecutive_failures,
            }
            raise

        snapshot = self.health_cache.publish_success()
        self.last_report = {
            "status": "up",
            "provider": preflight.provider,
            "checked_at": preflight.checked_at,
            "node_count": preflight.node_count,
            "preauth_key_count": preflight.preauth_key_count,
            "consecutive_failures": snapshot.consecutive_failures,
        }

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class DataPlaneStatusReconciliationWorker(PeriodicWorker):
    """Mark stale provider/consumer processes offline under one DB lease."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 15,
        *,
        stale_seconds: int = 75,
        batch_size: int = 500,
        require_distributed_lease: bool = False,
    ) -> None:
        super().__init__("data_plane_status_reconciliation", interval_seconds)
        self.stale_seconds = stale_seconds
        self.batch_size = batch_size
        self.require_distributed_lease = require_distributed_lease
        self.last_report: dict[str, Any] | None = None

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_dps_{uuid.uuid4().hex}")
        try:
            async with leased_session_factory(
                "data-plane-status-reconciliation",
                require_distributed=self.require_distributed_lease,
            ) as session_factory:
                if session_factory is None:
                    self.last_report = {
                        "lease_acquired": False,
                        "stale_nodes": 0,
                        "inventory_unavailable": 0,
                        "inventory_expired": 0,
                    }
                    return
                async with session_factory() as session:
                    from app.api.routes.desktop import refresh_upload_relay_liveness

                    relay_report = await refresh_upload_relay_liveness(session)
                    service = DataPlaneStatusService(
                        DataPlaneStatusRepository(session),
                        stale_after_seconds=self.stale_seconds,
                    )
                    report = await service.reconcile_stale(limit=self.batch_size)
                    await session.commit()
                    self.last_report = {"lease_acquired": True, **relay_report, **report}
        finally:
            reset_request_id(request_token)

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class NetworkDomainDNSReconciliationWorker(PeriodicWorker):
    """Recover durable Cloudflare DNS mutations."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 15,
        *,
        batch_size: int = 10,
        require_distributed_lease: bool = False,
    ) -> None:
        super().__init__("network_domain_dns_reconciliation", interval_seconds)
        self.batch_size = batch_size
        self.require_distributed_lease = require_distributed_lease
        self.last_report: dict[str, Any] | None = None

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_nddns_{uuid.uuid4().hex}")
        try:
            async with leased_session_factory(
                "network-domain-dns-reconciliation",
                require_distributed=self.require_distributed_lease,
            ) as session_factory:
                if session_factory is None:
                    self.last_report = {"lease_acquired": False, "selected": 0}
                    return
                async with session_factory() as session:
                    report = await NetworkDomainService(
                        NetworkDomainRepository(session)
                    ).reconcile_dns_mutations(
                        limit=self.batch_size,
                        actor="system:network-domain-dns-reconciler",
                    )
                self.last_report = {"lease_acquired": True, **report}
        finally:
            reset_request_id(request_token)

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class IngressRefreshWorker(PeriodicWorker):
    """Refresh published ingress leases before expiration."""

    def __init__(self, interval_seconds: float = 60) -> None:
        super().__init__("ingress_refresh", interval_seconds)

    async def run_once(self) -> None:
        async with async_session_factory() as session:
            ingress_repo = IngressRepository(session)
            for ingress in await ingress_repo.list_published():
                if ingress.expires_at is None:
                    continue
                time_left = (ingress.expires_at - datetime.utcnow()).total_seconds()
                if time_left < 30:
                    new_expires = datetime.utcnow() + timedelta(seconds=ingress.ttl_seconds)
                    await ingress_repo.update_by_ingress_id(
                        ingress.ingress_id,
                        {"expires_at": new_expires},
                    )
            await session.commit()


class RemoteExecTimeoutWorker(PeriodicWorker):
    """Close tasks whose Agent disappeared before returning a result."""

    def __init__(self, interval_seconds: float = 30, grace_seconds: int = 30) -> None:
        super().__init__("remote_exec_timeout", interval_seconds)
        self.grace_seconds = grace_seconds

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_rex_timeout_{uuid.uuid4().hex}")
        try:
            async with async_session_factory() as session:
                expired = await RemoteExecRepository(session).expire_overdue_running(
                    grace_seconds=self.grace_seconds,
                )
                await session.commit()
        finally:
            reset_request_id(request_token)
        if expired:
            logger.warning("Expired %s remote execution tasks without results", expired)


async def _publish_headscale_route(
    overlay: OverlayService,
    provider: str,
    provider_node_id: str,
    prefix: str,
    enabled: bool,
) -> list[str]:
    adapter = HeadscaleProvider(overlay)
    if provider != adapter.name or overlay.config.provider != adapter.name:
        raise OverlayServiceError("route provider is not configured")
    try:
        adapter.capabilities.require(adapter.name, OverlayCapability.ROUTE_APPROVAL)
    except OverlayCapabilityError as exc:
        raise OverlayServiceError("route provider cannot approve routes") from exc
    return await adapter.set_route_approval(
        provider_node_id,
        prefix,
        enabled=enabled,
    )


async def _read_headscale_route(
    overlay: OverlayService,
    provider: str,
    provider_node_id: str,
    _prefix: str,
) -> list[str]:
    adapter = HeadscaleProvider(overlay)
    if provider != adapter.name or overlay.config.provider != adapter.name:
        raise OverlayServiceError("route provider is not configured")
    try:
        adapter.capabilities.require(adapter.name, OverlayCapability.ROUTE_READBACK)
        observed = await adapter.read_route_state(provider_node_id)
    except OverlayCapabilityError as exc:
        raise OverlayServiceError("route provider cannot read routes") from exc
    return list(observed.enabled_routes)


class LifecycleReconciliationWorker(PeriodicWorker):
    """Retry durable identity/node revocations after crashes or Provider errors."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 15,
        *,
        stale_seconds: int = 30,
        batch_size: int = 10,
        overlay_service: OverlayService | None = None,
    ) -> None:
        super().__init__("lifecycle_reconciliation", interval_seconds)
        self.stale_after = timedelta(seconds=stale_seconds)
        self.batch_size = batch_size
        self.overlay_service = overlay_service or OverlayService()
        self.last_report: dict[str, Any] | None = None

    def _service(self, session) -> LifecycleService:
        return LifecycleService(
            LifecycleRepository(session),
            provider_expire=(
                lambda provider, kind, resource_id: expire_overlay_lifecycle_target(
                    self.overlay_service, provider, kind, resource_id
                )
            ),
            provider_readback=(
                lambda provider, kind, resource_id: read_overlay_lifecycle_target(
                    self.overlay_service, provider, kind, resource_id
                )
            ),
        )

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_lcm_{uuid.uuid4().hex}")
        try:
            now = datetime.utcnow()
            async with async_session_factory() as session:
                mutation_ids = await LifecycleRepository(session).reconcilable_mutation_ids(
                    now=now,
                    stale_before=now - self.stale_after,
                    limit=self.batch_size,
                )
            report = {
                "selected": len(mutation_ids),
                "completed": 0,
                "reconciliation_required": 0,
                "lease_conflicts": 0,
                "missing": 0,
            }
            for mutation_id in mutation_ids:
                async with async_session_factory() as session:
                    try:
                        result = await self._service(session).reconcile(
                            mutation_id,
                            actor="system:lifecycle-reconciler",
                        )
                    except LifecycleConflictError:
                        report["lease_conflicts"] += 1
                    except LifecycleNotFoundError:
                        report["missing"] += 1
                    except LifecycleProviderError:
                        report["reconciliation_required"] += 1
                    else:
                        if result.status.value == "completed":
                            report["completed"] += 1
                        else:
                            report["reconciliation_required"] += 1
            self.last_report = report
        finally:
            reset_request_id(request_token)

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class RouteMutationReconciliationWorker(PeriodicWorker):
    """Scan and reconcile durable route outbox rows."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 15,
        *,
        stale_seconds: int = 30,
        batch_size: int = 10,
        authority_batch_size: int = 5000,
        overlay_service: OverlayService | None = None,
        require_authority_lease: bool = False,
    ) -> None:
        super().__init__("route_mutation_reconciliation", interval_seconds)
        self.stale_after = timedelta(seconds=stale_seconds)
        self.batch_size = batch_size
        self.authority_batch_size = authority_batch_size
        self.overlay_service = overlay_service or OverlayService()
        self.require_authority_lease = require_authority_lease
        self.last_report: dict[str, Any] | None = None

    async def _reconcile_authority(self, report: dict[str, Any]) -> None:
        async with leased_session_factory(
            "route-authority-reconciliation",
            require_distributed=self.require_authority_lease,
        ) as session_factory:
            report["authority_lease_acquired"] = session_factory is not None
            if session_factory is None:
                return
            async with session_factory() as session:
                route_ids = await NetworkRepository(session).authoritative_route_ids(
                    limit=self.authority_batch_size
                )
            report["authority_selected"] = len(route_ids)
            if not route_ids:
                return

            provider_routes: dict[str, list[str]] = {}
            try:
                for node in await self.overlay_service.list_nodes():
                    if node.id:
                        provider_routes[node.id] = list(node.approved_routes)
            except OverlayServiceError:
                report["authority_unavailable"] = len(route_ids)
                return

            async def authority_readback(
                provider: str, provider_node_id: str, _prefix: str
            ) -> list[str]:
                if (
                    provider != "headscale"
                    or self.overlay_service.config.provider != "headscale"
                    or provider_node_id not in provider_routes
                ):
                    raise OverlayServiceError("route provider node is unavailable")
                return provider_routes[provider_node_id]

            for route_id in route_ids:
                async with session_factory() as session:
                    service = NetworkService(
                        NetworkRepository(session),
                        NodeRepository(session),
                    )
                    try:
                        authority = await service.verify_route_authority(
                            route_id,
                            actor="system:route-authority-reconciler",
                            publisher=(
                                lambda provider, provider_node_id, prefix, enabled: _publish_headscale_route(
                                    self.overlay_service, provider, provider_node_id, prefix, enabled
                                )
                            ),
                            readback=authority_readback,
                        )
                    except NetworkConflictError:
                        report["lease_conflicts"] += 1
                    except NetworkNotFoundError:
                        report["missing"] += 1
                    except (
                        NetworkRouteMutationError,
                        OverlayServiceError,
                        NetworkAuthorizationError,
                    ):
                        report["authority_unavailable"] += 1
                    else:
                        if authority["status"] == "repaired":
                            report["authority_repaired"] += 1
                        else:
                            report["authority_consistent"] += 1

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_nrm_{uuid.uuid4().hex}")
        try:
            now = datetime.utcnow()
            async with async_session_factory() as session:
                mutation_ids = await NetworkRepository(session).reconcilable_route_mutation_ids(
                    now=now,
                    stale_before=now - self.stale_after,
                    limit=self.batch_size,
                )
            report = {
                "selected": len(mutation_ids),
                "completed": 0,
                "reconciliation_required": 0,
                "lease_conflicts": 0,
                "missing": 0,
                "authority_selected": 0,
                "authority_consistent": 0,
                "authority_repaired": 0,
                "authority_unavailable": 0,
                "authority_lease_acquired": False,
            }
            for mutation_id in mutation_ids:
                async with async_session_factory() as session:
                    service = NetworkService(
                        NetworkRepository(session),
                        NodeRepository(session),
                    )
                    try:
                        await service.reconcile_route_mutation(
                            mutation_id,
                            actor="system:route-mutation-reconciler",
                            publisher=(
                                lambda provider, provider_node_id, prefix, enabled: _publish_headscale_route(
                                    self.overlay_service, provider, provider_node_id, prefix, enabled
                                )
                            ),
                            readback=(
                                lambda provider, provider_node_id, prefix: _read_headscale_route(
                                    self.overlay_service, provider, provider_node_id, prefix
                                )
                            ),
                        )
                    except NetworkConflictError:
                        report["lease_conflicts"] += 1
                    except NetworkNotFoundError:
                        report["missing"] += 1
                    except NetworkRouteMutationError:
                        report["reconciliation_required"] += 1
                    else:
                        report["completed"] += 1

            await self._reconcile_authority(report)
            self.last_report = report
        finally:
            reset_request_id(request_token)

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class NetworkIdentityReconciliationWorker(PeriodicWorker):
    """Detect identity/provider drift and converge it through lifecycle outbox."""

    distributed_safe = True

    def __init__(
        self,
        interval_seconds: float = 30,
        *,
        missing_grace_seconds: int = 120,
        overlay_service: OverlayService | None = None,
        require_distributed_lease: bool = False,
    ) -> None:
        super().__init__("network_identity_reconciliation", interval_seconds)
        self.missing_grace = timedelta(seconds=missing_grace_seconds)
        self.overlay_service = overlay_service or OverlayService()
        self.require_distributed_lease = require_distributed_lease
        self.last_report: dict[str, Any] | None = None

    async def run_once(self) -> None:
        request_token = bind_request_id(f"wrk_nid_{uuid.uuid4().hex}")
        try:
            async with leased_session_factory(
                "network-identity-reconciliation",
                require_distributed=self.require_distributed_lease,
            ) as session_factory:
                if session_factory is None:
                    self.last_report = {
                        "lease_acquired": False,
                        "skipped": 1,
                        "reason": "lease_held_or_unsupported_database",
                    }
                    return
                async with session_factory() as session:
                    lifecycle = LifecycleService(
                        LifecycleRepository(session),
                        provider_expire=(
                            lambda provider, kind, resource_id: expire_overlay_lifecycle_target(
                                self.overlay_service, provider, kind, resource_id
                            )
                        ),
                        provider_readback=(
                            lambda provider, kind, resource_id: read_overlay_lifecycle_target(
                                self.overlay_service, provider, kind, resource_id
                            )
                        ),
                    )
                    report = await NetworkIdentityReconciliationService(
                        NetworkRepository(session),
                        lifecycle,
                        self.overlay_service,
                        missing_grace=self.missing_grace,
                    ).reconcile()
                    self.last_report = {"lease_acquired": True, **report}
        finally:
            reset_request_id(request_token)

    def status(self) -> dict[str, Any]:
        return {**super().status(), "last_report": self.last_report}


class DistributionReconciliationWorker(PeriodicWorker):
    """Reconcile terminal task failures; stage progress is driven by receipts."""

    distributed_safe = True

    def __init__(self):
        super().__init__("distribution_reconciliation", 15)

    async def run_once(self):
        from app.services.distribution_service import reconcile_distribution_failures

        request_token = bind_request_id(f"wrk_dist_{uuid.uuid4().hex}")
        try:
            async with async_session_factory() as session:
                await reconcile_distribution_failures(session)
                await session.commit()
        finally:
            reset_request_id(request_token)


class WorkerManager:
    """Own all in-process workers and expose their runtime state."""

    def __init__(
        self,
        *,
        config: Optional[BackgroundWorkerSettings] = None,
        process_count: int = 1,
        workers: Optional[dict[str, PeriodicWorker]] = None,
    ) -> None:
        self.config = config or background_worker_settings
        self.process_count = process_count
        self.workers = workers if workers is not None else self._build_workers()
        self._state = "new"
        self._reason: Optional[str] = None
        self._lock = asyncio.Lock()
        self._active_worker_names: set[str] = set()

    @classmethod
    def from_application_settings(cls) -> "WorkerManager":
        return cls(process_count=settings.api.workers)

    def _build_workers(self) -> dict[str, PeriodicWorker]:
        workers: dict[str, PeriodicWorker] = {}
        if self.config.distribution_reconciliation_enabled:
            workers["distribution_reconciliation"] = DistributionReconciliationWorker()
        if (
            self.config.overlay_control_health_enabled
            and overlay_settings.provider != "disabled"
        ):
            workers["overlay_control_health"] = OverlayControlHealthWorker(
                interval_seconds=self.config.overlay_control_health_interval_seconds,
            )
        if self.config.health_monitor_enabled:
            workers["health_monitor"] = HealthMonitor(
                interval_seconds=self.config.health_interval_seconds,
                timeout_seconds=settings.heartbeat.timeout_seconds,
            )
        if self.config.data_plane_status_reconciliation_enabled:
            workers["data_plane_status_reconciliation"] = DataPlaneStatusReconciliationWorker(
                interval_seconds=settings.data_plane.worker_interval_seconds,
                stale_seconds=settings.data_plane.stale_after_seconds,
                batch_size=settings.data_plane.worker_batch_size,
                require_distributed_lease=self.process_count > 1,
            )
        if self.config.network_domain_dns_reconciliation_enabled:
            workers["network_domain_dns_reconciliation"] = NetworkDomainDNSReconciliationWorker(
                interval_seconds=self.config.network_domain_dns_reconciliation_interval_seconds,
                batch_size=self.config.network_domain_dns_reconciliation_batch_size,
                require_distributed_lease=self.process_count > 1,
            )
        if self.config.cleanup_enabled:
            workers["cleanup"] = CleanupWorker(
                interval_seconds=self.config.cleanup_interval_seconds,
            )
        if self.config.ingress_refresh_enabled:
            workers["ingress_refresh"] = IngressRefreshWorker(
                interval_seconds=self.config.ingress_refresh_interval_seconds,
            )
        if self.config.remote_exec_timeout_enabled:
            workers["remote_exec_timeout"] = RemoteExecTimeoutWorker(
                interval_seconds=self.config.remote_exec_timeout_interval_seconds,
                grace_seconds=self.config.remote_exec_timeout_grace_seconds,
            )
        if self.config.network_identity_reconciliation_enabled:
            workers["network_identity_reconciliation"] = NetworkIdentityReconciliationWorker(
                interval_seconds=self.config.network_identity_reconciliation_interval_seconds,
                missing_grace_seconds=self.config.network_identity_reconciliation_missing_grace_seconds,
                require_distributed_lease=self.process_count > 1,
            )
        if self.config.lifecycle_reconciliation_enabled:
            workers["lifecycle_reconciliation"] = LifecycleReconciliationWorker(
                interval_seconds=self.config.lifecycle_reconciliation_interval_seconds,
                stale_seconds=self.config.lifecycle_reconciliation_stale_seconds,
                batch_size=self.config.lifecycle_reconciliation_batch_size,
            )
        if self.config.route_mutation_reconciliation_enabled:
            workers["route_mutation_reconciliation"] = RouteMutationReconciliationWorker(
                interval_seconds=self.config.route_mutation_reconciliation_interval_seconds,
                stale_seconds=self.config.route_mutation_reconciliation_stale_seconds,
                batch_size=self.config.route_mutation_reconciliation_batch_size,
                authority_batch_size=self.config.route_authority_scan_batch_size,
                require_authority_lease=self.process_count > 1,
            )
        return workers

    async def start(self) -> bool:
        async with self._lock:
            if self._state == "running":
                return False
            if not self.config.enabled:
                self._state = "disabled"
                self._reason = "disabled_by_configuration"
                return False
            if not self.workers:
                self._state = "disabled"
                self._reason = "no_workers_enabled"
                return False

            eligible = self.workers
            if self.process_count > 1:
                eligible = {
                    name: worker
                    for name, worker in self.workers.items()
                    if worker.distributed_safe
                }
                if not eligible:
                    self._state = "disabled"
                    self._reason = "multi_process_requires_distributed_lease"
                    return False

            started: list[PeriodicWorker] = []
            try:
                for name, worker in eligible.items():
                    if await worker.start():
                        started.append(worker)
                        self._active_worker_names.add(name)
            except Exception:
                for worker in reversed(started):
                    await worker.stop()
                self._state = "failed"
                self._reason = "worker_start_failed"
                self._active_worker_names.clear()
                logger.exception("Failed to start background workers")
                return False

            self._state = "running"
            self._reason = None
            return True

    async def stop(self) -> None:
        async with self._lock:
            for name in reversed(tuple(self.workers)):
                if name in self._active_worker_names:
                    await self.workers[name].stop()
            self._active_worker_names.clear()
            if self._state != "disabled":
                self._state = "stopped"

    def status(self) -> dict[str, Any]:
        state = self._state
        if state == "running" and any(
            not self.workers[name].running or self.workers[name].last_error is not None
            for name in self._active_worker_names
        ):
            state = "degraded"
        return {
            "status": state,
            "reason": self._reason,
            "process_count": self.process_count,
            "configuration": {
                "enabled": self.config.enabled,
                "distribution_reconciliation_enabled": self.config.distribution_reconciliation_enabled,
                "health_monitor_enabled": self.config.health_monitor_enabled,
                "overlay_control_health_enabled": (
                    self.config.overlay_control_health_enabled
                    and overlay_settings.provider != "disabled"
                ),
                "data_plane_status_reconciliation_enabled": (
                    self.config.data_plane_status_reconciliation_enabled
                ),
                "network_domain_dns_reconciliation_enabled": (
                    self.config.network_domain_dns_reconciliation_enabled
                ),
                "cleanup_enabled": self.config.cleanup_enabled,
                "ingress_refresh_enabled": self.config.ingress_refresh_enabled,
                "remote_exec_timeout_enabled": self.config.remote_exec_timeout_enabled,
                "network_identity_reconciliation_enabled": (
                    self.config.network_identity_reconciliation_enabled
                ),
                "lifecycle_reconciliation_enabled": self.config.lifecycle_reconciliation_enabled,
                "route_mutation_reconciliation_enabled": (
                    self.config.route_mutation_reconciliation_enabled
                ),
            },
            "workers": {name: worker.status() for name, worker in self.workers.items()},
        }
