"""Unit tests for v2 Cut-Through Micro-Chunk Relay orchestration (D5, D6, D7, D8, D13)."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.transfer_auth import issue_upload_token, verify_upload_token
from app.api.routes import relay_v2 as relay_v2_routes
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.services.relay_v2_service import (
    DEFAULT_RELAY_V2_TTL_SECONDS,
    MAX_RELAY_V2_TTL_SECONDS,
    PROVIDER_PERF_DECAY_SECONDS,
    RELAY_V2_FETCH_CLAIM_SECONDS,
    RELAY_V2_FETCH_START_SECONDS,
    RelayV2ProviderBinding,
    RelayV2SessionStore,
    build_chunk_routes,
    relay_v2_probe_cache,
    relay_v2_store,
    relay_v2_ttl_seconds,
)


def test_build_chunk_routes_stripes_and_dual_mirrors_last_ten_percent() -> None:
    routes = build_chunk_routes(
        size_bytes=20 * 2 * 1024 * 1024,
        chunk_size=2 * 1024 * 1024,
        provider_ids=["p0", "p1", "p2", "p3"],
        tail_mirror_ratio=0.10,
    )
    assert len(routes) == 20
    assert all(not r.tail_mirrored and len(r.provider_ids) == 1 for r in routes[:18])
    for tail in routes[18:]:
        assert tail.tail_mirrored is True
        assert len(tail.provider_ids) == 2
        assert len(set(tail.provider_ids)) == 2


def test_relay_v2_ttl_scales_with_size_within_bounds() -> None:
    assert relay_v2_ttl_seconds(10 * 1024 * 1024) == DEFAULT_RELAY_V2_TTL_SECONDS + 10
    assert relay_v2_ttl_seconds(50 * 1024**3) == DEFAULT_RELAY_V2_TTL_SECONDS + 50 * 1024
    assert relay_v2_ttl_seconds(500 * 1024**3) == MAX_RELAY_V2_TTL_SECONDS
    assert relay_v2_ttl_seconds(0) == DEFAULT_RELAY_V2_TTL_SECONDS


def test_relay_v2_first_terminal_completion_wins() -> None:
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
        uploader_node_id="client-a",
        target_node_id="nas",
        target_folder=None,
        is_micro_bundle=False,
        providers=[binding],
        ttl_seconds=relay_v2_ttl_seconds(4 * 1024 * 1024),
    )
    landed = store.complete_session(sess.transfer_id, success=True, landed_path="/v/a.bin")
    assert landed is not None and landed.status == "landed"
    again = store.complete_session(sess.transfer_id, success=False, error="late")
    assert again is not None
    assert again.status == "landed"
    assert again.landed_path == "/v/a.bin"
    assert again.error is None


def test_relay_v2_fetch_times_out_when_source_never_claims_or_starts() -> None:
    store = RelayV2SessionStore()
    args = dict(
        requester_node_id="client-b",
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
    unclaimed.status, unclaimed.claimed_at = "queued", None
    later = datetime.utcnow() + timedelta(
        seconds=max(RELAY_V2_FETCH_CLAIM_SECONDS, RELAY_V2_FETCH_START_SECONDS) + 1
    )
    store._reap_fetches(later)
    assert (unclaimed.status, unclaimed.error) == ("failed", "source_not_responding")
    assert (unstarted.status, unstarted.error) == ("failed", "source_did_not_start")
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
@pytest.mark.parametrize("prefix", ["/api/relay-v2", "/api/desktop/relay-v2"])
async def test_relay_v2_init_claim_complete_and_client_transfers_on_canonical_and_legacy_alias(
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
) -> None:
    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    relay_v2_store.clear()
    relay_v2_probe_cache.clear()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred_mgr = NodeCredentialManager()
    async with SessionLocal() as db:
        now = datetime.utcnow()
        client_a = NodeORM(
            node_id="fs-client-a",
            name="Client A",
            ip_address="100.86.76.44",
            role="client",
            roles="client,consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="client",
            last_heartbeat_at=now,
        )
        nas_node = NodeORM(
            node_id="fs-cn-synology-sa6400",
            name="Synology SA6400",
            ip_address="100.120.115.91",
            role="storage",
            roles="storage,consumer,client",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="nas,storage,allowed_pull_prefixes=/volume3/FogNAS/FogMaly",
            last_heartbeat_at=now,
        )
        a_mat = cred_mgr.derive("fs-client-a", 1)
        client_a.access_token_hash = a_mat.token_hash
        client_a.access_token_prefix = a_mat.token_prefix
        client_a.access_token_version = a_mat.version
        nas_mat = cred_mgr.derive("fs-cn-synology-sa6400", 1)
        nas_node.access_token_hash = nas_mat.token_hash
        nas_node.access_token_prefix = nas_mat.token_prefix
        nas_node.access_token_version = nas_mat.version

        db.add_all([client_a, nas_node])
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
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

    monkeypatch.setattr(relay_v2_routes, "_probe_provider_relay_v2_capable", lambda _url: True)

    app = FastAPI()
    app.include_router(relay_v2_routes.router, prefix="/api")
    app.include_router(relay_v2_routes.legacy_router, prefix="/api")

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
    a_h = {"X-Node-Token": a_mat.token}
    nas_h = {"X-Node-Token": nas_mat.token}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Target offline -> 409
        offline_resp = await client.post(f"{prefix}/init", headers=a_h, json=init_body)
        assert offline_resp.status_code == 409
        assert offline_resp.json()["detail"] == "target_relay_v2_offline"

        # NAS heartbeats with limit=0
        beat = await client.get(
            f"{prefix}/pending",
            headers=nas_h,
            params={"consumer_id": "fs-cn-synology-sa6400", "worker_id": "nas-rs:1", "limit": 0},
        )
        assert beat.status_code == 200 and beat.json() == []

        # 1. Init session
        init_resp = await client.post(f"{prefix}/init", headers=a_h, json=init_body)
        assert init_resp.status_code == 201, init_resp.text
        init_data = init_resp.json()
        tid = init_data["transfer_id"]
        assert init_data["mode"] == "relay_v2"
        assert len(init_data["providers"]) == 2
        assert "relay_put_token" in init_data["providers"][0]
        assert "relay_get_token" not in init_data["providers"][0]

        # 2. NAS claims pending session
        pending = (
            await client.get(
                f"{prefix}/pending",
                headers=nas_h,
                params={"consumer_id": "fs-cn-synology-sa6400", "worker_id": "nas-rs:1"},
            )
        ).json()
        assert len(pending) == 1 and pending[0]["transfer_id"] == tid
        assert "relay_get_token" in pending[0]["providers"][0]
        assert "relay_ack_token" in pending[0]["providers"][0]
        assert "relay_put_token" not in pending[0]["providers"][0]

        # 3. Complete session (D6: no file_landings DB write; idempotent first-terminal-wins)
        comp = await client.post(
            f"{prefix}/{tid}/complete",
            headers=nas_h,
            json={
                "success": True,
                "landed_path": "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4",
                "bytes_transferred": 10 * 1024 * 1024,
                "duration_ms": 1200,
                "avg_mbps": 69.9,
            },
        )
        assert comp.status_code == 200 and comp.json()["status"] == "landed"
        retry = await client.post(
            f"{prefix}/{tid}/complete",
            headers=nas_h,
            json={"success": False, "error": "late duplicate"},
        )
        assert retry.status_code == 200 and retry.json()["status"] == "landed"

        # 4. D6: Same content again is NOT short-circuited via file_landings; opens a fresh session
        again_init = await client.post(f"{prefix}/init", headers=a_h, json=init_body)
        assert again_init.status_code == 201, again_init.text
        assert again_init.json()["transfer_id"] != tid

        # 5. D7: Client-to-client transfer (NAS -> Client A) via /transfers & /send-pending
        await client.get(
            f"{prefix}/pending",
            headers=a_h,
            params={"consumer_id": "fs-client-a", "worker_id": "a:1", "limit": 0},
        )
        tr_resp = await client.post(
            f"{prefix}/transfers",
            headers=a_h,
            json={
                "source_node_id": "fs-cn-synology-sa6400",
                "target_node_id": "fs-client-a",
                "source_path": "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4",
            },
        )
        assert tr_resp.status_code == 201, tr_resp.text
        job = tr_resp.json()
        jid = job["transfer_job_id"]
        assert job["status"] == "queued"
        assert "source_path" not in job

        # Only source can claim from send-pending
        stolen = await client.get(
            f"{prefix}/send-pending",
            headers=a_h,
            params={"consumer_id": "fs-cn-synology-sa6400"},
        )
        assert stolen.status_code == 403
        jobs = (
            await client.get(
                f"{prefix}/send-pending",
                headers=nas_h,
                params={"consumer_id": "fs-cn-synology-sa6400"},
            )
        ).json()
        assert [j["transfer_job_id"] for j in jobs] == [jid]
        assert jobs[0]["source_path"] == "/volume3/FogNAS/FogMaly/影视/4k-clip.mp4"

        # Source starts with local size + sha256
        start_resp = await client.post(
            f"{prefix}/transfers/{jid}/start",
            headers=nas_h,
            json={"size_bytes": 10 * 1024 * 1024, "content_hash": content_hash},
        )
        assert start_resp.status_code == 201, start_resp.text
        push = start_resp.json()
        assert push["target_node_id"] == "fs-client-a"

        # Client A receives & completes
        recv = (
            await client.get(
                f"{prefix}/pending",
                headers=a_h,
                params={"consumer_id": "fs-client-a", "worker_id": "a:1"},
            )
        ).json()
        assert [(s["transfer_id"], s["fetch_id"]) for s in recv] == [(push["transfer_id"], jid)]
        done = await client.post(
            f"{prefix}/{push['transfer_id']}/complete",
            headers=a_h,
            json={"success": True, "landed_path": "/tmp/4k-clip.mp4", "bytes_transferred": 10 * 1024 * 1024},
        )
        assert done.status_code == 200 and done.json()["status"] == "landed"
        final = (await client.get(f"{prefix}/transfers/{jid}", headers=a_h)).json()
        assert final["status"] == "landed"

    await engine.dispose()
    relay_v2_store.clear()


@pytest.mark.asyncio
async def test_relay_v2_selection_probes_beyond_top_bandwidth_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        return "45.33.32.19" in url

    monkeypatch.setattr(relay_v2_routes, "_probe_provider_relay_v2_capable", probe)
    async with SessionLocal() as db:
        selected = await relay_v2_routes._select_relay_v2_providers(db, desired_count=4, size_bytes=1 << 20)

    assert len(probed) == 10
    assert [p["node_id"] for p in selected] == ["fs-p09"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_relay_v2_selection_prefers_east_asia_honors_env_and_db_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        ("fs-uk-velox-unlim", "GB", 990.0, False),
        ("fs-jp-aki-1g", "JP", 832.0, False),
        ("fs-jp-drained", "JP", 950.0, True),
        ("fs-us-sad-86", "US", 800.0, False),
        ("fs-jp-rfc-20", "JP", 760.0, False),
        ("fs-hk-lite-lv4", "HK", None, False),
    ]
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        for idx, (pid, region, bw, drained) in enumerate(specs):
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
                relay_drained=drained,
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
                    release_sha256="b" * 64,
                    process_id=200 + idx,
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

    monkeypatch.setattr(relay_v2_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    async with SessionLocal() as db:
        selected = await relay_v2_routes._select_relay_v2_providers(db, desired_count=4, size_bytes=1 << 20)

    ids = [p["node_id"] for p in selected]
    assert "fs-jp-aki-1g" not in ids
    assert "fs-jp-drained" not in ids
    assert ids == ["fs-jp-rfc-20", "fs-hk-lite-lv4", "fs-us-sad-86", "fs-uk-velox-unlim"]
    await engine.dispose()


def test_dynamic_ewma_ranking_decay_and_weighted_swrr_chunk_routes() -> None:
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
    assert (
        store.provider_score("p_fast", 500.0, now=t0)
        > store.provider_score("p_new", 500.0, now=t0)
        > store.provider_score("p_flaky", 500.0, now=t0)
        > store.provider_score("p_slow", 500.0, now=t0)
    )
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
    t_expired = t0 + timedelta(seconds=PROVIDER_PERF_DECAY_SECONDS + 1)
    assert store.provider_score("p_slow", 500.0, now=t_expired) == 500.0
    assert store.provider_weight("p_slow", now=t_expired) is None


@pytest.mark.asyncio
async def test_relay_v2_dynamic_chunks_ready_routes_auth_dedup_and_reranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        src = NodeORM(
            node_id="fs-client-dyn",
            name="Client Dyn",
            ip_address="100.86.76.50",
            role="client",
            roles="client,consumer",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="client",
            last_heartbeat_at=now,
        )
        nas = NodeORM(
            node_id="fs-cn-nas-dyn",
            name="NAS Dyn",
            ip_address="100.120.115.92",
            role="storage",
            roles="storage,consumer,client",
            region="CN",
            status=NodeStatus.ACTIVE,
            tags="nas,storage",
            last_heartbeat_at=now,
        )
        src_mat = cred_mgr.derive("fs-client-dyn", 1)
        src.access_token_hash = src_mat.token_hash
        src.access_token_prefix = src_mat.token_prefix
        src.access_token_version = src_mat.version
        nas_mat = cred_mgr.derive("fs-cn-nas-dyn", 1)
        nas.access_token_hash = nas_mat.token_hash
        nas.access_token_prefix = nas_mat.token_prefix
        nas.access_token_version = nas_mat.version
        db.add_all([src, nas])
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

    monkeypatch.setattr(relay_v2_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    app = FastAPI()
    app.include_router(relay_v2_routes.router, prefix="/api")

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    src_h = {"X-Node-Token": src_mat.token}
    nas_h = {"X-Node-Token": nas_mat.token}
    content_hash = f"sha256:{hashlib.sha256(b'dynamic-relay-v2-test').hexdigest()}"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get(
            "/api/relay-v2/pending",
            headers=nas_h,
            params={"consumer_id": "fs-cn-nas-dyn", "worker_id": "nas:1", "limit": 0},
        )
        init_data = (
            await client.post(
                "/api/relay-v2/init",
                headers=src_h,
                json={
                    "file_name": "dyn.bin",
                    "size_bytes": 6 * 1024 * 1024,
                    "content_hash": content_hash,
                    "target_node_id": "fs-cn-nas-dyn",
                    "dynamic_routing": True,
                    "max_providers": 6,
                },
            )
        ).json()
        tid = init_data["transfer_id"]
        assert [p["provider_id"] for p in init_data["providers"]] == ["fs-kr-slow", "fs-jp-fast"]

        spoof = await client.post(
            f"/api/relay-v2/{tid}/chunks-ready",
            headers=nas_h,
            json={"chunks": [{"chunk_index": 0, "provider_id": "fs-jp-fast"}]},
        )
        assert spoof.status_code == 403

        r1 = await client.post(
            f"/api/relay-v2/{tid}/chunks-ready",
            headers=src_h,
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
        assert r1.status_code == 200 and r1.json()["ready_count"] == 2

        r2 = await client.post(
            f"/api/relay-v2/{tid}/chunks-ready",
            headers=src_h,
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

        next_hash = f"sha256:{hashlib.sha256(b'dynamic-relay-v2-next').hexdigest()}"
        init2 = (
            await client.post(
                "/api/relay-v2/init",
                headers=src_h,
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
            uploader_node_id="client-1",
            target_node_id="nas-1",
            target_folder=None,
            is_micro_bundle=False,
            providers=[prov],
            dynamic_routing=True,
        )
    assert len(store.claim_pending_for_consumer("nas-1", "nas-worker", limit=1000)) == 40
    for i in range(25):
        store.create_fetch(
            requester_node_id="client-1",
            source_node_id="nas-1",
            content_hash=f"sha256:{hashlib.sha256(f'fetch-{i}'.encode()).hexdigest()}",
            size_bytes=2048,
            file_name=f"out-{i}.bin",
            source_path=f"/volume3/FogNAS/FogMaly/out-{i}.bin",
        )
    assert len(store.claim_fetches_for_source("nas-1", limit=1000)) == 25


@pytest.mark.asyncio
async def test_relay_v2_strictly_excludes_premium_priority_and_higher_tier_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
            ("fs-hk-rfc-huajuan", "HK", 100, '{"source": "finalshell", "tier": 1}', 1000.0),
            ("fs-jp-rfc-20", "JP", 100, None, 1000.0),
            ("fs-kr-seoul-bgp", "KR", 20, None, 1000.0),
            ("fs-hk-explicit-l2", "HK", 0, '{"tier": 2}', 1000.0),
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

    monkeypatch.setattr(relay_v2_routes, "_probe_provider_relay_v2_capable", lambda _url: True)
    async with SessionLocal() as db:
        selected = await relay_v2_routes._select_relay_v2_providers(db, desired_count=6)
        assert [item["node_id"] for item in selected] == ["fs-hk-normal", "fs-us-normal"]

    relay_v2_store.clear()
    await engine.dispose()
