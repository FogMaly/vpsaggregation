from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import time

from fastapi import HTTPException
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes.desktop import (
    DesktopDispatchRequest,
    DesktopUploadInitRequest,
    complete_desktop_upload,
    dispatch_desktop_transfer,
    get_desktop_traffic,
    init_desktop_upload,
    list_desktop_devices,
    list_desktop_files,
    refresh_upload_relay_liveness,
    serve_desktop_relay_blob,
    upload_desktop_chunk,
)
from app.api.routes.transfers import get_transfer_service
from app.core.config import settings
from app.core.db import Base
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.core.principal import NodePrincipal
from app.models.data_plane import NodeDataPlaneStatusORM, NodeDataPlaneStatusReport
from app.models.file import FileManifestORM, ProviderInventoryORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.models.transfer import TransferReportORM
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.services import desktop_upload_service
from app.services.data_plane_status_service import DataPlaneStatusService
from app.services.node_service import NodeService


def _patch_clean_test_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests pass deterministically in a clean environment without .env."""
    # The v1 upload is retired for devices; these tests cover it behind its rollback switch.
    monkeypatch.setenv("CP_DESKTOP_UPLOAD_V1_ENABLED", "1")
    monkeypatch.setattr(
        settings.api,
        "secret_key",
        "test-only-deterministic-hmac-key-for-fognas-desktop-tests-0123456789",
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)


def _attach_node_credential(node: NodeORM, mgr: NodeCredentialManager) -> str:
    mat = mgr.derive(node.node_id, 1)
    node.access_token_hash = mat.token_hash
    node.access_token_prefix = mat.token_prefix
    node.access_token_version = mat.version
    node.access_token_revoked_at = None
    return mat.token


@pytest.mark.asyncio
async def test_desktop_devices_files_traffic_and_real_consumer_data_plane_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_clean_test_env(monkeypatch)
    cred_mgr = NodeCredentialManager()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    now_unix = int(time.time())

    async with session_factory() as session:
        # 1. Overseas relay VPS (must NEVER appear in desktop user device list!)
        relay = NodeORM(
            node_id="fs-us-sad-86",
            name="US Relay 86",
            ip_address="154.40.36.86",
            region="us-la",
            status=NodeStatus.ACTIVE,
            role="provider",
            roles="provider",
            last_heartbeat_at=now,
        )
        _attach_node_credential(relay, cred_mgr)

        # 2. Synology NAS (must be deterministic default target)
        nas = NodeORM(
            node_id="fs-cn-synology-sa6400",
            name="群晖 SA6400",
            ip_address="192.168.1.10",
            region="cn-home",
            status=NodeStatus.ACTIVE,
            role="consumer",
            roles="consumer",
            os_name="Synology DSM 7.2",
            disk_total_gb=8192.0,
            disk_used_pct=25.0,
            last_heartbeat_at=now,
        )
        _attach_node_credential(nas, cred_mgr)

        # 3. Windows PC named "FogNAS-PC" (must be classified as windows, NEVER as nas!)
        win = NodeORM(
            node_id="fs-win-fognas-pc",
            name="FogNAS-PC",
            ip_address="127.0.0.1",
            region="cn-desktop",
            status=NodeStatus.ACTIVE,
            role="consumer",
            roles="consumer",
            os_name="Windows 11",
            tags="desktop,win32,x64",
            disk_total_gb=1000.0,
            disk_used_pct=40.0,
            last_heartbeat_at=now,
        )
        _attach_node_credential(win, cred_mgr)
        session.add_all([relay, nas, win])
        await session.flush()

        # Enroll overseas provider in a storage pool + healthy data plane so REAL TransferService accepts it
        pool = ResourcePoolORM(
            pool_id="pool-overseas-storage",
            name="Overseas Storage",
            pool_type="storage",
            enabled=True,
        )
        session.add(pool)
        await session.flush()
        session.add(
            ResourcePoolMemberORM(
                pool_id="pool-overseas-storage",
                node_id="fs-us-sad-86",
                allocation_ratio=1.0,
                enabled=True,
            )
        )
        session.add(
            NodeDataPlaneStatusORM(
                node_id="fs-us-sad-86",
                sequence=1,
                release_sha256="a" * 64,
                process_id=1001,
                process_started_at_unix=now_unix - 10,
                observed_at=now,
                server_received_at=now,
                modes_json='["provider"]',
                reported_up=True,
                provider_status="healthy",
                consumer_status="disabled",
                promotion_status="disabled",
                provider_verified_up=True,
                provider_verified_at=now,
            )
        )

        # Registered file manifest & available overseas replica
        content_hash = "sha256:" + "e" * 64
        manifest = FileManifestORM(
            content_hash=content_hash,
            size_bytes=3_101_530_620,
            file_name="10.zip",
            allowed_principals_json='["node:fs-win-fognas-pc","node:fs-cn-synology-sa6400","node:fs-us-sad-86"]',
            created_at=now,
            updated_at=now,
        )
        inv = ProviderInventoryORM(
            inventory_id="inv_1",
            provider_id="fs-us-sad-86",
            content_hash=content_hash,
            endpoint_hint="https://154.40.36.86:18444/agent/files/" + content_hash,
            protocols="http_range",
            status="available",
            declared_sequence=1,
            declared_release_sha256="a" * 64,
            declared_process_id=1001,
            declared_process_started_at_unix=now_unix - 10,
            created_at=now,
            updated_at=now,
        )
        # Reports: user devices included, relay hop excluded
        rep_user_today = TransferReportORM(
            report_id="rep_1",
            plan_id="plan_1",
            participant_id="fs-cn-synology-sa6400",
            bytes_transferred=3 * 1024**3,
            duration_ms=290_000,
            avg_mbps=85.67,
            success=True,
            created_at=now,
        )
        rep_user_prev = TransferReportORM(
            report_id="rep_2",
            plan_id="plan_2",
            participant_id="fs-win-fognas-pc",
            bytes_transferred=1 * 1024**3,
            duration_ms=100_000,
            avg_mbps=80.0,
            success=True,
            created_at=now - timedelta(days=1),
        )
        rep_relay_internal = TransferReportORM(
            report_id="rep_3",
            plan_id="plan_3",
            participant_id="fs-us-sad-86",
            bytes_transferred=9 * 1024**3,
            duration_ms=100_000,
            avg_mbps=200.0,
            success=True,
            created_at=now,
        )
        session.add_all([manifest, inv, rep_user_today, rep_user_prev, rep_relay_internal])
        await session.commit()

        principal = NodePrincipal(node_id="fs-win-fognas-pc")

        # Verify /api/desktop/devices hides fs-us-sad-86 and classifies FogNAS-PC as windows (NOT nas)
        devices = await list_desktop_devices(principal=principal, session=session)
        assert [d.node_id for d in devices] == ["fs-cn-synology-sa6400", "fs-win-fognas-pc"]
        assert devices[0].kind == "nas"
        assert devices[0].is_default_target is True
        assert devices[1].kind == "windows"
        assert devices[1].is_default_target is False

        # Verify /api/desktop/files hides provider IDs
        files = await list_desktop_files(q=None, limit=50, principal=principal, session=session)
        assert len(files) == 1
        assert files[0].file_name == "10.zip"
        assert "fs-us-sad-86" not in files[0].model_dump_json()

        # Verify /api/desktop/traffic excludes internal relay reports & buckets with UTC+8 tz offset
        traffic = await get_desktop_traffic(days=7, tz_offset_minutes=480, principal=principal, session=session)
        assert traffic.total_transfers == 2
        assert traffic.total_gb == 4.0
        assert traffic.daily[-1].label == "今日"

        # REAL TransferService test (NO mock!):
        # Before desktop reports PUT /api/nodes/self/data-plane-status, real dispatch MUST fail consumer_gate!
        real_ts = get_transfer_service(session)
        with pytest.raises(HTTPException) as missing_dp:
            await dispatch_desktop_transfer(
                DesktopDispatchRequest(content_hash=content_hash, target_node_id="fs-win-fognas-pc"),
                principal=principal,
                session=session,
                transfer_service=real_ts,
            )
        assert missing_dp.value.status_code == 409

        # Now desktop reports consumer data-plane status (exactly like fognasd reportDataPlaneStatus)
        dp_service = DataPlaneStatusService(DataPlaneStatusRepository(session))
        await dp_service.receive(
            "fs-win-fognas-pc",
            NodeDataPlaneStatusReport(
                sequence=1,
                release_sha256="b" * 64,
                process_id=4321,
                process_started_at_unix=now_unix - 5,
                observed_at_unix=now_unix,
                modes=["consumer"],
                reported_up=True,
                provider_status="disabled",
                consumer_status="healthy",
                promotion_status="disabled",
            ),
        )
        await session.commit()

        # Now REAL dispatch to Windows desktop succeeds and produces a claimable real DownloadPlan!
        dispatched = await dispatch_desktop_transfer(
            DesktopDispatchRequest(content_hash=content_hash, target_node_id="fs-win-fognas-pc"),
            principal=principal,
            session=session,
            transfer_service=real_ts,
        )
        assert dispatched.plan_id is not None
        assert dispatched.target_node_id == "fs-win-fognas-pc"
        assert dispatched.file_name == "10.zip"

        plans = await real_ts.list_plans_for_consumer("fs-win-fognas-pc", status="active", limit=10)
        assert any(p.plan_id == dispatched.plan_id and p.file_name == "10.zip" for p in plans)

    await engine.dispose()


@pytest.mark.asyncio
async def test_desktop_upload_real_transfer_service_quota_auth_keepalive_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_clean_test_env(monkeypatch)
    cred_mgr = NodeCredentialManager()
    store = desktop_upload_service.DesktopUploadStore(root_dir=tmp_path / "uploads")
    monkeypatch.setattr(desktop_upload_service, "desktop_upload_store", store)
    from app.api.routes import desktop as desktop_route

    monkeypatch.setattr(desktop_route, "desktop_upload_store", store)
    # Keep headroom check deterministic on any test host disk
    monkeypatch.setattr(settings.transfer, "desktop_upload_min_free_bytes", 0)
    monkeypatch.setattr(settings.transfer, "desktop_upload_max_total_bytes", 10 * 1024 * 1024)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    now_unix = int(time.time())
    payload_bytes = (b"FogNAS-Real-EndToEnd-Upload-" * 22_000)[: 600_000]
    chunk_size = 256 * 1024
    content_hash = "sha256:" + hashlib.sha256(payload_bytes).hexdigest()

    class FakeRequest:
        def __init__(self, body_bytes: bytes = b"", method: str = "POST") -> None:
            self._body = body_bytes
            self.method = method
            self.headers = {"x-forwarded-proto": "https", "x-forwarded-host": "v.fogidc.com"}
            self.base_url = "https://v.fogidc.com/"

        async def body(self) -> bytes:
            return self._body

    async with session_factory() as session:
        overseas_vps = NodeORM(
            node_id="fs-us-sad-86",
            name="US VPS 86",
            ip_address="154.40.36.86",
            region="us-la",
            status=NodeStatus.ACTIVE,
            role="provider",
            roles="provider",
            last_heartbeat_at=now,
        )
        _attach_node_credential(overseas_vps, cred_mgr)

        nas = NodeORM(
            node_id="fs-cn-synology-sa6400",
            name="群晖 SA6400",
            ip_address="192.168.1.10",
            region="cn-home",
            status=NodeStatus.ACTIVE,
            role="consumer",
            roles="consumer",
            os_name="Synology DSM 7.2",
            last_heartbeat_at=now,
        )
        _attach_node_credential(nas, cred_mgr)

        win = NodeORM(
            node_id="fs-win-jimmy",
            name="Jimmy Windows",
            ip_address="127.0.0.1",
            region="cn-desktop",
            status=NodeStatus.ACTIVE,
            role="consumer",
            roles="consumer",
            os_name="Windows 11",
            tags="desktop,win32",
            last_heartbeat_at=now,
        )
        _attach_node_credential(win, cred_mgr)
        session.add_all([overseas_vps, nas, win])
        await session.commit()

        # 1. Overseas provider VPS token MUST be blocked from calling /api/desktop/uploads/*
        with pytest.raises(HTTPException) as vps_blocked:
            await init_desktop_upload(
                DesktopUploadInitRequest(
                    file_name="sneaky.bin",
                    size_bytes=len(payload_bytes),
                    content_hash=content_hash,
                    chunk_size=chunk_size,
                ),
                principal=NodePrincipal(node_id="fs-us-sad-86"),
                session=session,
            )
        assert vps_blocked.value.status_code == 403

        principal = NodePrincipal(node_id="fs-win-jimmy")

        # 2. Quota guard rejects upload exceeding desktop_upload_max_total_bytes (507)
        with pytest.raises(HTTPException) as quota_exc:
            await init_desktop_upload(
                DesktopUploadInitRequest(
                    file_name="huge.zip",
                    size_bytes=20 * 1024 * 1024,
                    content_hash="sha256:" + "1" * 64,
                    chunk_size=chunk_size,
                ),
                principal=principal,
                session=session,
            )
        assert quota_exc.value.status_code == 507

        # 3. Upload 3 chunks out of order while Synology is NOT yet online in data-plane
        init_res = await init_desktop_upload(
            DesktopUploadInitRequest(
                file_name="../nested/holiday-backup.zip",
                size_bytes=len(payload_bytes),
                content_hash=content_hash,
                chunk_size=chunk_size,
            ),
            principal=principal,
            session=session,
        )
        assert init_res.target_node_id == "fs-cn-synology-sa6400"
        for idx in (2, 0, 1):
            start = idx * chunk_size
            piece = payload_bytes[start : start + chunk_size]
            piece_sha = hashlib.sha256(piece).hexdigest()
            await upload_desktop_chunk(
                init_res.upload_id,
                idx,
                FakeRequest(piece),  # type: ignore[arg-type]
                x_chunk_sha256=f"sha256:{piece_sha}",
                principal=principal,
                session=session,
            )

        real_ts = get_transfer_service(session)

        # 4. Complete MUST NOT swallow error when target Synology has no healthy consumer status!
        with pytest.raises(HTTPException) as dispatch_fail:
            await complete_desktop_upload(
                init_res.upload_id,
                FakeRequest(method="POST"),  # type: ignore[arg-type]
                principal=principal,
                session=session,
                transfer_service=real_ts,
            )
        assert dispatch_fail.value.status_code == 409

        # 5. Now Synology reports healthy consumer data-plane status
        dp_service = DataPlaneStatusService(DataPlaneStatusRepository(session))
        await dp_service.receive(
            "fs-cn-synology-sa6400",
            NodeDataPlaneStatusReport(
                sequence=1,
                release_sha256="c" * 64,
                process_id=2020,
                process_started_at_unix=now_unix - 10,
                observed_at_unix=now_unix,
                modes=["consumer"],
                reported_up=True,
                provider_status="disabled",
                consumer_status="healthy",
                promotion_status="disabled",
            ),
        )
        await session.commit()

        # Re-init triggers instant dedup (blob already verified & staged!) and MUST preserve original file_name!
        init2 = await init_desktop_upload(
            DesktopUploadInitRequest(
                file_name="renamed-attempt.zip",
                size_bytes=len(payload_bytes),
                content_hash=content_hash,
                chunk_size=chunk_size,
            ),
            principal=principal,
            session=session,
        )
        assert init2.instant is True

        # REAL TransferService creates a real DownloadPlan using fs-cp-upload-relay in pool-desktop-upload-relay!
        comp = await complete_desktop_upload(
            init2.upload_id,
            FakeRequest(method="POST"),  # type: ignore[arg-type]
            principal=principal,
            session=session,
            transfer_service=real_ts,
        )
        assert comp.status == "completed"
        assert comp.instant is True
        assert comp.file_name == "holiday-backup.zip"  # Original filename preserved!
        assert comp.dispatch is not None
        assert comp.dispatch.plan_id is not None

        # 6. Synology claims the REAL plan and downloads via REAL signed v2 transfer_token from auth_tokens_json!
        claimed = await real_ts.claim_plan(
            comp.dispatch.plan_id,
            worker_id="synology-worker-1",
            lease_seconds=60,
        )
        assert claimed is not None
        tokens = json.loads(claimed.auth_tokens_json or "{}")
        assert "fs-cp-upload-relay" in tokens
        real_v2_token = tokens["fs-cp-upload-relay"]["token"]

        blob_resp = await serve_desktop_relay_blob(
            content_hash,
            FakeRequest(method="GET"),  # type: ignore[arg-type]
            authorization=f"Bearer {real_v2_token}",
            range_header="bytes=1000-4999",
            plan_id=claimed.plan_id,
            consumer_id="fs-cn-synology-sa6400",
        )
        assert blob_resp.status_code == 206
        streamed = b"".join([chunk async for chunk in blob_resp.body_iterator])  # type: ignore[union-attr]
        assert streamed == payload_bytes[1000:5000]

        # 7. Verify keepalive prevents 75s stale expiry during long downloads
        dp_row = (
            await session.execute(
                select(NodeDataPlaneStatusORM).where(NodeDataPlaneStatusORM.node_id == "fs-cp-upload-relay")
            )
        ).scalar_one()
        dp_row.server_received_at = datetime.utcnow() - timedelta(seconds=120)
        await session.flush()

        keepalive_res = await refresh_upload_relay_liveness(session)
        assert keepalive_res["relay_refreshed"] is True
        reconcile_res = await dp_service.reconcile_stale(limit=100)
        assert reconcile_res["stale_nodes"] == 0

        # 8. Virtual upload relay MUST NOT appear in admin NodeService.list_nodes() or count as role=provider
        node_svc = NodeService(
            NodeRepository(session),
            EventRepository(session),
            NodeMetricSampleRepository(session),
        )
        listed_nodes = await node_svc.list_nodes(limit=100)
        assert all(n.node_id != "fs-cp-upload-relay" for n in listed_nodes)
        provider_nodes = [n for n in listed_nodes if n.role == "provider"]
        assert [n.node_id for n in provider_nodes] == ["fs-us-sad-86"]
        # The relay row created in production before the internal role existed
        # still says role=provider; it stays hidden by its node ID.
        legacy_relay = await NodeRepository(session).get_by_node_id("fs-cp-upload-relay")
        legacy_relay.role = "provider"
        legacy_relay.roles = "provider"
        await session.flush()
        listed_nodes = await node_svc.list_nodes(limit=100)
        assert all(n.node_id != "fs-cp-upload-relay" for n in listed_nodes)

        # 9. Delivery auto-cleanup removes staged blob
        assert store.mark_delivered(content_hash, "fs-cn-synology-sa6400") is True
        assert store.has_blob(content_hash) is False

    await engine.dispose()
