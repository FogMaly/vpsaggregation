"""relay-v2: in-flight dedup, per-file bundle landings, landing audit and probe caching."""
from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes import desktop as desktop_routes
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.file import FileManifestORM
from app.models.landing import FileLandingORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.services.relay_v2_service import (
    PROVIDER_PROBE_FAIL_TTL_SECONDS,
    PROVIDER_PROBE_OK_TTL_SECONDS,
    ProviderProbeCache,
    relay_v2_probe_cache,
    relay_v2_store,
)

NAS = "fs-cn-synology-sa6400"


def _hash(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _node(node_id: str, role: str, tags: str, region: str, ip: str, now: datetime) -> NodeORM:
    return NodeORM(
        node_id=node_id,
        name=node_id,
        ip_address=ip,
        role=role,
        roles=role if role != "storage" else "storage,consumer",
        region=region,
        status=NodeStatus.ACTIVE,
        tags=tags,
        last_heartbeat_at=now,
    )


@pytest_asyncio.fixture
async def env(monkeypatch: pytest.MonkeyPatch):
    from pydantic import SecretStr

    from app.core.config import settings

    monkeypatch.setattr(
        settings.node_credential, "hmac_key", SecretStr("test-node-credential-hmac-key-32-bytes-minimum")
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    relay_v2_store.clear()
    relay_v2_probe_cache.clear()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred = NodeCredentialManager()
    tokens: dict[str, str] = {}
    now = datetime.utcnow()
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-storage", name="Storage", pool_type="storage", enabled=True))
        await db.flush()
        nodes = [
            _node("fs-win-a", "consumer", "desktop", "CN", "100.86.76.44", now),
            _node("fs-win-b", "consumer", "desktop", "CN", "100.86.76.45", now),
            _node(NAS, "storage", "nas,storage", "CN", "100.120.115.91", now),
            _node("fs-jp-1", "provider", "upload_provider", "JP", "45.33.32.10", now),
            _node("fs-sg-2", "provider", "upload_provider", "SG", "45.33.32.11", now),
        ]
        for idx, node in enumerate(nodes):
            mat = cred.derive(node.node_id, 1)
            node.access_token_hash = mat.token_hash
            node.access_token_prefix = mat.token_prefix
            node.access_token_version = mat.version
            node.access_token_revoked_at = None
            tokens[node.node_id] = mat.token
            db.add(node)
            if node.role == "provider":
                db.add(ResourcePoolMemberORM(pool_id="pool-storage", node_id=node.node_id, allocation_ratio=1.0, enabled=True))
                db.add(
                    NodeDataPlaneStatusORM(
                        node_id=node.node_id,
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

    probes: list[str] = []

    def probe(url: str) -> bool:
        probes.append(url)
        return True

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable", probe)

    app = FastAPI()
    app.include_router(desktop_routes.router, prefix="/api")

    async def _db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # The NAS is polling, so it counts as online for init.
        beat = await client.get(
            "/api/desktop/relay-v2/pending",
            headers={"X-Node-Token": tokens[NAS]},
            params={"consumer_id": NAS, "worker_id": "nas-rs:1", "limit": 0},
        )
        assert beat.status_code == 200
        yield client, tokens, SessionLocal, probes
    await engine.dispose()
    relay_v2_store.clear()


def _init_body(content_hash: str, **extra) -> dict:
    return {
        "file_name": "IMG_0001.jpg",
        "size_bytes": 3 * 1024 * 1024,
        "content_hash": content_hash,
        "target_node_id": NAS,
        **extra,
    }


@pytest.mark.asyncio
async def test_concurrent_duplicate_inits_share_one_session(env) -> None:
    client, tokens, _, _ = env
    content_hash = _hash(b"same photo twice")
    body = _init_body(content_hash, dedup_in_flight=True)

    first, second = await asyncio.gather(
        client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-a"]}, json=body),
        client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-b"]}, json=body),
    )
    responses = sorted([first, second], key=lambda r: r.status_code)
    assert [r.status_code for r in responses] == [200, 201], [r.text for r in responses]
    waiting, created = responses[0].json(), responses[1].json()
    assert waiting["in_flight"] is True
    assert waiting["transfer_id"] == created["transfer_id"]
    assert "providers" not in waiting  # nothing to upload; only the session to wait on

    # The device that was told to wait may read that session's status, though it is not its uploader.
    watcher = tokens["fs-win-a"] if first.status_code == 200 else tokens["fs-win-b"]
    status = await client.get(f"/api/desktop/relay-v2/{created['transfer_id']}", headers={"X-Node-Token": watcher})
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "streaming"


@pytest.mark.asyncio
async def test_old_clients_without_dedup_flag_still_get_their_own_session(env) -> None:
    client, tokens, _, _ = env
    body = _init_body(_hash(b"legacy client"))
    first = await client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-a"]}, json=body)
    second = await client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-a"]}, json=body)
    assert first.status_code == second.status_code == 201
    assert first.json()["transfer_id"] != second.json()["transfer_id"]


@pytest.mark.asyncio
async def test_finished_session_is_not_offered_as_in_flight(env) -> None:
    client, tokens, _, _ = env
    body = _init_body(_hash(b"failed first"), dedup_in_flight=True)
    first = await client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-a"]}, json=body)
    tid = first.json()["transfer_id"]
    failed = await client.post(
        f"/api/desktop/relay-v2/{tid}/complete",
        headers={"X-Node-Token": tokens[NAS]},
        json={"success": False, "error": "boom"},
    )
    assert failed.status_code == 200
    retry = await client.post("/api/desktop/relay-v2/init", headers={"X-Node-Token": tokens["fs-win-a"]}, json=body)
    assert retry.status_code == 201
    assert retry.json()["transfer_id"] != tid


@pytest.mark.asyncio
async def test_bundle_lands_one_landing_per_member_file(env) -> None:
    client, tokens, SessionLocal, _ = env
    bundle_hash = _hash(b"bundle blob")
    members = [(b"photo one", "phone/a.jpg"), (b"photo two!", "phone/b.jpg")]
    init = await client.post(
        "/api/desktop/relay-v2/init",
        headers={"X-Node-Token": tokens["fs-win-a"]},
        json=_init_body(bundle_hash, is_micro_bundle=True, file_name="__fognas_bundle.fgmb"),
    )
    tid = init.json()["transfer_id"]
    entries = [
        {
            "rel_path": rel,
            "landed_path": f"/volume3/FogNAS/FogMaly/{rel}",
            "size_bytes": len(data),
            "content_hash": _hash(data),
        }
        for data, rel in members
    ]
    done = await client.post(
        f"/api/desktop/relay-v2/{tid}/complete",
        headers={"X-Node-Token": tokens[NAS]},
        json={
            "success": True,
            "landed_path": entries[0]["landed_path"],
            "unpacked_files": [e["landed_path"] for e in entries],
            "unpacked_entries": entries,
        },
    )
    assert done.status_code == 200, done.text
    # A retried completion report must not duplicate anything.
    again = await client.post(
        f"/api/desktop/relay-v2/{tid}/complete",
        headers={"X-Node-Token": tokens[NAS]},
        json={"success": True, "unpacked_entries": entries},
    )
    assert again.status_code == 200

    async with SessionLocal() as db:
        landings = (await db.execute(select(FileLandingORM).order_by(FileLandingORM.plan_id))).scalars().all()
        manifests = {m.content_hash: m for m in (await db.execute(select(FileManifestORM))).scalars().all()}
    assert [(l.plan_id, l.content_hash, l.size_bytes, l.stored_path) for l in landings] == [
        (f"{tid}.{i}", e["content_hash"], e["size_bytes"], e["landed_path"]) for i, e in enumerate(entries)
    ]
    assert all(l.request_id == tid and l.storage_node for l in landings)
    assert bundle_hash not in {l.content_hash for l in landings}
    assert manifests[entries[1]["content_hash"]].file_name == "b.jpg"
    assert manifests[bundle_hash].mime_type == "application/x-fognas-bundle"

    # The member files now dedup individually.
    member = await client.post(
        "/api/desktop/relay-v2/init",
        headers={"X-Node-Token": tokens["fs-win-b"]},
        json=_init_body(entries[0]["content_hash"], size_bytes=entries[0]["size_bytes"]),
    )
    assert member.status_code == 200
    assert member.json()["already_landed"] is True
    assert member.json()["landed_path"] == entries[0]["landed_path"]


@pytest.mark.asyncio
async def test_landing_audit_pages_own_landings_and_forgets_missing_files(env) -> None:
    client, tokens, SessionLocal, _ = env
    hashes = [_hash(f"file {i}".encode()) for i in range(3)]
    async with SessionLocal() as db:
        for i, h in enumerate(hashes):
            db.add(FileManifestORM(content_hash=h, size_bytes=10 + i, file_name=f"f{i}"))
            db.add(
                FileLandingORM(
                    landing_id=f"lnd_{i}",
                    plan_id=f"r2_{i}",
                    request_id=f"r2_{i}",
                    content_hash=h,
                    node_id=NAS,
                    storage_node=True,
                    size_bytes=10 + i,
                    verification="full_hash",
                    stored_path=f"/volume1/f{i}",
                )
            )
        await db.commit()

    first = await client.get(
        "/api/desktop/relay-v2/landings-audit",
        headers={"X-Node-Token": tokens[NAS]},
        params={"node_id": NAS, "limit": 2},
    )
    assert first.status_code == 200, first.text
    page = first.json()
    assert [i["landing_id"] for i in page["items"]] == ["lnd_0", "lnd_1"]
    rest = await client.get(
        "/api/desktop/relay-v2/landings-audit",
        headers={"X-Node-Token": tokens[NAS]},
        params={"node_id": NAS, "after_id": page["next_after_id"]},
    )
    assert [i["landing_id"] for i in rest.json()["items"]] == ["lnd_2"]

    # Another device can neither read nor prune the NAS's landings.
    other = await client.get(
        "/api/desktop/relay-v2/landings-audit",
        headers={"X-Node-Token": tokens["fs-win-a"]},
        params={"node_id": NAS},
    )
    assert other.status_code == 403
    forged = await client.post(
        "/api/desktop/relay-v2/landings-audit",
        headers={"X-Node-Token": tokens["fs-win-a"]},
        json={"node_id": NAS, "missing": [{"landing_id": "lnd_1"}]},
    )
    assert forged.status_code == 403

    before = await client.post(
        "/api/desktop/relay-v2/init",
        headers={"X-Node-Token": tokens["fs-win-a"]},
        json=_init_body(hashes[1], size_bytes=11),
    )
    assert before.json().get("already_landed") is True

    pruned = await client.post(
        "/api/desktop/relay-v2/landings-audit",
        headers={"X-Node-Token": tokens[NAS]},
        json={"node_id": NAS, "missing": [{"landing_id": "lnd_1", "reason": "size_changed"}]},
    )
    assert pruned.json() == {"removed": 1}
    # The moved-away file is uploaded again instead of being reported as already stored.
    after = await client.post(
        "/api/desktop/relay-v2/init",
        headers={"X-Node-Token": tokens["fs-win-a"]},
        json=_init_body(hashes[1], size_bytes=11),
    )
    assert after.status_code == 201, after.text


def test_probe_cache_expires_failures_sooner_than_successes() -> None:
    cache = ProviderProbeCache()
    cache.put("https://ok", True, now=100.0)
    cache.put("https://bad", False, now=100.0)
    assert cache.get("https://ok", now=100.0 + PROVIDER_PROBE_OK_TTL_SECONDS - 1) is True
    assert cache.get("https://ok", now=100.0 + PROVIDER_PROBE_OK_TTL_SECONDS + 1) is None
    assert cache.get("https://bad", now=100.0 + PROVIDER_PROBE_FAIL_TTL_SECONDS - 1) is False
    assert cache.get("https://bad", now=100.0 + PROVIDER_PROBE_FAIL_TTL_SECONDS + 1) is None
    assert cache.get("https://unknown") is None


def test_probe_is_cached_between_inits(monkeypatch: pytest.MonkeyPatch) -> None:
    relay_v2_probe_cache.clear()
    calls: list[str] = []

    def uncached(url: str, timeout: float) -> bool:
        calls.append(url)
        return True

    monkeypatch.setattr(desktop_routes, "_probe_provider_relay_v2_capable_uncached", uncached)
    for _ in range(5):
        assert desktop_routes._probe_provider_relay_v2_capable("https://45.33.32.10:18444") is True
    assert calls == ["https://45.33.32.10:18444"]
    relay_v2_probe_cache.clear()
