"""Unit tests for v2 Cut-Through Micro-Chunk Relay orchestration & auth parity."""
from __future__ import annotations

import hashlib

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.transfer_auth import issue_upload_token, verify_upload_token
from app.api.routes import desktop as desktop_routes
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.core.principal import NodePrincipal
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import FileManifestORM
from app.models.landing import FileLandingORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.services.relay_v2_service import (
    DEFAULT_RELAY_V2_TTL_SECONDS,
    MAX_RELAY_V2_TTL_SECONDS,
    RelayV2ProviderBinding,
    build_chunk_routes,
    relay_v2_store,
    relay_v2_ttl_seconds,
)
from datetime import datetime


def test_build_chunk_routes_stripes_and_dual_mirrors_last_ten_percent() -> None:
    routes = build_chunk_routes(
        size_bytes=20 * 2 * 1024 * 1024,  # 20 chunks of 2 MiB
        chunk_size=2 * 1024 * 1024,
        provider_ids=["p0", "p1", "p2", "p3"],
        tail_mirror_ratio=0.10,
    )
    assert len(routes) == 20
    # First 18 chunks: single provider stripe
    assert all(not r.tail_mirrored and len(r.provider_ids) == 1 for r in routes[:18])
    # Last 2 chunks (10%): dual-mirrored across 2 distinct providers
    for tail in routes[18:]:
        assert tail.tail_mirrored is True
        assert len(tail.provider_ids) == 2
        assert len(set(tail.provider_ids)) == 2


def test_relay_v2_ttl_scales_with_size_within_bounds() -> None:
    assert relay_v2_ttl_seconds(10 * 1024 * 1024) == DEFAULT_RELAY_V2_TTL_SECONDS + 10
    # 50 GiB at the 1 MiB/s floor needs ~14.6 h, far beyond the old fixed 30 min
    assert relay_v2_ttl_seconds(50 * 1024**3) == DEFAULT_RELAY_V2_TTL_SECONDS + 50 * 1024
    assert relay_v2_ttl_seconds(500 * 1024**3) == MAX_RELAY_V2_TTL_SECONDS
    assert relay_v2_ttl_seconds(0) == DEFAULT_RELAY_V2_TTL_SECONDS


def test_relay_v2_first_terminal_completion_wins() -> None:
    from app.services.relay_v2_service import RelayV2SessionStore

    store = RelayV2SessionStore()
    binding = RelayV2ProviderBinding(
        provider_id="p0",
        base_url="https://p0:18444",
        parallelism_cap=4,
        relay_put_token="put",
        relay_get_token="get",
        relay_ack_token="ack",
        expires_at="2099-01-01T00:00:00Z",
    )
    sess = store.create_session(
        file_name="a.bin",
        size_bytes=4 * 1024 * 1024,
        content_hash="sha256:" + "0" * 64,
        blake3_hash=None,
        requested_chunk_size=None,
        uploader_node_id="desk",
        target_node_id="nas",
        target_folder=None,
        is_micro_bundle=False,
        providers=[binding],
        ttl_seconds=relay_v2_ttl_seconds(4 * 1024 * 1024),
    )
    landed = store.complete_session(sess.transfer_id, success=True, landed_path="/v/a.bin")
    assert landed is not None and landed.status == "landed"
    # A late/duplicate failure report (e.g. retried complete after a timeout) must not flip it
    again = store.complete_session(sess.transfer_id, success=False, error="late")
    assert again is not None
    assert again.status == "landed"
    assert again.landed_path == "/v/a.bin"
    assert again.error is None


def test_relay_v2_fetch_times_out_when_source_never_claims_or_starts() -> None:
    from datetime import timedelta

    from app.services.relay_v2_service import (
        RELAY_V2_FETCH_CLAIM_SECONDS,
        RELAY_V2_FETCH_START_SECONDS,
        RelayV2SessionStore,
    )

    store = RelayV2SessionStore()
    args = dict(
        requester_node_id="desk",
        source_node_id="nas",
        content_hash="sha256:" + "1" * 64,
        size_bytes=10,
        file_name="a.bin",
        source_path="/volume1/a.bin",
    )
    unclaimed = store.create_fetch(**args)
    unstarted = store.create_fetch(**args)
    assert [f.fetch_id for f in store.claim_fetches_for_source("nas", limit=8)] == [
        unclaimed.fetch_id,
        unstarted.fetch_id,
    ]
    unclaimed.status, unclaimed.claimed_at = "queued", None  # as if never claimed
    later = datetime.utcnow() + timedelta(seconds=max(RELAY_V2_FETCH_CLAIM_SECONDS, RELAY_V2_FETCH_START_SECONDS) + 1)
    store._reap_fetches(later)
    assert (unclaimed.status, unclaimed.error) == ("failed", "source_not_responding")
    assert (unstarted.status, unstarted.error) == ("failed", "source_did_not_start")
    # Terminal state is sticky: a late failure report does not rewrite the reason
    store.fail_fetch(unstarted.fetch_id, "late")
    assert unstarted.error == "source_did_not_start"


def test_transfer_auth_supports_relay_v2_ops() -> None:
    for op in ("relay_put", "relay_get", "relay_ack"):
        tok = issue_upload_token(
            "secret-node-token",
            provider_id="fs-jp-1",
            op=op,
            upload_id="r2_0123456789abcdef0123",
            ttl_seconds=300,
            now=1_700_000_000,
        )
        claims = verify_upload_token(
            tok,
            "secret-node-token",
            provider_id="fs-jp-1",
            op=op,
            upload_id="r2_0123456789abcdef0123",
            now=1_700_000_010,
        )
        assert claims["op"] == op


@pytest.mark.asyncio
async def test_relay_v2_routes_init_claim_complete_and_record_landing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    relay_v2_store.clear()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    async with SessionLocal() as db:
        now = datetime.utcnow()
        desktop_node = NodeORM(
            node_id="fs-win-desktop",
            name="Win PC",
            ip_address="100.86.76.44",
            role="consumer",
            roles="consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="desktop",
            last_heartbeat_at=now,
        )
        nas_node = NodeORM(
            node_id="fs-cn-synology-sa6400",
            name="Synology SA6400",
            ip_address="100.120.115.91",
            role="storage",
            roles="storage,consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="nas,storage",
            last_heartbeat_at=now,
        )
        desktop_mat = cred_mgr.derive("fs-win-desktop", 1)
        desktop_node.access_token_hash = desktop_mat.token_hash
        desktop_node.access_token_prefix = desktop_mat.token_prefix
        desktop_node.access_token_version = desktop_mat.version
        desktop_node.access_token_revoked_at = None

        nas_mat = cred_mgr.derive("fs-cn-synology-sa6400", 1)
        nas_node.access_token_hash = nas_mat.token_hash
        nas_node.access_token_prefix = nas_mat.token_prefix
        nas_node.access_token_version = nas_mat.version
        nas_node.access_token_revoked_at = None

        db.add_all([desktop_node, nas_node])
        pool = ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True)
        db.add(pool)
        await db.flush()

        for idx, pid in enumerate(["fs-jp-1", "fs-sg-2"]):
            prov = NodeORM(
                node_id=pid,
                name=pid,
                role="provider",
                roles="provider",
                region="JP" if idx == 0 else "SG",
                ip_address=f"45.33.32.{10 + idx}",
                status=NodeStatus.ACTIVE,
                tags="upload_provider",
                last_heartbeat_at=now,
            )
            mat = cred_mgr.derive(pid, 1)
            prov.access_token_hash = mat.token_hash
            prov.access_token_prefix = mat.token_prefix
            prov.access_token_version = mat.version
            prov.access_token_revoked_at = None
            db.add(prov)
            db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=pid, allocation_ratio=1.0, enabled=True))
            db.add(
                NodeDataPlaneStatusORM(
                    node_id=pid,
                    sequence=1,
                    release_sha256="a" * 64,
                    process_id=100 + idx,
                    process_started_at_unix=1_700_000_000,
                    observed_at=now,
                    modes_json='["provider"]',
                    reported_up=True,
                    provider_status="healthy",
                    provider_verified_up=True,
                    consumer_status="disabled",
                    promotion_status="disabled",
                    server_received_at=now,
                )
            )
        await db.commit()

    # Mock /agent/health returning relay_v2=True
    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: True)

    app = FastAPI()
    app.include_router(desktop_routes.router, prefix="/api")

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db

    content_hash = f"sha256:{hashlib.sha256(b'relay-v2-sample').hexdigest()}"
    init_body = {
        "file_name": "4k-clip.mp4",
        "size_bytes": 10 * 1024 * 1024,
        "content_hash": content_hash,
        "target_node_id": "fs-cn-synology-sa6400",
        "target_folder": "volume3/FogMaly/影视",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 0a. The v1 upload is retired for devices (410), unless the rollback switch is set
        v1_resp = await client.post(
            "/api/desktop/uploads/init",
            headers={"X-Node-Token": desktop_mat.token},
            json={"file_name": "4k-clip.mp4", "size_bytes": 10 * 1024 * 1024, "content_hash": content_hash},
        )
        assert v1_resp.status_code == 410, v1_resp.text
        assert v1_resp.json()["detail"].startswith("desktop_v1_disabled")

        # 0b. Nothing polls for the NAS yet: refuse instead of streaming into the void
        offline_resp = await client.post(
            "/api/desktop/relay-v2/init",
            headers={"X-Node-Token": desktop_mat.token},
            json=init_body,
        )
        assert offline_resp.status_code == 409
        assert offline_resp.json()["detail"] == "target_relay_v2_offline"

        # 0c. A busy consumer heartbeats with limit=0: marks it online, claims nothing
        beat_resp = await client.get(
            "/api/desktop/relay-v2/pending",
            headers={"X-Node-Token": nas_mat.token},
            params={"consumer_id": "fs-cn-synology-sa6400", "worker_id": "nas-rs:1", "limit": 0},
        )
        assert beat_resp.status_code == 200
        assert beat_resp.json() == []

        # 1. Desktop initializes v2 cut-through session with real X-Node-Token
        init_resp = await client.post(
            "/api/desktop/relay-v2/init",
            headers={"X-Node-Token": desktop_mat.token},
            json=init_body,
        )
        assert init_resp.status_code == 201, init_resp.text
        init_data = init_resp.json()
        tid = init_data["transfer_id"]
        assert init_data["mode"] == "relay_v2"
        assert len(init_data["providers"]) == 2
        assert init_data["tail_mirrored_chunks"] >= 1
        assert init_data["relay_chunk_ttl_seconds"] == 3600
        assert init_data["expires_at"].endswith("Z")
        # Uploader must only see relay_put_token, never relay_get_token
        assert "relay_put_token" in init_data["providers"][0]
        assert "relay_get_token" not in init_data["providers"][0]

        # 2. Synology NAS immediately claims pending session while upload is in progress!
        pending_resp = await client.get(
            "/api/desktop/relay-v2/pending",
            headers={"X-Node-Token": nas_mat.token},
            params={"consumer_id": "fs-cn-synology-sa6400", "worker_id": "nas-rs:1"},
        )
        assert pending_resp.status_code == 200
        pending = pending_resp.json()
        assert len(pending) == 1
        assert pending[0]["transfer_id"] == tid
        assert "relay_get_token" in pending[0]["providers"][0]
        assert "relay_ack_token" in pending[0]["providers"][0]
        assert "relay_put_token" not in pending[0]["providers"][0]

        # 3. Synology NAS reports completion -> records FileManifest + FileLanding in DB
        comp_resp = await client.post(
            f"/api/desktop/relay-v2/{tid}/complete",
            headers={"X-Node-Token": nas_mat.token},
            json={
                "success": True,
                "landed_path": "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4",
                "bytes_transferred": 10 * 1024 * 1024,
                "duration_ms": 1200,
                "avg_mbps": 69.9,
            },
        )
        assert comp_resp.status_code == 200
        assert comp_resp.json()["status"] == "landed"

        # 3b. A retried completion report is idempotent: no second landing row, still landed
        retry_resp = await client.post(
            f"/api/desktop/relay-v2/{tid}/complete",
            headers={"X-Node-Token": nas_mat.token},
            json={"success": False, "error": "late duplicate"},
        )
        assert retry_resp.status_code == 200
        assert retry_resp.json()["status"] == "landed"

        # 4. Desktop polls status and sees landed_path
        stat_resp = await client.get(
            f"/api/desktop/relay-v2/{tid}",
            headers={"X-Node-Token": desktop_mat.token},
        )
        assert stat_resp.status_code == 200
        assert stat_resp.json()["landed_path"] == "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4"

        # 5. Same content again: already landed on the target, nothing to stream (instant)
        monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: False)
        dup_resp = await client.post(
            "/api/desktop/relay-v2/init",
            headers={"X-Node-Token": desktop_mat.token},
            json=init_body,
        )
        assert dup_resp.status_code == 200, dup_resp.text
        dup = dup_resp.json()
        assert dup["already_landed"] is True
        assert dup["status"] == "landed"
        assert dup["landed_path"] == "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4"
        assert "transfer_id" not in dup

        # 6. New content while no provider advertises relay_v2: explicit 409, no fallback
        fresh_hash = f"sha256:{hashlib.sha256(b'relay-v2-other').hexdigest()}"
        none_resp = await client.post(
            "/api/desktop/relay-v2/init",
            headers={"X-Node-Token": desktop_mat.token},
            json={**init_body, "content_hash": fresh_hash},
        )
        assert none_resp.status_code == 409
        assert none_resp.json()["detail"] == "no_relay_v2_providers"

        # 7. Fetch (NAS -> desktop): the desktop must be polling to receive, else 409
        monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
        desk = {"X-Node-Token": desktop_mat.token}
        nas = {"X-Node-Token": nas_mat.token}
        early = await client.post("/api/desktop/relay-v2/fetch", headers=desk, json={"content_hash": content_hash})
        assert early.status_code == 409
        assert early.json()["detail"] == "requester_relay_v2_offline"
        missing = await client.post(
            "/api/desktop/relay-v2/fetch", headers=desk, json={"content_hash": fresh_hash}
        )
        assert missing.status_code == 404

        # 8. Desktop heartbeats, then asks; the storage path never reaches the desktop
        await client.get(
            "/api/desktop/relay-v2/pending",
            headers=desk,
            params={"consumer_id": "fs-win-desktop", "worker_id": "desk:1", "limit": 0},
        )
        fetch_resp = await client.post("/api/desktop/relay-v2/fetch", headers=desk, json={"content_hash": content_hash})
        assert fetch_resp.status_code == 201, fetch_resp.text
        fetch = fetch_resp.json()
        fid = fetch["fetch_id"]
        assert fetch["status"] == "queued"
        assert fetch["source_node_id"] == "fs-cn-synology-sa6400"
        assert "source_path" not in fetch

        # 9. Only the source claims it, and gets the landed path
        stolen = await client.get(
            "/api/desktop/relay-v2/fetch-pending", headers=desk, params={"consumer_id": "fs-cn-synology-sa6400"}
        )
        assert stolen.status_code == 403
        jobs = (
            await client.get(
                "/api/desktop/relay-v2/fetch-pending", headers=nas, params={"consumer_id": "fs-cn-synology-sa6400"}
            )
        ).json()
        assert [j["fetch_id"] for j in jobs] == [fid]
        assert jobs[0]["source_path"] == "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4"
        assert jobs[0]["requester_node_id"] == "fs-win-desktop"

        # 10. Only the source starts it; it gets push routes toward the desktop
        assert (await client.post(f"/api/desktop/relay-v2/fetch/{fid}/start", headers=desk, json={})).status_code == 403
        start_resp = await client.post(f"/api/desktop/relay-v2/fetch/{fid}/start", headers=nas, json={})
        assert start_resp.status_code == 201, start_resp.text
        push = start_resp.json()
        assert push["target_node_id"] == "fs-win-desktop"
        assert "relay_put_token" in push["providers"][0]
        again = await client.post(f"/api/desktop/relay-v2/fetch/{fid}/start", headers=nas, json={})
        assert again.status_code == 409

        # 11. The desktop claims the session (tagged with the fetch), lands it, fetch reads landed
        recv = (
            await client.get(
                "/api/desktop/relay-v2/pending",
                headers=desk,
                params={"consumer_id": "fs-win-desktop", "worker_id": "desk:1"},
            )
        ).json()
        assert [(s["transfer_id"], s["fetch_id"]) for s in recv] == [(push["transfer_id"], fid)]
        assert (await client.get(f"/api/desktop/relay-v2/fetch/{fid}", headers=desk)).json()["status"] == "sending"
        done = await client.post(
            f"/api/desktop/relay-v2/{push['transfer_id']}/complete",
            headers=desk,
            json={"success": True, "landed_path": "C:/Users/u/Downloads/4k-clip.mp4", "bytes_transferred": 10 * 1024 * 1024},
        )
        assert done.status_code == 200 and done.json()["status"] == "landed"
        final = (await client.get(f"/api/desktop/relay-v2/fetch/{fid}", headers=desk)).json()
        assert final["status"] == "landed"
        assert final["bytes_transferred"] == 10 * 1024 * 1024

        # 12. The source can refuse (file gone); the desktop sees why
        fid2 = (
            await client.post("/api/desktop/relay-v2/fetch", headers=desk, json={"content_hash": content_hash})
        ).json()["fetch_id"]
        await client.get("/api/desktop/relay-v2/fetch-pending", headers=nas, params={"consumer_id": "fs-cn-synology-sa6400"})
        fail = await client.post(
            f"/api/desktop/relay-v2/fetch/{fid2}/fail", headers=nas, json={"error": "source_file_missing"}
        )
        assert fail.status_code == 200
        failed = (await client.get(f"/api/desktop/relay-v2/fetch/{fid2}", headers=desk)).json()
        assert (failed["status"], failed["error"]) == ("failed", "source_file_missing")

    async with SessionLocal() as db:
        from sqlalchemy import select

        all_landings = (await db.execute(select(FileLandingORM))).scalars().all()
        landings = [row for row in all_landings if row.storage_node]
        assert len(landings) == 1
        assert landings[0].storage_node is True
        assert landings[0].library_path == "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4"
        # The fetched copy is recorded on the desktop, not as a storage copy
        assert [(r.node_id, r.storage_node) for r in all_landings if not r.storage_node] == [("fs-win-desktop", False)]
        manifests = (await db.execute(select(FileManifestORM))).scalars().all()
        assert len(manifests) == 1
        assert manifests[0].content_hash == content_hash

    await engine.dispose()


@pytest.mark.asyncio
async def test_relay_v2_selection_probes_beyond_top_bandwidth_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed fleet: the only relay_v2-capable provider ranks last by bandwidth and must still be found."""
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    now = datetime.utcnow()
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        for idx in range(10):
            pid = f"fs-p{idx:02d}"
            prov = NodeORM(
                node_id=pid,
                name=pid,
                role="provider",
                roles="provider",
                region="JP",
                ip_address=f"45.33.32.{10 + idx}",
                status=NodeStatus.ACTIVE,
                tags="upload_provider",
                free_bandwidth_mbps=1000.0 - 50 * idx,
                last_heartbeat_at=now,
            )
            mat = cred_mgr.derive(pid, 1)
            prov.access_token_hash = mat.token_hash
            prov.access_token_prefix = mat.token_prefix
            prov.access_token_version = mat.version
            prov.access_token_revoked_at = None
            db.add(prov)
            db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=pid, allocation_ratio=1.0, enabled=True))
            db.add(
                NodeDataPlaneStatusORM(
                    node_id=pid,
                    sequence=1,
                    release_sha256="a" * 64,
                    process_id=100 + idx,
                    process_started_at_unix=1_700_000_000,
                    observed_at=now,
                    modes_json='["provider"]',
                    reported_up=True,
                    provider_status="healthy",
                    provider_verified_up=True,
                    consumer_status="disabled",
                    promotion_status="disabled",
                    server_received_at=now,
                )
            )
        await db.commit()

    probed: list[str] = []

    def probe(url: str) -> bool:
        probed.append(url)
        return "45.33.32.19" in url  # fs-p09, lowest bandwidth

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", probe)
    async with SessionLocal() as db:
        selected = await desktop_routes._select_relay_v2_providers(db, desired_count=4, size_bytes=1 << 20)

    assert len(probed) == 10
    assert [p["node_id"] for p in selected] == ["fs-p09"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase3_desktop_v1_routes_return_410_and_rollback_reopens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 3: all legacy desktop v1 routes return 410 Gone unless CP_DESKTOP_UPLOAD_V1_ENABLED=1."""
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.delenv("CP_DESKTOP_UPLOAD_V1_ENABLED", raising=False)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    async with SessionLocal() as db:
        now = datetime.utcnow()
        desk = NodeORM(
            node_id="fs-win-v1-check",
            name="Win Check",
            ip_address="100.86.76.45",
            role="consumer",
            roles="consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="desktop",
            last_heartbeat_at=now,
        )
        mat = cred_mgr.derive("fs-win-v1-check", 1)
        desk.access_token_hash = mat.token_hash
        desk.access_token_prefix = mat.token_prefix
        desk.access_token_version = mat.version
        desk.access_token_revoked_at = None
        db.add(desk)
        await db.commit()

    app = FastAPI()
    app.include_router(desktop_routes.router, prefix="/api")

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    headers = {"X-Node-Token": mat.token}
    sample_hash = f"sha256:{'a' * 64}"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        checks = [
            await client.post("/api/desktop/dispatch", headers=headers, json={"content_hash": sample_hash}),
            await client.post(
                "/api/desktop/uploads/init",
                headers=headers,
                json={"file_name": "x.bin", "size_bytes": 1024, "content_hash": sample_hash},
            ),
            await client.put("/api/desktop/uploads/u_test/chunks/0", headers=headers, content=b"abc"),
            await client.post("/api/desktop/uploads/u_test/complete", headers=headers, json={}),
            await client.delete("/api/desktop/uploads/u_test", headers=headers),
            await client.post("/api/desktop/uploads/cleanup", headers=headers, json={}),
            await client.get(f"/api/desktop/blob/{sample_hash}", headers=headers),
        ]
        for r in checks:
            assert r.status_code == 410, (r.request.method, r.request.url.path, r.status_code, r.text)
            assert "desktop_v1_disabled" in r.json()["detail"]

        # Rollback switch re-opens v1 routes (returns non-410, e.g. 404 for unknown content/upload)
        monkeypatch.setenv("CP_DESKTOP_UPLOAD_V1_ENABLED", "1")
        r_disp = await client.post("/api/desktop/dispatch", headers=headers, json={"content_hash": sample_hash})
        assert r_disp.status_code != 410
        r_del = await client.delete("/api/desktop/uploads/u_missing", headers=headers)
        assert r_del.status_code != 410

    await engine.dispose()


@pytest.mark.asyncio
async def test_relay_v2_selection_prefers_east_asia_allows_v1_disabled_and_honors_excludes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 3 routing: East Asia ranks ahead of EU/US, pure relay-v2 (--disable-v1) works, excludes honored."""
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    monkeypatch.setenv("CP_RELAY_V2_EXCLUDE_NODES", "fs-jp-aki-1g")

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    now = datetime.utcnow()
    specs = [
        ("fs-uk-velox-unlim", "GB", 990.0, True),
        ("fs-jp-aki-1g", "JP", 832.0, True),
        ("fs-us-sad-86", "US", 800.0, False),
        ("fs-jp-rfc-20", "JP", 760.0, False),
        ("fs-hk-lite-lv4", "HK", None, False),
    ]
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        for idx, (pid, region, bw, v1_verified) in enumerate(specs):
            prov = NodeORM(
                node_id=pid,
                name=pid,
                role="provider",
                roles="provider",
                region=region,
                ip_address=f"45.33.40.{10 + idx}",
                status=NodeStatus.ACTIVE,
                tags="upload_provider",
                free_bandwidth_mbps=bw,
                last_heartbeat_at=now,
            )
            mat = cred_mgr.derive(pid, 1)
            prov.access_token_hash = mat.token_hash
            prov.access_token_prefix = mat.token_prefix
            prov.access_token_version = mat.version
            prov.access_token_revoked_at = None
            db.add(prov)
            db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=pid, allocation_ratio=1.0, enabled=True))
            db.add(
                NodeDataPlaneStatusORM(
                    node_id=pid,
                    sequence=1,
                    release_sha256="b" * 64,
                    process_id=200 + idx,
                    process_started_at_unix=1_700_000_000,
                    observed_at=now,
                    modes_json='["provider"]',
                    reported_up=True,
                    provider_status="healthy",
                    provider_verified_up=v1_verified,
                    consumer_status="disabled",
                    promotion_status="disabled",
                    server_received_at=now,
                )
            )
        await db.commit()

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    async with SessionLocal() as db:
        selected = await desktop_routes._select_relay_v2_providers(db, desired_count=4, size_bytes=1 << 20)

    ids = [p["node_id"] for p in selected]
    assert "fs-jp-aki-1g" not in ids
    # East Asia (JP 760 > HK 500 default) ahead of US (800) ahead of GB (990)!
    assert ids == ["fs-jp-rfc-20", "fs-hk-lite-lv4", "fs-us-sad-86", "fs-uk-velox-unlim"]
    await engine.dispose()


def test_provider_install_script_supports_v1_disabled_relay_v2_nodes() -> None:
    """Phase 3: install-provider.sh must succeed on --disable-v1 nodes (relay_v2=True, v1=410, relay-v2=401)."""
    from app.api.routes.install import PROVIDER_INSTALL_SCRIPT

    assert 'd.get("upload_capable") is True or d.get("relay_v2") is True' in PROVIDER_INSTALL_SCRIPT
    assert 'if [[ "$V1_ENABLED" == "false" ]]; then' in PROVIDER_INSTALL_SCRIPT
    assert 'if [[ "$PROBE_CODE" != "410" ]]; then' in PROVIDER_INSTALL_SCRIPT
    assert '/agent/v2/relay/probe/chunks/0' in PROVIDER_INSTALL_SCRIPT
    assert 'if [[ "$R2_PROBE_CODE" != "401" ]]; then' in PROVIDER_INSTALL_SCRIPT


def test_dynamic_ewma_ranking_decay_and_weighted_swrr_chunk_routes() -> None:
    """Phase A: EWMA provider stats steer provider_score + weighted SWRR routes and decay after 30 min."""
    from datetime import timedelta

    from app.services.relay_v2_service import (
        PROVIDER_PERF_DECAY_SECONDS,
        RelayV2SessionStore,
    )

    store = RelayV2SessionStore()
    t0 = datetime(2026, 12, 4, 2, 0, 0)
    store.record_provider_stats(
        {
            "p_fast": {"mbps": 40.0, "chunks_ok": 20, "chunks_failed": 0},
            "p_slow": {"mbps": 6.0, "chunks_ok": 10, "chunks_failed": 0},
            "p_flaky": {"mbps": 40.0, "chunks_ok": 5, "chunks_failed": 5},
        },
        now=t0,
    )
    fast_score = store.provider_score("p_fast", 500.0, now=t0)
    unmeasured_score = store.provider_score("p_new", 500.0, now=t0)
    flaky_score = store.provider_score("p_flaky", 500.0, now=t0)
    slow_score = store.provider_score("p_slow", 500.0, now=t0)

    assert fast_score > unmeasured_score > flaky_score > slow_score

    # Weighted SWRR assigns chunks proportionally (~40:6 => ~85%+ to p_fast)
    routes = build_chunk_routes(
        size_bytes=40 * 2 * 1024 * 1024,
        chunk_size=2 * 1024 * 1024,
        provider_ids=["p_fast", "p_slow"],
        tail_mirror_ratio=0.0,
        provider_weights={"p_fast": 40.0, "p_slow": 6.0},
    )
    fast_chunks = sum(1 for r in routes if r.provider_ids[0] == "p_fast")
    slow_chunks = sum(1 for r in routes if r.provider_ids[0] == "p_slow")
    assert fast_chunks >= 32 and slow_chunks >= 4 and fast_chunks + slow_chunks == 40

    # After 30 min decay, scores return cleanly to baseline static_bw
    t_expired = t0 + timedelta(seconds=PROVIDER_PERF_DECAY_SECONDS + 1)
    assert store.provider_score("p_slow", 500.0, now=t_expired) == 500.0
    assert store.provider_weight("p_slow", now=t_expired) is None


@pytest.mark.asyncio
async def test_relay_v2_dynamic_chunks_ready_routes_auth_dedup_and_reranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase A: dynamic_routing session coordinates /chunks-ready and feeds provider_stats back into selection."""
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    relay_v2_store.clear()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    now = datetime.utcnow()
    async with SessionLocal() as db:
        desk = NodeORM(
            node_id="fs-win-dyn",
            name="Win Dyn",
            ip_address="100.86.76.50",
            role="consumer",
            roles="consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="desktop",
            last_heartbeat_at=now,
        )
        nas = NodeORM(
            node_id="fs-cn-nas-dyn",
            name="NAS Dyn",
            ip_address="100.120.115.92",
            role="storage",
            roles="storage,consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="nas,storage",
            last_heartbeat_at=now,
        )
        desk_mat = cred_mgr.derive("fs-win-dyn", 1)
        desk.access_token_hash = desk_mat.token_hash
        desk.access_token_prefix = desk_mat.token_prefix
        desk.access_token_version = desk_mat.version
        nas_mat = cred_mgr.derive("fs-cn-nas-dyn", 1)
        nas.access_token_hash = nas_mat.token_hash
        nas.access_token_prefix = nas_mat.token_prefix
        nas.access_token_version = nas_mat.version
        db.add_all([desk, nas])

        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        for idx, (pid, bw) in enumerate([("fs-kr-slow", 900.0), ("fs-jp-fast", 500.0)]):
            prov = NodeORM(
                node_id=pid,
                name=pid,
                role="provider",
                roles="provider",
                region="KR" if "kr" in pid else "JP",
                ip_address=f"45.33.50.{10 + idx}",
                status=NodeStatus.ACTIVE,
                tags="upload_provider",
                free_bandwidth_mbps=bw,
                last_heartbeat_at=now,
            )
            mat = cred_mgr.derive(pid, 1)
            prov.access_token_hash = mat.token_hash
            prov.access_token_prefix = mat.token_prefix
            prov.access_token_version = mat.version
            db.add(prov)
            db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=pid, allocation_ratio=1.0, enabled=True))
            db.add(
                NodeDataPlaneStatusORM(
                    node_id=pid,
                    sequence=1,
                    release_sha256="c" * 64,
                    process_id=300 + idx,
                    process_started_at_unix=1_700_000_000,
                    observed_at=now,
                    modes_json='["provider"]',
                    reported_up=True,
                    provider_status="healthy",
                    provider_verified_up=False,
                    consumer_status="disabled",
                    promotion_status="disabled",
                    server_received_at=now,
                )
            )
        await db.commit()

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    app = FastAPI()
    app.include_router(desktop_routes.router, prefix="/api")

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db

    desk_h = {"X-Node-Token": desk_mat.token}
    nas_h = {"X-Node-Token": nas_mat.token}
    content_hash = f"sha256:{hashlib.sha256(b'dynamic-relay-v2-test').hexdigest()}"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get(
            "/api/desktop/relay-v2/pending",
            headers=nas_h,
            params={"consumer_id": "fs-cn-nas-dyn", "worker_id": "nas:1", "limit": 0},
        )
        init_resp = await client.post(
            "/api/desktop/relay-v2/init",
            headers=desk_h,
            json={
                "file_name": "dyn.bin",
                "size_bytes": 6 * 1024 * 1024,
                "content_hash": content_hash,
                "target_node_id": "fs-cn-nas-dyn",
                "dynamic_routing": True,
                "max_providers": 6,
            },
        )
        assert init_resp.status_code == 201, init_resp.text
        init_data = init_resp.json()
        tid = init_data["transfer_id"]
        assert init_data["dynamic_routing"] is True
        assert init_data["providers"][0]["parallelism_cap"] == 4
        # Initially fs-kr-slow ranks first because static bw 900 > 500
        assert [p["provider_id"] for p in init_data["providers"]] == ["fs-kr-slow", "fs-jp-fast"]

        # Consumer claims session and sees dynamic_routing=True
        pending = (
            await client.get(
                "/api/desktop/relay-v2/pending",
                headers=nas_h,
                params={"consumer_id": "fs-cn-nas-dyn", "worker_id": "nas:1"},
            )
        ).json()
        assert len(pending) == 1 and pending[0]["dynamic_routing"] is True

        # NAS cannot spoof uploader POST /chunks-ready
        spoof = await client.post(
            f"/api/desktop/relay-v2/{tid}/chunks-ready",
            headers=nas_h,
            json={"chunks": [{"chunk_index": 0, "provider_id": "fs-jp-fast"}]},
        )
        assert spoof.status_code == 403

        # Uploader posts ready chunks (including duplicate & out-of-range ignored)
        r1 = await client.post(
            f"/api/desktop/relay-v2/{tid}/chunks-ready",
            headers=desk_h,
            json={
                "chunks": [
                    {"chunk_index": 0, "provider_id": "fs-jp-fast"},
                    {"chunk_index": 0, "provider_id": "fs-jp-fast"},
                    {"chunk_index": 1, "provider_id": "fs-jp-fast"},
                    {"chunk_index": 999, "provider_id": "fs-jp-fast"},
                ],
                "uploader_done": False,
            },
        )
        assert r1.status_code == 200
        assert r1.json()["ready_count"] == 2

        # Consumer reads incremental ready chunks using cursor
        g1 = (
            await client.get(
                f"/api/desktop/relay-v2/{tid}/chunks-ready",
                headers=nas_h,
                params={"after": 0},
            )
        ).json()
        assert g1["cursor"] == 2 and g1["uploader_done"] is False
        assert [(c["chunk_index"], c["provider_id"]) for c in g1["chunks"]] == [
            (0, "fs-jp-fast"),
            (1, "fs-jp-fast"),
        ]

        # Uploader posts final chunk + uploader_done + real measured provider_stats
        r2 = await client.post(
            f"/api/desktop/relay-v2/{tid}/chunks-ready",
            headers=desk_h,
            json={
                "chunks": [{"chunk_index": 2, "provider_id": "fs-jp-fast"}],
                "uploader_done": True,
                "provider_stats": {
                    "fs-jp-fast": {"mbps": 45.0, "chunks_ok": 3, "chunks_failed": 0},
                    "fs-kr-slow": {"mbps": 5.0, "chunks_ok": 1, "chunks_failed": 2},
                },
            },
        )
        assert r2.status_code == 200 and r2.json()["uploader_done"] is True

        g2 = (
            await client.get(
                f"/api/desktop/relay-v2/{tid}/chunks-ready",
                headers=nas_h,
                params={"after": g1["cursor"]},
            )
        ).json()
        assert g2["cursor"] == 3 and g2["uploader_done"] is True
        assert [(c["chunk_index"], c["provider_id"]) for c in g2["chunks"]] == [(2, "fs-jp-fast")]

        # Next session automatically ranks fs-jp-fast ahead of fs-kr-slow based on real EWMA stats!
        next_hash = f"sha256:{hashlib.sha256(b'dynamic-relay-v2-next').hexdigest()}"
        init2 = (
            await client.post(
                "/api/desktop/relay-v2/init",
                headers=desk_h,
                json={
                    "file_name": "dyn2.bin",
                    "size_bytes": 6 * 1024 * 1024,
                    "content_hash": next_hash,
                    "target_node_id": "fs-cn-nas-dyn",
                    "dynamic_routing": True,
                },
            )
        ).json()
        assert [p["provider_id"] for p in init2["providers"]] == ["fs-jp-fast", "fs-kr-slow"]

    relay_v2_store.clear()
    await engine.dispose()


def test_unlimited_nas_claim_batches_above_legacy_caps() -> None:
    """NAS receiver can claim >16 sessions and >8 fetches in a single poll without legacy caps."""
    from app.services.relay_v2_service import RelayV2SessionStore

    store = RelayV2SessionStore()
    prov = RelayV2ProviderBinding(
        provider_id="p1",
        base_url="https://198.51.100.1:18444",
        parallelism_cap=32,
        relay_put_token="pt",
        relay_get_token="gt",
        relay_ack_token="at",
        expires_at="2099-01-01T00:00:00Z",
    )
    for i in range(40):
        store.create_session(
            file_name=f"file-{i}.bin",
            size_bytes=1024 * (i + 1),
            content_hash=f"sha256:{hashlib.sha256(f'unlim-{i}'.encode()).hexdigest()}",
            blake3_hash=None,
            requested_chunk_size=None,
            uploader_node_id="desk-1",
            target_node_id="nas-1",
            target_folder=None,
            is_micro_bundle=False,
            providers=[prov],
            dynamic_routing=True,
        )
    claimed = store.claim_pending_for_consumer("nas-1", "nas-worker", limit=1000)
    assert len(claimed) == 40

    for i in range(25):
        store.create_fetch(
            requester_node_id="desk-1",
            source_node_id="nas-1",
            content_hash=f"sha256:{hashlib.sha256(f'fetch-{i}'.encode()).hexdigest()}",
            size_bytes=2048,
            file_name=f"out-{i}.bin",
            source_path=f"/volume3/FogNAS/FogMaly/out-{i}.bin",
        )
    claimed_fetches = store.claim_fetches_for_source("nas-1", limit=1000)
    assert len(claimed_fetches) == 25


@pytest.mark.asyncio
async def test_relay_v2_strictly_excludes_premium_priority_and_higher_tier_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal relay-v2 provider selection must never pick 高级节点 (priority > 0 or tier > 1)."""
    from pydantic import SecretStr
    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    relay_v2_store.clear()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    now = datetime.utcnow()
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        specs = [
            # Premium nodes that previously leaked into relay-v2 because priority > 0 was ignored
            ("fs-hk-rfc-huajuan", "HK", 100, '{"source": "finalshell", "tier": 1}', 1000.0),
            ("fs-jp-rfc-20", "JP", 100, None, 1000.0),
            ("fs-kr-seoul-bgp", "KR", 20, None, 1000.0),
            ("fs-hk-explicit-l2", "HK", 0, '{"tier": 2}', 1000.0),
            # Ordinary nodes that SHOULD be selected
            ("fs-hk-normal", "HK", 0, '{"tier": 1}', 500.0),
            ("fs-us-normal", "US", 0, None, 500.0),
        ]
        for idx, (pid, region, prio, tags, bw) in enumerate(specs):
            prov = NodeORM(
                node_id=pid,
                name=pid,
                role="provider",
                roles="provider",
                region=region,
                ip_address=f"45.33.60.{10 + idx}",
                status=NodeStatus.ACTIVE,
                priority=prio,
                tags=tags,
                free_bandwidth_mbps=bw,
                last_heartbeat_at=now,
            )
            mat = cred_mgr.derive(pid, 1)
            prov.access_token_hash = mat.token_hash
            prov.access_token_prefix = mat.token_prefix
            prov.access_token_version = mat.version
            db.add(prov)
            db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=pid, allocation_ratio=1.0, enabled=True))
            db.add(
                NodeDataPlaneStatusORM(
                    node_id=pid,
                    sequence=1,
                    release_sha256="d" * 64,
                    process_id=400 + idx,
                    process_started_at_unix=1_700_000_000,
                    observed_at=now,
                    modes_json='["provider"]',
                    reported_up=True,
                    provider_status="healthy",
                    provider_verified_up=True,
                    consumer_status="disabled",
                    promotion_status="disabled",
                    server_received_at=now,
                )
            )
        await db.commit()

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    async with SessionLocal() as db:
        selected = await desktop_routes._select_relay_v2_providers(db, desired_count=6)
        assert [item["node_id"] for item in selected] == ["fs-hk-normal", "fs-us-normal"]

    relay_v2_store.clear()
    await engine.dispose()
