from __future__ import annotations

from datetime import datetime
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request

from fastapi import Request
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.provider_server import (
    FileCatalog,
    TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    build_handler,
)
from app.agent.transfer_auth import issue_transfer_token
from app.api.routes.desktop import (
    DesktopUploadInitRequest,
    cleanup_multi_node_replicas,
    complete_desktop_upload,
    init_desktop_upload,
)
from app.api.routes.transfers import get_transfer_service
from app.core.config import settings
from app.core.db import Base
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.core.principal import NodePrincipal
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import FileManifestORM, ProviderInventoryORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.models.transfer import TransferRequestCreate
from app.services import desktop_upload_service


def _patch_clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The v1 upload is retired for devices; these tests cover it behind its rollback switch.
    monkeypatch.setenv("CP_DESKTOP_UPLOAD_V1_ENABLED", "1")
    monkeypatch.setattr(
        settings.api,
        "secret_key",
        "test-only-deterministic-hmac-key-for-fognas-multinode-tests-0123456789",
    )
    monkeypatch.setattr(settings.transfer, "desktop_upload_multi_node_enabled", True)
    monkeypatch.setattr(settings.transfer, "desktop_upload_multi_node_count", 3)
    monkeypatch.setattr(settings.transfer, "desktop_upload_multi_node_min_bytes", 1024 * 1024)
    monkeypatch.setattr(
        desktop_upload_service,
        "desktop_upload_store",
        desktop_upload_service.DesktopUploadStore(root_dir=tmp_path / "cp_staging"),
    )
    from app.api.routes import desktop as desktop_route_mod

    monkeypatch.setattr(
        desktop_route_mod,
        "desktop_upload_store",
        desktop_upload_service.desktop_upload_store,
    )


def _attach_cred(node: NodeORM, mgr: NodeCredentialManager) -> str:
    mat = mgr.derive(node.node_id, 1)
    node.access_token_hash = mat.token_hash
    node.access_token_prefix = mat.token_prefix
    node.access_token_version = mat.version
    node.access_token_revoked_at = None
    return mat.token


class _LiveProviderServer:
    def __init__(self, root: Path, node_id: str, node_token: str) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.node_id = node_id
        self.node_token = node_token
        self.catalog = FileCatalog(self.root)
        handler = build_handler(
            self.catalog,
            node_id=node_id,
            node_token=node_token,
            transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
            require_localapi_identity=False,
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = int(self.httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _make_dummy_request() -> Request:
    return Request(
        {
            "type": "http",
            "scheme": "https",
            "server": ("v.fogidc.com", 443),
            "path": "/api/desktop/uploads/complete",
            "headers": [],
            "query_string": b"",
            "method": "POST",
        }
    )


@pytest.mark.asyncio
async def test_multi_node_upload_end_to_end_three_real_providers_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Real end-to-end test across 3 live provider_server instances:
    1. Control plane stripes chunks round-robin across 3 overseas Providers (0 CP staging bytes, no provider_id leak).
    2. Client uploads 1/3 chunks directly to each Provider with HMAC upload-v1 Bearer tokens.
    3. Unauthorized chunk PUT is rejected with 401.
    4. Complete triggers parallel peer-to-peer chunk sync & full SHA-256 assembly on all 3 Providers.
    5. All 3 Providers immediately serve HTTP Range 206 for the assembled replica.
    6. Post-delivery cleanup removes temporary replicas from all 3 Providers.
    """
    _patch_clean_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VPSAGG_UPLOAD_MIN_FREE_BYTES", "1048576")
    cred_mgr = NodeCredentialManager()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    now_unix = int(time.time())
    provider_specs = [
        ("fs-us-p1", "US Node 1", "us-la", 400.0, 500.0),
        ("fs-jp-p2", "JP Node 2", "jp-tyo", 350.0, 450.0),
        ("fs-sg-p3", "SG Node 3", "sg-sin", 300.0, 400.0),
    ]
    servers: list[_LiveProviderServer] = []

    try:
        async with session_factory() as session:
            pool = ResourcePoolORM(
                pool_id="pool-overseas-storage",
                name="Overseas Storage",
                pool_type="storage",
                enabled=True,
            )
            session.add(pool)
            await session.flush()

            for idx, (pid, name, region, free_gb, bw_mbps) in enumerate(provider_specs):
                node = NodeORM(
                    node_id=pid,
                    name=name,
                    ip_address="127.0.0.1",
                    region=region,
                    status=NodeStatus.ACTIVE,
                    role="provider",
                    roles="provider",
                    disk_total_gb=free_gb,
                    disk_used_pct=10.0,
                    free_bandwidth_mbps=bw_mbps,
                    last_heartbeat_at=now,
                )
                tok = _attach_cred(node, cred_mgr)
                srv = _LiveProviderServer(tmp_path / pid, pid, tok)
                servers.append(srv)
                session.add(node)
                await session.flush()

                session.add(
                    ResourcePoolMemberORM(
                        pool_id="pool-overseas-storage",
                        node_id=pid,
                        allocation_ratio=1.0,
                        enabled=True,
                    )
                )
                session.add(
                    NodeDataPlaneStatusORM(
                        node_id=pid,
                        sequence=idx + 1,
                        release_sha256="b" * 64,
                        process_id=2000 + idx,
                        process_started_at_unix=now_unix - 20,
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
                # Existing inventory hint lets control plane discover the live loopback HTTP port
                session.add(
                    ProviderInventoryORM(
                        inventory_id=f"inv_seed_{pid}",
                        provider_id=pid,
                        content_hash="sha256:" + "0" * 64,
                        endpoint_hint=f"{srv.base_url}/agent/files/sha256:{'0' * 64}",
                        protocols="http_range",
                        status="available",
                        declared_sequence=idx + 1,
                        declared_release_sha256="b" * 64,
                        declared_process_id=2000 + idx,
                        declared_process_started_at_unix=now_unix - 20,
                    )
                )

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
            _attach_cred(nas, cred_mgr)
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
                last_heartbeat_at=now,
            )
            _attach_cred(win, cred_mgr)
            session.add_all([nas, win])
            await session.commit()

            # Prepare 1.5 MiB test file (6 chunks of 256 KiB each)
            chunk_size = 256 * 1024
            raw_data = b"".join(
                bytes([(i * 37 + j) % 251 for j in range(chunk_size)])
                for i in range(6)
            )
            content_hash = f"sha256:{hashlib.sha256(raw_data).hexdigest()}"
            win_principal = NodePrincipal(node_id="fs-win-fognas-pc")

            init_resp = await init_desktop_upload(
                DesktopUploadInitRequest(
                    file_name="multi-node-movie.bin",
                    size_bytes=len(raw_data),
                    content_hash=content_hash,
                    chunk_size=chunk_size,
                    target_node_id="fs-cn-synology-sa6400",
                    auto_dispatch=False,
                    cleanup_after_delivery=True,
                    supports_multi_node=True,
                ),
                principal=win_principal,
                session=session,
            )

            assert init_resp.mode == "multi_node"
            assert len(init_resp.targets) == 3
            # Zero control-plane staging disk used!
            assert desktop_upload_service.desktop_upload_store.staging_usage_bytes() == 0
            # Never expose overseas VPS node IDs to desktop client!
            dumped = init_resp.model_dump_json()
            for pid, _, _, _, _ in provider_specs:
                assert pid not in dumped

            # Verify bad token is rejected on Provider chunk PUT
            bad_url = init_resp.targets[0].upload_url_template.replace("{chunk_index}", "0")
            bad_req = urllib.request.Request(
                bad_url,
                data=b"",
                method="PUT",
                headers={"Authorization": "Bearer invalid.token"},
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(bad_req, timeout=5)
            assert exc_info.value.code == 401

            # Upload each striped chunk directly to its assigned real Provider
            seen_chunks: set[int] = set()
            for target in init_resp.targets:
                assert len(target.chunk_indices) == 2
                for idx in target.chunk_indices:
                    seen_chunks.add(idx)
                    slice_bytes = raw_data[idx * chunk_size : (idx + 1) * chunk_size]
                    chunk_sha = f"sha256:{hashlib.sha256(slice_bytes).hexdigest()}"
                    put_url = target.upload_url_template.replace("{chunk_index}", str(idx))
                    req = urllib.request.Request(
                        put_url,
                        data=slice_bytes,
                        method="PUT",
                        headers={
                            "Authorization": f"Bearer {target.upload_token}",
                            "X-Chunk-SHA256": chunk_sha,
                        },
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        assert resp.status == 200
            assert seen_chunks == {0, 1, 2, 3, 4, 5}

            # Complete: triggers parallel overseas peer-to-peer chunk sync + full SHA-256 verification
            transfer_service = get_transfer_service(session)
            complete_resp = await complete_desktop_upload(
                init_resp.upload_id,
                _make_dummy_request(),
                principal=win_principal,
                session=session,
                transfer_service=transfer_service,
            )
            assert complete_resp.status == "completed"
            assert complete_resp.content_hash == content_hash

            # All 3 overseas Providers must now be registered as available inventory replicas in DB
            inv_rows = list(
                (
                    await session.execute(
                        select(ProviderInventoryORM).where(
                            ProviderInventoryORM.content_hash == content_hash,
                            ProviderInventoryORM.status == "available",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert {r.provider_id for r in inv_rows} == {"fs-us-p1", "fs-jp-p2", "fs-sg-p3"}

            # All 3 live Providers must immediately serve Range 206 with exact bytes!
            for srv in servers:
                tok = issue_transfer_token(
                    srv.node_token,
                    provider_id=srv.node_id,
                    consumer_id="fs-cn-synology-sa6400",
                    content_hash=content_hash,
                    plan_id="plan_verify_1",
                    overlay_provider="direct_https",
                    provider_peer_id=srv.node_id,
                    consumer_peer_id="fs-cn-synology-sa6400",
                    range_start=0,
                    range_length=len(raw_data),
                    ttl_seconds=60,
                )
                range_req = urllib.request.Request(
                    f"{srv.base_url}/agent/files/{content_hash}",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "Range": "bytes=1024-5119",
                        "X-VPSAgg-Consumer-ID": "fs-cn-synology-sa6400",
                        "X-VPSAgg-Plan-ID": "plan_verify_1",
                    },
                )
                with urllib.request.urlopen(range_req, timeout=10) as resp:
                    assert resp.status == 206
                    assert resp.read() == raw_data[1024:5120]
                # Temporary chunk dir must already be cleaned up
                assert not (srv.root / ".fognas_uploads" / init_resp.upload_id).exists()

            # Simulate NAS delivery completion -> post-delivery auto-cleanup across all 3 Providers
            cleaned, replica_providers = desktop_upload_service.desktop_upload_store.mark_delivered_with_replicas(
                content_hash,
                "fs-cn-synology-sa6400",
            )
            assert cleaned is True
            assert len(replica_providers) == 3
            await cleanup_multi_node_replicas(
                session,
                content_hash=content_hash,
                replica_providers=replica_providers,
            )
            for srv in servers:
                assert srv.catalog.get(content_hash) is None
                assert not (srv.root / ".fognas_replicas" / content_hash.replace(":", "_")).exists()
    finally:
        for srv in servers:
            srv.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_default_16mb_multi_source_planner_uses_three_overseas_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With multi_source_min_bytes lowered to 16 MiB, a 20 MiB uploaded file automatically
    plans a multi_source download across all 3 overseas Providers by default."""
    monkeypatch.setattr(
        settings.api,
        "secret_key",
        "test-only-deterministic-hmac-key-for-fognas-multinode-tests-0123456789",
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    assert settings.transfer.multi_source_min_bytes == 16 * 1024 * 1024

    cred_mgr = NodeCredentialManager()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    now_unix = int(time.time())
    content_hash = "sha256:" + "d" * 64
    size_20mb = 20 * 1024 * 1024

    try:
        async with session_factory() as session:
            pool = ResourcePoolORM(
                pool_id="pool-overseas",
                name="Overseas",
                pool_type="storage",
                enabled=True,
            )
            session.add(pool)
            await session.flush()

            providers = [
                ("fs-us-1", "154.40.36.86", "us-la"),
                ("fs-jp-2", "45.130.22.11", "jp-tyo"),
                ("fs-sg-3", "103.88.44.22", "sg-sin"),
            ]
            for idx, (pid, ip, region) in enumerate(providers):
                node = NodeORM(
                    node_id=pid,
                    name=pid,
                    ip_address=ip,
                    region=region,
                    status=NodeStatus.ACTIVE,
                    role="provider",
                    roles="provider",
                    free_bandwidth_mbps=500.0,
                    last_heartbeat_at=now,
                )
                _attach_cred(node, cred_mgr)
                session.add(node)
                await session.flush()
                session.add(
                    ResourcePoolMemberORM(
                        pool_id="pool-overseas",
                        node_id=pid,
                        allocation_ratio=1.0,
                        enabled=True,
                    )
                )
                session.add(
                    NodeDataPlaneStatusORM(
                        node_id=pid,
                        sequence=1,
                        release_sha256="c" * 64,
                        process_id=3000 + idx,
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
                session.add(
                    ProviderInventoryORM(
                        inventory_id=f"inv_20mb_{pid}",
                        provider_id=pid,
                        content_hash=content_hash,
                        endpoint_hint=f"https://{ip}:18444/agent/files/{content_hash}",
                        protocols="http_range",
                        status="available",
                        declared_sequence=1,
                        declared_release_sha256="c" * 64,
                        declared_process_id=3000 + idx,
                        declared_process_started_at_unix=now_unix - 10,
                    )
                )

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
            _attach_cred(nas, cred_mgr)
            session.add(nas)
            await session.flush()
            session.add(
                NodeDataPlaneStatusORM(
                    node_id="fs-cn-synology-sa6400",
                    sequence=1,
                    release_sha256="c" * 64,
                    process_id=4001,
                    process_started_at_unix=now_unix - 10,
                    observed_at=now,
                    server_received_at=now,
                    modes_json='["consumer"]',
                    reported_up=True,
                    provider_status="disabled",
                    consumer_status="healthy",
                    promotion_status="disabled",
                    consumer_verified_up=True,
                    consumer_verified_at=now,
                )
            )
            session.add(
                FileManifestORM(
                    content_hash=content_hash,
                    size_bytes=size_20mb,
                    file_name="20mb-video.mp4",
                    chunk_size=4 * 1024 * 1024,
                    allowed_principals_json='["node:fs-cn-synology-sa6400","node:fs-us-1","node:fs-jp-2","node:fs-sg-3"]',
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()

            service = get_transfer_service(session)
            created = await service.create_request(
                TransferRequestCreate(
                    consumer_id="fs-cn-synology-sa6400",
                    content_hash=content_hash,
                    requested_offset=0,
                    requested_length=size_20mb,
                ),
                auto_plan=True,
            )
            plans = await service.list_plans_for_request(created.request_id, limit=1)
            assert len(plans) == 1
            plan = plans[0]
            assert plan.strategy == "multi_provider_range"
            selected_ids = {
                item["provider_id"] if isinstance(item, dict) else str(item)
                for item in json.loads(plan.selected_providers_json)
            }
            assert selected_ids == {"fs-us-1", "fs-jp-2", "fs-sg-3"}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_multi_node_upload_gracefully_falls_back_to_single_relay_when_no_upload_capable_providers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Zero-downtime fallback: before overseas VPSes are upgraded, init falls back cleanly to single_relay."""
    _patch_clean_env(monkeypatch, tmp_path)
    monkeypatch.setattr(settings.transfer, "desktop_upload_min_free_bytes", 1024 * 1024)
    cred_mgr = NodeCredentialManager()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    try:
        async with session_factory() as session:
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
            _attach_cred(nas, cred_mgr)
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
                last_heartbeat_at=now,
            )
            _attach_cred(win, cred_mgr)
            session.add_all([nas, win])
            await session.commit()

            resp = await init_desktop_upload(
                DesktopUploadInitRequest(
                    file_name="fallback-file.bin",
                    size_bytes=2 * 1024 * 1024,
                    content_hash="sha256:" + "a" * 64,
                    supports_multi_node=True,
                ),
                principal=NodePrincipal(node_id="fs-win-fognas-pc"),
                session=session,
            )
            assert resp.mode == "single_relay"
            assert resp.targets == []
    finally:
        await engine.dispose()
