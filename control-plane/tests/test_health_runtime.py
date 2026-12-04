"""Discoverable unit tests for readiness and background worker lifecycle."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import unittest
from unittest.mock import patch

from app import workers as worker_module
from app.api import create_app
from app.core.audit_context import current_audit_principal, mutation_evidence
from app.core.request_context import current_request_id
from app.services.health_service import HealthService
from app.services.overlay_control_health import OverlayControlHealthCache
from app.services.overlay_service import OverlayServiceError
from app.core.release import RELEASE_ID, RUNTIME_SOURCE_SHA256, SCHEMA_REVISION
from app.services.security_audit_health import SecurityAuditHealthCache
from app.workers import (
    BackgroundWorkerSettings,
    DataPlaneStatusReconciliationWorker,
    DeviceEnrollmentReconciliationWorker,
    DeviceRevocationReconciliationWorker,
    LifecycleReconciliationWorker,
    NetworkIdentityReconciliationWorker,
    NetworkDomainDNSReconciliationWorker,
    OverlayControlHealthWorker,
    PeriodicWorker,
    SecurityAuditDeliveryWorker,
    SecurityAuditHealthError,
    RouteMutationReconciliationWorker,
    WorkerManager,
)


class CountingWorker(PeriodicWorker):
    def __init__(self) -> None:
        super().__init__("counting", interval_seconds=60)
        self.completed = asyncio.Event()

    async def run_once(self) -> None:
        self.completed.set()


class LeasedCountingWorker(CountingWorker):
    distributed_safe = True


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback):
        return False


def fake_session_factory() -> FakeSession:
    return FakeSession()


class DefaultIngestorProbe:
    arguments = None

    def __init__(self, factory, *, destinations, batch_size):
        self.__class__.arguments = (factory, destinations, batch_size)

    async def ingest_once(self):
        return {"staged": 0, "ingested": 0}


class HealthServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_readiness_uses_recent_overlay_worker_snapshot(self) -> None:
        now = [100.0]
        cache = OverlayControlHealthCache(clock=lambda: now[0])
        cache.publish_success()

        async def healthy_database() -> None:
            return None

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            audit_required=False,
            overlay_required=True,
            overlay_health_cache=cache,
            overlay_snapshot_max_age_seconds=45,
        )
        ready, report = await service.readiness()
        self.assertTrue(ready)
        self.assertEqual("up", report["checks"]["overlay_control"]["status"])

        now[0] += 46
        ready, report = await service.readiness()
        self.assertFalse(ready)
        self.assertEqual("down", report["checks"]["overlay_control"]["status"])

    async def test_overlay_snapshot_tolerates_only_bounded_transient_failures(self) -> None:
        cache = OverlayControlHealthCache(failure_threshold=3)
        cache.publish_success()
        self.assertTrue(cache.publish_failure("OverlayTimeoutError").healthy)
        self.assertTrue(cache.publish_failure("OverlayTimeoutError").healthy)
        snapshot = cache.publish_failure("OverlayTimeoutError")
        self.assertFalse(snapshot.healthy)
        self.assertEqual(3, snapshot.consecutive_failures)

        recovered = cache.publish_success()
        self.assertTrue(recovered.healthy)
        self.assertEqual(0, recovered.consecutive_failures)

    async def test_overlay_snapshot_has_no_startup_grace_before_success(self) -> None:
        cache = OverlayControlHealthCache(failure_threshold=3)
        snapshot = cache.publish_failure("OverlayUnavailableError")
        self.assertFalse(snapshot.healthy)
        self.assertEqual(1, snapshot.consecutive_failures)

    async def test_readiness_uses_recent_completed_audit_snapshot(self) -> None:
        now = [100.0]
        cache = SecurityAuditHealthCache(clock=lambda: now[0])
        cache.publish({"status": "up"})

        async def healthy_database() -> None:
            return None

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            redis_required=False,
            audit_required=True,
            audit_health_cache=cache,
            audit_snapshot_max_age_seconds=30,
        )
        ready, report = await service.readiness()

        self.assertTrue(ready)
        self.assertEqual("up", report["checks"]["security_audit_delivery"]["status"])

    async def test_missing_or_expired_audit_snapshot_fails_closed(self) -> None:
        now = [100.0]
        cache = SecurityAuditHealthCache(clock=lambda: now[0])

        async def healthy_database() -> None:
            return None

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            redis_required=False,
            audit_required=True,
            audit_health_cache=cache,
            audit_snapshot_max_age_seconds=30,
        )
        ready, report = await service.readiness()
        self.assertFalse(ready)
        self.assertEqual("down", report["checks"]["security_audit_delivery"]["status"])

        cache.publish({"status": "up"})
        now[0] += 31
        ready, report = await service.readiness()
        self.assertFalse(ready)
        self.assertEqual("down", report["checks"]["security_audit_delivery"]["status"])

    async def test_unhealthy_audit_snapshot_fails_readiness(self) -> None:
        cache = SecurityAuditHealthCache()
        cache.publish({"status": "down"})

        async def healthy_database() -> None:
            return None

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            redis_required=False,
            audit_required=True,
            audit_health_cache=cache,
        )
        ready, report = await service.readiness()

        self.assertFalse(ready)
        self.assertEqual("down", report["checks"]["security_audit_delivery"]["status"])

    async def test_database_failure_makes_readiness_fail(self) -> None:
        async def failed_database() -> None:
            raise ConnectionError("database unavailable")

        service = HealthService(
            database_probe=failed_database,
            redis_configured=False,
            redis_required=False,
            audit_required=False,
        )
        ready, report = await service.readiness()

        self.assertFalse(ready)
        self.assertEqual("not_ready", report["status"])
        self.assertEqual("ConnectionError", report["checks"]["database"]["error"])
        self.assertNotIn("redis", report["checks"])

    async def test_optional_redis_failure_is_reported_without_blocking(self) -> None:
        async def healthy_database() -> None:
            return None

        async def failed_redis() -> None:
            raise ConnectionError("redis unavailable")

        service = HealthService(
            database_probe=healthy_database,
            redis_probe=failed_redis,
            redis_configured=True,
            redis_required=False,
            audit_required=False,
        )
        ready, report = await service.readiness()

        self.assertTrue(ready)
        self.assertEqual("up", report["checks"]["database"]["status"])
        self.assertEqual("down", report["checks"]["redis"]["status"])
        self.assertFalse(report["checks"]["redis"]["required"])

    async def test_required_unconfigured_redis_blocks_readiness(self) -> None:
        async def healthy_database() -> None:
            return None

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            redis_required=True,
            audit_required=False,
        )
        ready, report = await service.readiness()

        self.assertFalse(ready)
        self.assertEqual("not_configured", report["checks"]["redis"]["error"])

    async def test_stale_audit_delivery_blocks_readiness(self) -> None:
        async def healthy_database() -> None:
            return None

        async def stale_audit_delivery() -> bool:
            return False

        service = HealthService(
            database_probe=healthy_database,
            redis_configured=False,
            redis_required=False,
            audit_delivery_probe=stale_audit_delivery,
            audit_required=True,
        )
        ready, report = await service.readiness()
        self.assertFalse(ready)
        self.assertEqual("down", report["checks"]["security_audit_delivery"]["status"])


class WorkerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlay_health_worker_publishes_success_and_bounded_failure(self) -> None:
        class Preflight:
            provider = "headscale"
            checked_at = "2026-07-22T00:00:00Z"
            node_count = 5
            preauth_key_count = 4

        class Overlay:
            async def require_control_ready(self):
                return Preflight()

        cache = OverlayControlHealthCache(failure_threshold=2)
        worker = OverlayControlHealthWorker(
            overlay_service=Overlay(),  # type: ignore[arg-type]
            health_cache=cache,
        )
        await worker.run_once()
        self.assertTrue(cache.get(max_age_seconds=60).healthy)
        self.assertEqual(5, worker.last_report["node_count"])
        self.assertTrue(worker.distributed_safe)

        class FailedOverlay:
            async def require_control_ready(self):
                raise OverlayServiceError("provider timeout")

        worker.overlay_service = FailedOverlay()  # type: ignore[assignment]
        await worker.run_once()
        self.assertTrue(cache.get(max_age_seconds=60).healthy)
        await worker.run_once()
        self.assertFalse(cache.get(max_age_seconds=60).healthy)
        self.assertEqual("OverlayServiceError", worker.last_report["error_code"])

    async def test_data_plane_reconciler_is_lease_backed_with_15_75_defaults(self) -> None:
        manager = WorkerManager(
            config=BackgroundWorkerSettings(),
            process_count=3,
        )
        worker = manager.workers["data_plane_status_reconciliation"]
        self.assertIsInstance(worker, DataPlaneStatusReconciliationWorker)
        self.assertTrue(worker.distributed_safe)
        self.assertTrue(worker.require_distributed_lease)
        self.assertEqual(worker.interval, 15)
        self.assertEqual(worker.stale_seconds, 75)
        self.assertEqual(worker.batch_size, 500)

    async def test_dns_reconciler_uses_lease_and_exposes_bounded_report(self) -> None:
        lease_calls = []

        @asynccontextmanager
        async def lease(name: str, *, require_distributed: bool):
            lease_calls.append((name, require_distributed))
            yield fake_session_factory

        class Service:
            def __init__(self, _repository):
                pass

            async def reconcile_dns_mutations(self, *, limit: int, actor: str):
                self_limit = limit
                self_actor = actor
                if self_limit != 4 or self_actor != "system:network-domain-dns-reconciler":
                    raise AssertionError("unexpected DNS reconciliation contract")
                return {
                    "selected": 2,
                    "completed": 1,
                    "readback_completed": 0,
                    "replayed": 1,
                    "reconciliation_required": 1,
                    "failed": 0,
                    "missing": 0,
                    "result_codes": {
                        "replayed_completed": 1,
                        "provider_readback_failed": 1,
                    },
                }

        worker = NetworkDomainDNSReconciliationWorker(
            interval_seconds=17,
            batch_size=4,
            require_distributed_lease=True,
        )
        with (
            patch.object(worker_module, "leased_session_factory", lease),
            patch.object(worker_module, "NetworkDomainService", Service),
            self.assertLogs("app.workers", level="ERROR"),
        ):
            await worker.run_once()

        self.assertEqual(
            lease_calls,
            [("network-domain-dns-reconciliation", True)],
        )
        self.assertTrue(worker.distributed_safe)
        self.assertEqual(worker.last_report["selected"], 2)
        self.assertEqual(worker.last_report["replayed"], 1)
        self.assertEqual(worker.last_report["reconciliation_required"], 1)
        self.assertIsNone(current_audit_principal())
        self.assertEqual(mutation_evidence(), ())
        self.assertEqual(current_request_id(), "unbound")

    async def test_dns_reconciler_manager_configuration_is_replica_safe(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            network_domain_dns_reconciliation_enabled=True,
            network_domain_dns_reconciliation_interval_seconds=19,
            network_domain_dns_reconciliation_batch_size=6,
        )
        manager = WorkerManager(config=config, process_count=3)
        worker = manager.workers["network_domain_dns_reconciliation"]

        self.assertIsInstance(worker, NetworkDomainDNSReconciliationWorker)
        self.assertTrue(worker.distributed_safe)
        self.assertTrue(worker.require_distributed_lease)
        self.assertEqual(worker.interval, 19)
        self.assertEqual(worker.batch_size, 6)
        self.assertEqual(worker.status()["batch_size"], 6)
        self.assertTrue(worker.status()["require_distributed_lease"])
        self.assertTrue(
            manager.status()["configuration"][
                "network_domain_dns_reconciliation_enabled"
            ]
        )

    async def test_periodic_worker_start_is_idempotent_and_stop_is_awaited(self) -> None:
        worker = CountingWorker()

        self.assertTrue(await worker.start())
        first_task = worker._task
        await asyncio.wait_for(worker.completed.wait(), timeout=1)
        self.assertFalse(await worker.start())
        self.assertIs(first_task, worker._task)
        self.assertTrue(await worker.stop())
        self.assertFalse(worker.running)
        self.assertFalse(await worker.stop())

    async def test_manager_start_is_idempotent_in_one_process(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
        )
        worker = CountingWorker()
        manager = WorkerManager(
            config=config,
            process_count=1,
            workers={"counting": worker},
        )

        self.assertTrue(await manager.start())
        first_task = worker._task
        await asyncio.wait_for(worker.completed.wait(), timeout=1)
        self.assertFalse(await manager.start())
        self.assertIs(first_task, worker._task)
        await manager.stop()
        self.assertEqual("stopped", manager.status()["status"])

    async def test_manager_disables_in_process_workers_for_multiple_processes(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
        )
        worker = CountingWorker()
        manager = WorkerManager(
            config=config,
            process_count=2,
            workers={"counting": worker},
        )

        self.assertFalse(await manager.start())
        self.assertEqual("disabled", manager.status()["status"])
        self.assertEqual(
            "multi_process_requires_distributed_lease",
            manager.status()["reason"],
        )
        self.assertFalse(worker.running)

    async def test_manager_runs_only_lease_backed_workers_in_multiple_processes(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
            security_audit_delivery_enabled=True,
        )
        unsafe = CountingWorker()
        leased = LeasedCountingWorker()
        manager = WorkerManager(
            config=config,
            process_count=3,
            workers={"unsafe": unsafe, "leased": leased},
        )

        self.assertTrue(await manager.start())
        await asyncio.wait_for(leased.completed.wait(), timeout=1)
        self.assertFalse(unsafe.running)
        self.assertTrue(leased.running)
        self.assertEqual("running", manager.status()["status"])
        self.assertEqual(
            "unsafe_workers_disabled_in_multi_process",
            manager.status()["reason"],
        )
        await manager.stop()

    async def test_device_reconciler_is_lease_backed_and_status_exposes_config(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
            security_audit_delivery_enabled=False,
            device_enrollment_reconciliation_enabled=True,
            device_enrollment_reconciliation_interval_seconds=11,
            device_enrollment_reconciliation_stale_seconds=61,
            device_enrollment_reconciliation_lease_seconds=121,
            device_enrollment_reconciliation_batch_size=7,
        )
        manager = WorkerManager(config=config, process_count=3)
        worker = manager.workers["device_enrollment_reconciliation"]
        self.assertTrue(worker.distributed_safe)
        self.assertEqual(worker.interval, 11)
        self.assertEqual(worker.batch_size, 7)
        self.assertTrue(
            manager.status()["configuration"][
                "device_enrollment_reconciliation_enabled"
            ]
        )

    async def test_device_reconciler_reports_fail_closed_results_and_resets_context(self) -> None:
        class Reconciler:
            prefer_delivery_next = False
            results = iter(
                (
                    "bootstrap_provider_candidates_ambiguous",
                    "bootstrap_orphan_provider_revoked",
                    "bootstrap_delivery_expired_reclaimed",
                    None,
                )
            )

            def __init__(self, *_args, **_kwargs):
                pass

            async def reconcile_once(self):
                return next(self.results)

        worker = DeviceEnrollmentReconciliationWorker(
            batch_size=4,
            overlay_service=object(),  # type: ignore[arg-type]
        )
        with (
            patch.object(worker_module, "async_session_factory", fake_session_factory),
            patch.object(
                worker_module,
                "DeviceEnrollmentBootstrapReconciler",
                Reconciler,
            ),
            self.assertLogs("app.workers", level="WARNING") as logs,
        ):
            await worker.run_once()

        assert worker.last_report is not None
        self.assertEqual(worker.last_report["processed"], 3)
        self.assertEqual(worker.last_report["completed"], 2)
        self.assertEqual(worker.last_report["reconciliation_required"], 1)
        self.assertEqual(worker.last_report["failed"], 0)
        self.assertIn("remains fail-closed", "\n".join(logs.output))
        self.assertIsNone(current_audit_principal())
        self.assertEqual(mutation_evidence(), ())
        self.assertEqual(current_request_id(), "unbound")

    async def test_network_identity_reconciler_is_configured_and_reports_status(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
            security_audit_delivery_enabled=False,
            device_enrollment_reconciliation_enabled=False,
            network_identity_reconciliation_enabled=True,
            network_identity_reconciliation_interval_seconds=31,
            network_identity_reconciliation_missing_grace_seconds=121,
        )
        manager = WorkerManager(config=config, process_count=1)
        worker = manager.workers["network_identity_reconciliation"]
        self.assertIsInstance(worker, NetworkIdentityReconciliationWorker)
        self.assertEqual(worker.interval, 31)
        self.assertEqual(worker.missing_grace.total_seconds(), 121)
        self.assertTrue(
            manager.status()["configuration"][
                "network_identity_reconciliation_enabled"
            ]
        )

    async def test_control_reconcilers_are_replica_safe_in_multi_process_mode(self) -> None:
        config = BackgroundWorkerSettings(
            enabled=True,
            health_monitor_enabled=False,
            cleanup_enabled=False,
            ingress_refresh_enabled=False,
            remote_exec_timeout_enabled=False,
            security_audit_delivery_enabled=False,
            device_enrollment_reconciliation_enabled=False,
            device_revocation_reconciliation_enabled=True,
            network_identity_reconciliation_enabled=True,
            lifecycle_reconciliation_enabled=True,
            route_mutation_reconciliation_enabled=True,
        )
        manager = WorkerManager(config=config, process_count=3)
        device = manager.workers["device_revocation_reconciliation"]
        identity = manager.workers["network_identity_reconciliation"]
        lifecycle = manager.workers["lifecycle_reconciliation"]
        route = manager.workers["route_mutation_reconciliation"]
        self.assertIsInstance(device, DeviceRevocationReconciliationWorker)
        self.assertIsInstance(identity, NetworkIdentityReconciliationWorker)
        self.assertIsInstance(lifecycle, LifecycleReconciliationWorker)
        self.assertIsInstance(route, RouteMutationReconciliationWorker)
        self.assertTrue(all(item.distributed_safe for item in (device, identity, lifecycle, route)))
        self.assertTrue(identity.require_distributed_lease)
        self.assertTrue(route.require_authority_lease)


class SecurityAuditPipelineWorkerTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def healthy_report() -> dict:
        return {
            "status": "up",
            "integrity": {"valid": True, "error_code": None},
            "database_mutations": {
                "status": "up",
                "pending_count": 0,
                "stale_count": 0,
                "inconsistent_count": 0,
            },
            "database_trigger_coverage": {
                "status": "up",
                "missing_row_capture": [],
                "missing_truncate_reject": [],
                "stage_protect": True,
            },
            "delivery": {
                "status": "up",
                "stale_count": 0,
                "dead_letter_count": 0,
            },
            "missing_delivery_count": 0,
        }

    async def test_default_ingestor_receives_factory_destinations_and_batch_size(self) -> None:
        class Dispatcher:
            async def dispatch_once(self):
                return {
                    "claimed": 0,
                    "delivered": 0,
                    "retrying": 0,
                    "dead_letter": 0,
                    "lease_lost": 0,
                }

        with (
            patch.object(worker_module, "async_session_factory", fake_session_factory),
            patch.object(
                worker_module,
                "SecurityAuditDatabaseIngestor",
                DefaultIngestorProbe,
            ),
            patch.object(
                worker_module.settings.security_audit,
                "destinations",
                " siem:https://audit.example.test/events, worm:s3://audit-bucket ",
            ),
            patch.object(
                worker_module.settings.security_audit,
                "delivery_batch_size",
                37,
            ),
        ):
            SecurityAuditDeliveryWorker(dispatcher=Dispatcher())

        self.assertEqual(
            DefaultIngestorProbe.arguments,
            (
                fake_session_factory,
                (
                    "siem:https://audit.example.test/events",
                    "worm:s3://audit-bucket",
                ),
                37,
            ),
        )

    async def test_database_ingestion_precedes_delivery_and_health(self) -> None:
        events: list[str] = []

        class Ingestor:
            async def ingest_once(self):
                events.append("ingest")
                return {
                    "staged": 4,
                    "ingested": 3,
                    "deduplicated": 1,
                    "settled": 4,
                }

        class Dispatcher:
            async def dispatch_once(self):
                events.append("dispatch")
                return {
                    "claimed": 3,
                    "delivered": 3,
                    "retrying": 0,
                    "dead_letter": 0,
                    "lease_lost": 0,
                }

        health = self.healthy_report()

        class Repository:
            def __init__(self, _session):
                pass

            async def audit_health(self, **_kwargs):
                events.append("health")
                return health

        cache = SecurityAuditHealthCache()
        with (
            patch.object(worker_module, "async_session_factory", fake_session_factory),
            patch.object(worker_module, "SecurityAuditRepository", Repository),
        ):
            worker = SecurityAuditDeliveryWorker(
                dispatcher=Dispatcher(),
                database_ingestor=Ingestor(),
                health_cache=cache,
            )
            await worker.run_once()

        self.assertTrue(worker.distributed_safe)
        self.assertEqual(events, ["ingest", "dispatch", "health"])
        self.assertEqual(worker.last_report["database_staged"], 4)
        self.assertEqual(worker.last_report["database_ingested"], 3)
        self.assertEqual(worker.last_report["database_deduplicated"], 1)
        self.assertEqual(worker.last_report["database_settled"], 4)
        self.assertEqual(worker.last_report["delivered"], 3)
        self.assertIs(worker.last_report["health"], health)
        self.assertTrue(cache.get(max_age_seconds=60).healthy)

    async def test_ingestion_failure_prevents_delivery_and_health(self) -> None:
        events: list[str] = []

        class FailedIngestor:
            async def ingest_once(self):
                events.append("ingest")
                raise RuntimeError("database staging unavailable")

        class Dispatcher:
            async def dispatch_once(self):
                events.append("dispatch")
                return {}

        cache = SecurityAuditHealthCache()
        with patch.object(
            worker_module,
            "async_session_factory",
            fake_session_factory,
        ):
            worker = SecurityAuditDeliveryWorker(
                dispatcher=Dispatcher(),
                database_ingestor=FailedIngestor(),
                health_cache=cache,
            )
            with self.assertRaisesRegex(RuntimeError, "staging unavailable"):
                await worker.run_once()

        self.assertEqual(events, ["ingest"])
        self.assertIsNone(worker.last_report)
        snapshot = cache.get(max_age_seconds=60)
        self.assertIsNotNone(snapshot)
        self.assertFalse(snapshot.healthy)
        self.assertEqual("RuntimeError", snapshot.error_code)

    async def test_stale_staging_or_trigger_gap_fails_after_pipeline_report(self) -> None:
        events: list[str] = []

        class Ingestor:
            async def ingest_once(self):
                events.append("ingest")
                return {"staged": 2, "ingested": 0}

        class Dispatcher:
            async def dispatch_once(self):
                events.append("dispatch")
                return {
                    "claimed": 0,
                    "delivered": 0,
                    "retrying": 0,
                    "dead_letter": 0,
                    "lease_lost": 0,
                }

        unhealthy = self.healthy_report()
        unhealthy["status"] = "down"
        unhealthy["database_mutations"] = {
            "status": "down",
            "pending_count": 2,
            "stale_count": 2,
            "inconsistent_count": 1,
        }
        unhealthy["database_trigger_coverage"] = {
            "status": "down",
            "missing_row_capture": ["nodes"],
            "missing_truncate_reject": [],
            "stage_protect": True,
        }

        class Repository:
            def __init__(self, _session):
                pass

            async def audit_health(self, **_kwargs):
                events.append("health")
                return unhealthy

        cache = SecurityAuditHealthCache()
        with (
            patch.object(worker_module, "async_session_factory", fake_session_factory),
            patch.object(worker_module, "SecurityAuditRepository", Repository),
        ):
            worker = SecurityAuditDeliveryWorker(
                dispatcher=Dispatcher(),
                database_ingestor=Ingestor(),
                health_cache=cache,
            )
            with self.assertRaises(SecurityAuditHealthError):
                await worker.run_once()

        self.assertEqual(events, ["ingest", "dispatch", "health"])
        self.assertEqual(worker.last_report["database_staged"], 2)
        self.assertEqual(
            worker.last_report["health"]["database_mutations"]["stale_count"],
            2,
        )
        self.assertEqual(
            worker.last_report["health"]["database_trigger_coverage"][
                "missing_row_capture"
            ],
            ["nodes"],
        )
        self.assertFalse(cache.get(max_age_seconds=60).healthy)

    async def test_health_snapshot_is_decoupled_from_every_dispatch_cycle(self) -> None:
        events: list[str] = []
        clock_value = 1000.0

        class Ingestor:
            async def ingest_once(self):
                events.append("ingest")
                return {"staged": 0, "ingested": 0, "deduplicated": 0, "settled": 0}

        class Dispatcher:
            async def dispatch_once(self):
                events.append("dispatch")
                return {
                    "claimed": 5,
                    "delivered": 5,
                    "retrying": 0,
                    "dead_letter": 0,
                    "lease_lost": 0,
                }

        health = self.healthy_report()

        class Repository:
            def __init__(self, _session):
                pass

            async def audit_health(self, **_kwargs):
                events.append("health")
                return health

        cache = SecurityAuditHealthCache()
        with (
            patch.object(worker_module, "async_session_factory", fake_session_factory),
            patch.object(worker_module, "SecurityAuditRepository", Repository),
        ):
            worker = SecurityAuditDeliveryWorker(
                dispatcher=Dispatcher(),
                database_ingestor=Ingestor(),
                health_cache=cache,
                health_interval_seconds=15.0,
                clock=lambda: clock_value,
            )
            # First cycle establishes the snapshot.
            await worker.run_once()
            self.assertEqual(events, ["ingest", "dispatch", "health"])
            self.assertTrue(worker.last_report["health_refreshed"])

            # Inside the interval the outbox keeps draining without paying for
            # another whole-outbox scan.
            clock_value += 5.0
            await worker.run_once()
            self.assertEqual(
                events,
                ["ingest", "dispatch", "health", "ingest", "dispatch"],
            )
            self.assertFalse(worker.last_report["health_refreshed"])
            self.assertEqual(worker.last_report["delivered"], 5)
            self.assertIs(worker.last_report["health"], health)

            # Once the interval elapses the snapshot refreshes again.
            clock_value += 15.0
            await worker.run_once()
            self.assertEqual(events[-3:], ["ingest", "dispatch", "health"])
            self.assertTrue(worker.last_report["health_refreshed"])

        self.assertTrue(cache.get(max_age_seconds=60).healthy)

    async def test_health_interval_must_be_positive(self) -> None:
        with patch.object(
            worker_module,
            "async_session_factory",
            fake_session_factory,
        ):
            with self.assertRaisesRegex(ValueError, "health interval must be positive"):
                SecurityAuditDeliveryWorker(health_interval_seconds=0)


class ReadinessRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_liveness_stays_lightweight(self) -> None:
        app = create_app()
        route = next(route for route in app.routes if getattr(route, "path", None) == "/health")

        response = await route.endpoint()

        self.assertEqual("healthy", response["status"])
        self.assertEqual(RELEASE_ID, response["release"]["release_id"])
        self.assertEqual(
            SCHEMA_REVISION,
            response["release"]["schema_revision"],
        )
        self.assertEqual(
            RUNTIME_SOURCE_SHA256,
            response["release"]["runtime_source_sha256"],
        )
        self.assertEqual(64, len(response["release"]["runtime_source_sha256"]))

    async def test_ready_route_returns_503_for_failed_required_check(self) -> None:
        class FailedHealthService:
            async def readiness(self):
                return False, {"status": "not_ready", "checks": {}}

        app = create_app()
        app.state.health_service = FailedHealthService()
        route = next(route for route in app.routes if getattr(route, "path", None) == "/ready")

        response = await route.endpoint()

        self.assertEqual(503, response.status_code)
        payload = json.loads(response.body)
        self.assertEqual("not_ready", payload["status"])
        self.assertEqual(RELEASE_ID, payload["release"]["release_id"])
        self.assertEqual(
            RUNTIME_SOURCE_SHA256,
            payload["release"]["runtime_source_sha256"],
        )


if __name__ == "__main__":
    unittest.main()
