"""Unit tests for D8 mutual control: client commands, policy, audit, and DB-backed relay drain."""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.routes import clients as clients_routes
from app.api.routes import data_plane as data_plane_routes
from app.api.routes import relay_v2 as relay_v2_routes
from app.api.routes import relays as relays_routes
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.enums import EventType, NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.models.data_plane import NodeDataPlaneStatusORM
from app.models.event import EventORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.services.client_control_service import client_command_hub, parse_client_policy
from app.services.relay_v2_service import relay_v2_policy, relay_v2_probe_cache, relay_v2_store

ADMIN_KEY = "test-admin-mutual-control-key"
NAS_A = "fs-cn-synology-sa6400"
CLIENT_B = "fs-client-b"
RELAY_1 = "fs-jp-1"
RELAY_2 = "fs-sg-2"


def test_parse_client_policy_defaults_open_and_supports_csv_and_json() -> None:
    cmds, acts = parse_client_policy("nas,storage")
    assert cmds == {"status", "pause_receive", "resume_receive", "set_limits", "send"}
    assert acts == {"transfer", "relay_drain", "relay_undrain"}

    cmds_csv, acts_csv = parse_client_policy(
        "nas,allowed_commands=status|pause_receive,allowed_client_actions=transfer"
    )
    assert cmds_csv == {"status", "pause_receive"}
    assert acts_csv == {"transfer"}

    cmds_json, acts_json = parse_client_policy(
        json.dumps({"allowed_commands": ["status"], "allowed_client_actions": []})
    )
    assert cmds_json == {"status"}
    assert acts_json == set()

    cmds_none, acts_none = parse_client_policy("allowed_commands=none,allowed_client_actions=none")
    assert cmds_none == set()
    assert acts_none == set()


@pytest_asyncio.fixture
async def mutual_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.api, "api_keys", ADMIN_KEY)
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    relay_v2_store.clear()
    relay_v2_probe_cache.clear()
    relay_v2_policy.clear()
    client_command_hub.clear()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred = NodeCredentialManager()
    tokens: dict[str, str] = {}
    now = datetime.utcnow()
    async with SessionLocal() as db:
        db.add(ResourcePoolORM(pool_id="pool-egress", name="Egress", pool_type="storage", enabled=True))
        await db.flush()
        specs = [
            (NAS_A, "storage", "storage,consumer,client", "nas,storage", "CN", "100.120.115.91"),
            (CLIENT_B, "client", "client,consumer", "client", "CN", "100.120.115.92"),
            ("fs-jp-1", "provider", "provider,relay,storage", "upload_provider", "JP", "45.33.32.10"),
            ("fs-sg-2", "provider", "provider,relay,storage", "upload_provider", "SG", "45.33.32.11"),
        ]
        for idx, (nid, role, roles, tags, region, ip) in enumerate(specs):
            node = NodeORM(
                node_id=nid,
                name=nid,
                role=role,
                roles=roles,
                tags=tags,
                region=region,
                ip_address=ip,
                status=NodeStatus.ACTIVE,
                last_heartbeat_at=now,
            )
            mat = cred.derive(nid, 1)
            node.access_token_hash = mat.token_hash
            node.access_token_prefix = mat.token_prefix
            node.access_token_version = mat.version
            tokens[nid] = mat.token
            db.add(node)
            if role == "provider":
                db.add(ResourcePoolMemberORM(pool_id="pool-egress", node_id=nid, allocation_ratio=1.0, enabled=True))
                db.add(
                    NodeDataPlaneStatusORM(
                        node_id=nid,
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
    app.include_router(clients_routes.router, prefix="/api")
    app.include_router(data_plane_routes.router, prefix="/api")
    app.include_router(relays_routes.router, prefix="/api")
    app.include_router(relay_v2_routes.router, prefix="/api")

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, tokens, SessionLocal

    await engine.dispose()
    relay_v2_store.clear()
    relay_v2_probe_cache.clear()
    relay_v2_policy.clear()
    client_command_hub.clear()


@pytest.mark.asyncio
async def test_platform_to_client_command_lifecycle_long_poll_and_audit(mutual_env) -> None:
    client, tokens, SessionLocal = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    other_h = {"X-Node-Token": tokens[CLIENT_B]}

    # Idle poll with wait_seconds=0 returns 204 immediately
    idle = await client.get("/api/clients/self/commands/next", headers=nas_h, params={"wait_seconds": 0})
    assert idle.status_code == 204

    # Concurrent long-poll wakes up immediately when admin enqueues a command
    async def _enqueue_later():
        await asyncio.sleep(0.08)
        return await client.post(
            f"/api/clients/{NAS_A}/commands",
            headers=admin_h,
            json={"kind": "set_limits", "args": {"max_sessions": 4, "lane_cap": 6}},
        )

    poll_task = asyncio.create_task(
        client.get("/api/clients/self/commands/next", headers=nas_h, params={"wait_seconds": 5})
    )
    enq_resp = await _enqueue_later()
    assert enq_resp.status_code == 201, enq_resp.text
    cmd_id = enq_resp.json()["id"]

    claimed_resp = await poll_task
    assert claimed_resp.status_code == 200, claimed_resp.text
    claimed = claimed_resp.json()
    assert claimed["id"] == cmd_id
    assert claimed["kind"] == "set_limits"
    assert claimed["args"] == {"max_sessions": 4, "lane_cap": 6}
    assert claimed["status"] == "claimed"

    # Another client cannot submit results for NAS's command
    forged = await client.post(
        f"/api/clients/self/commands/{cmd_id}/result",
        headers=other_h,
        json={"status": "done", "result": {"ok": True}},
    )
    assert forged.status_code == 403

    # NAS reports execution result
    res = await client.post(
        f"/api/clients/self/commands/{cmd_id}/result",
        headers=nas_h,
        json={"status": "done", "result": {"max_sessions": 4, "lane_cap": 6}},
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "done"
    assert res.json()["result"] == {"max_sessions": 4, "lane_cap": 6}

    # Admin sees command history and audit events
    hist = await client.get(f"/api/clients/{NAS_A}/commands", headers=admin_h)
    assert hist.status_code == 200
    assert [c["id"] for c in hist.json()] == [cmd_id]

    async with SessionLocal() as db:
        events = (await db.execute(select(EventORM).order_by(EventORM.id))).scalars().all()
        etypes = [e.event_type for e in events]
    assert EventType.CLIENT_COMMAND_CREATED.value in etypes
    assert EventType.CLIENT_COMMAND_FINISHED.value in etypes


@pytest.mark.asyncio
async def test_client_relay_drain_persists_in_db_and_excludes_from_selection(mutual_env) -> None:
    client, tokens, SessionLocal = mutual_env
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}
    admin_h = {"X-API-Key": ADMIN_KEY}

    # Client reads relay summary
    relays_resp = await client.get("/api/relays", headers=nas_h)
    assert relays_resp.status_code == 200, relays_resp.text
    body = relays_resp.json()
    assert body["summary"]["total_relays"] == 2
    assert body["summary"]["schedulable_relays"] == 2
    # Non-admin client read omits admin-only ip_address
    assert "ip_address" not in body["relays"][0]

    # Client drains fs-jp-1
    drain_resp = await client.post(
        "/api/clients/self/relay-actions",
        headers=nas_h,
        json={"relay_id": "fs-jp-1", "action": "drain", "reason": "high loss from NAS"},
    )
    assert drain_resp.status_code == 200, drain_resp.text
    assert drain_resp.json()["relay_drained"] is True
    assert drain_resp.json()["relay_drained_by"] == f"node:{NAS_A}"

    # New relay-v2 session MUST exclude drained fs-jp-1 and only pick fs-sg-2
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0},
    )
    init_resp = await client.post(
        "/api/relay-v2/init",
        headers=nas_h,
        json={
            "file_name": "big.bin",
            "size_bytes": 4 * 1024 * 1024,
            "content_hash": "sha256:" + hashlib.sha256(b"drain-test").hexdigest(),
            "target_node_id": CLIENT_B,
        },
    )
    assert init_resp.status_code == 201, init_resp.text
    assert [p["provider_id"] for p in init_resp.json()["providers"]] == ["fs-sg-2"]

    # Admin undrains fs-jp-1 -> returns to selection
    undrain = await client.post("/api/relays/fs-jp-1/undrain", headers=admin_h)
    assert undrain.status_code == 200
    assert undrain.json()["relay_drained"] is False

    init2 = await client.post(
        "/api/relay-v2/init",
        headers=nas_h,
        json={
            "file_name": "big2.bin",
            "size_bytes": 4 * 1024 * 1024,
            "content_hash": "sha256:" + hashlib.sha256(b"undrain-test").hexdigest(),
            "target_node_id": CLIENT_B,
        },
    )
    assert init2.status_code == 201
    assert sorted(p["provider_id"] for p in init2.json()["providers"]) == ["fs-jp-1", "fs-sg-2"]

    async with SessionLocal() as db:
        events = (await db.execute(select(EventORM).order_by(EventORM.id))).scalars().all()
        etypes = [e.event_type for e in events]
    assert EventType.RELAY_DRAINED.value in etypes
    assert EventType.RELAY_UNDRAINED.value in etypes


@pytest.mark.asyncio
async def test_client_policy_tags_enforce_command_and_action_limits(mutual_env) -> None:
    client, tokens, SessionLocal = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}

    async with SessionLocal() as db:
        node = (await db.execute(select(NodeORM).where(NodeORM.node_id == NAS_A))).scalar_one()
        node.tags = "nas,allowed_commands=status,allowed_client_actions=transfer"
        await db.commit()

    # Disallowed command -> 403
    denied_cmd = await client.post(
        f"/api/clients/{NAS_A}/commands",
        headers=admin_h,
        json={"kind": "pause_receive"},
    )
    assert denied_cmd.status_code == 403

    # Allowed command -> 201
    ok_cmd = await client.post(
        f"/api/clients/{NAS_A}/commands",
        headers=admin_h,
        json={"kind": "status"},
    )
    assert ok_cmd.status_code == 201

    # Disallowed client action (relay_drain) -> 403
    denied_act = await client.post(
        "/api/clients/self/relay-actions",
        headers=nas_h,
        json={"relay_id": "fs-jp-1", "action": "drain"},
    )
    assert denied_act.status_code == 403


@pytest.mark.asyncio
async def test_client_self_transfers_end_to_end(mutual_env) -> None:
    client, tokens, _ = mutual_env
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}

    # Both clients heartbeat so control plane knows they are polling
    await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 0})
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0},
    )

    # NAS initiates a D7 transfer to CLIENT_B with only target + source_path
    tr = await client.post(
        "/api/clients/self/transfers",
        headers=nas_h,
        json={"target_node_id": CLIENT_B, "source_path": "/volume3/archive/movie.mkv"},
    )
    assert tr.status_code == 201, tr.text
    job = tr.json()
    jid = job["transfer_job_id"]
    assert job["source_node_id"] == NAS_A
    assert job["target_node_id"] == CLIENT_B
    assert job["file_name"] == "movie.mkv"

    # NAS claims from send-pending and starts with discovered size + sha256
    pending = (
        await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A})
    ).json()
    assert [p["transfer_job_id"] for p in pending] == [jid]
    assert pending[0]["source_path"] == "/volume3/archive/movie.mkv"

    chash = "sha256:" + hashlib.sha256(b"movie-bytes").hexdigest()
    started = await client.post(
        f"/api/relay-v2/transfers/{jid}/start",
        headers=nas_h,
        json={"size_bytes": 8 * 1024 * 1024, "content_hash": chash},
    )
    assert started.status_code == 201, started.text
    tid = started.json()["transfer_id"]

    # CLIENT_B claims and completes
    recv = (
        await client.get(
            "/api/relay-v2/pending",
            headers=b_h,
            params={"consumer_id": CLIENT_B, "worker_id": "b:1"},
        )
    ).json()
    assert [s["transfer_id"] for s in recv] == [tid]

    done = await client.post(
        f"/api/relay-v2/{tid}/complete",
        headers=b_h,
        json={"success": True, "landed_path": "/dst/movie.mkv", "bytes_transferred": 8 * 1024 * 1024},
    )
    assert done.status_code == 200 and done.json()["status"] == "landed"

    final = await client.get(f"/api/clients/self/transfers/{jid}", headers=nas_h)
    assert final.status_code == 200
    assert final.json()["status"] == "landed"


@pytest.mark.asyncio
async def test_paused_client_refuses_new_sessions_until_resumed(mutual_env) -> None:
    client, tokens, _ = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}

    await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 0})
    # CLIENT_B reports paused=true while staying online
    p_resp = await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0, "paused": "true"},
    )
    assert p_resp.status_code == 200 and p_resp.json() == []

    # Clients list reflects receive_paused=True and excludes relay providers with storage role
    clients_list = (await client.get("/api/clients", headers=admin_h)).json()["clients"]
    assert {c["node_id"] for c in clients_list} == {NAS_A, CLIENT_B}
    b_entry = next(c for c in clients_list if c["node_id"] == CLIENT_B)
    assert b_entry["consumer_online"] is True
    assert b_entry["receive_paused"] is True

    # New D7 transfer or relay-v2 init toward paused CLIENT_B is rejected with 409 target_receive_paused
    refused_tr = await client.post(
        "/api/relay-v2/transfers",
        headers=admin_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/vol/x.bin"},
    )
    assert refused_tr.status_code == 409 and refused_tr.json()["detail"] == "target_receive_paused"

    refused_init = await client.post(
        "/api/relay-v2/init",
        headers=nas_h,
        json={
            "file_name": "x.bin",
            "size_bytes": 1024 * 1024,
            "content_hash": "sha256:" + hashlib.sha256(b"paused").hexdigest(),
            "target_node_id": CLIENT_B,
        },
    )
    assert refused_init.status_code == 409 and refused_init.json()["detail"] == "target_receive_paused"

    # CLIENT_B resumes -> new transfer succeeds immediately
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0, "paused": "false"},
    )
    ok_tr = await client.post(
        "/api/relay-v2/transfers",
        headers=admin_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/vol/x.bin"},
    )
    assert ok_tr.status_code == 201, ok_tr.text


@pytest.mark.asyncio
async def test_hash_phase_heartbeat_prevents_large_file_timeout_and_acked_chunks_flow(mutual_env) -> None:
    """Regression #2 (large-file hash heartbeat) + #8 (receiver chunk ACK feedback)."""
    from datetime import datetime, timedelta
    from app.services.relay_v2_service import RELAY_V2_FETCH_START_SECONDS, relay_v2_store

    client, tokens, _ = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}

    await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 0})
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0},
    )

    tr = await client.post(
        "/api/relay-v2/transfers",
        headers=admin_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/vol/huge.mkv"},
    )
    assert tr.status_code == 201
    jid = tr.json()["fetch_id"]

    claimed = (await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A})).json()
    assert [c["fetch_id"] for c in claimed] == [jid]

    # Send hash-phase heartbeat while active, then simulate claimed > 300s ago
    hb0 = await client.post(f"/api/relay-v2/transfers/{jid}/heartbeat", headers=nas_h)
    assert hb0.status_code == 200, hb0.text
    fetch_obj = relay_v2_store.get_fetch(jid)
    assert fetch_obj is not None
    fetch_obj.claimed_at = datetime.utcnow() - timedelta(seconds=RELAY_V2_FETCH_START_SECONDS + 120)
    hb = await client.post(f"/api/relay-v2/transfers/{jid}/heartbeat", headers=nas_h)
    assert hb.status_code == 200, hb.text
    assert hb.json()["status"] == "claimed"

    # Reaping must NOT expire the actively hashing job
    still_alive = relay_v2_store.get_fetch(jid)
    assert still_alive is not None and still_alive.status == "claimed"

    # Start dynamic session and test receiver chunks-acked -> uploader chunks-ready feedback (#8)
    chash = "sha256:" + hashlib.sha256(b"huge").hexdigest()
    started = await client.post(
        f"/api/relay-v2/transfers/{jid}/start",
        headers=nas_h,
        json={"size_bytes": 16 * 1024 * 1024, "content_hash": chash, "dynamic_routing": True},
    )
    assert started.status_code == 201, started.text
    tid = started.json()["transfer_id"]
    first_prov = started.json()["providers"][0]["provider_id"]

    # Receiver acknowledges chunks 0 and 2; non-target client is forbidden
    forb = await client.post(f"/api/relay-v2/{tid}/chunks-acked", headers=nas_h, json={"chunk_indices": [0]})
    assert forb.status_code == 403
    ack_r = await client.post(
        f"/api/relay-v2/{tid}/chunks-acked",
        headers=b_h,
        json={"chunk_indices": [0, 2]},
    )
    assert ack_r.status_code == 200 and ack_r.json()["acked_count"] == 2

    # Uploader's next chunks-ready receives acked_chunks=[0, 2]
    ready_r = await client.post(
        f"/api/relay-v2/{tid}/chunks-ready",
        headers=nas_h,
        json={"chunks": [{"chunk_index": 1, "provider_id": first_prov}], "uploader_done": False},
    )
    assert ready_r.status_code == 200
    assert ready_r.json()["acked_chunks"] == [0, 2]


@pytest.mark.asyncio
async def test_cross_client_pull_allowlist_and_admin_drain_protection(mutual_env) -> None:
    """Regression #5 (cross-client pull allowlist) + #9 (client cannot undrain admin drain)."""
    client, tokens, SessionLocal = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}

    await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 0})
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0},
    )

    # #5: By default, CLIENT_B pulling directly from NAS_A is denied (pull_not_allowed_by_source_policy)
    denied_default = await client.post(
        "/api/clients/self/transfers",
        headers=b_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/volume3/private/secret.txt"},
    )
    assert denied_default.status_code == 403
    assert denied_default.json()["detail"]["code"] == "pull_not_allowed_by_source_policy"

    # Allow /volume3/shared for CLIENT_B on NAS_A
    async with SessionLocal() as db:
        nas_row = (await db.execute(select(NodeORM).where(NodeORM.node_id == NAS_A))).scalar_one()
        nas_row.tags = "allowed_pull_prefixes=/volume3/shared,allowed_pull_requesters=" + CLIENT_B
        await db.commit()

    # Path outside allowlist (including prefix-collision /volume3/shared2) is denied
    for bad_path in ("/volume3/private/secret.txt", "/volume3/shared2/leak.bin"):
        r = await client.post(
            "/api/clients/self/transfers",
            headers=b_h,
            json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": bad_path},
        )
        assert r.status_code == 403, f"Expected 403 for {bad_path}, got {r.status_code}: {r.text}"
        assert r.json()["detail"]["code"] == "pull_path_not_in_allowlist"

    # Path inside allowlist succeeds and carries allowed_pull_prefixes to the source client
    ok_pull = await client.post(
        "/api/clients/self/transfers",
        headers=b_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/volume3/shared/ok.bin"},
    )
    assert ok_pull.status_code == 201, ok_pull.text
    pull_jid = ok_pull.json()["fetch_id"]

    # Admin-initiated transfer omits allowed_pull_prefixes (not restricted to cross-client pull allowlist)
    adm_tr = await client.post(
        "/api/relay-v2/transfers",
        headers=admin_h,
        json={"source_node_id": NAS_A, "target_node_id": CLIENT_B, "source_path": "/volume3/private/admin.bin"},
    )
    assert adm_tr.status_code == 201, adm_tr.text
    adm_jid = adm_tr.json()["fetch_id"]

    claimed_jobs = (
        await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 10})
    ).json()
    by_id = {j["fetch_id"]: j for j in claimed_jobs}
    assert by_id[pull_jid].get("allowed_pull_prefixes") == ["/volume3/shared"]
    assert "allowed_pull_prefixes" not in by_id[adm_jid]

    # #9: Admin drains RELAY_1 -> client cannot undrain it, admin can
    d_adm = await client.post(f"/api/relays/{RELAY_1}/drain", headers=admin_h, json={"reason": "maintenance"})
    assert d_adm.status_code == 200
    c_undrain = await client.post(
        "/api/clients/self/relay-actions",
        headers=nas_h,
        json={"relay_id": RELAY_1, "action": "undrain"},
    )
    assert c_undrain.status_code == 403
    assert c_undrain.json()["detail"]["code"] == "admin_drain_protected"

    # Admin restores RELAY_1, then client drains & undrains it itself (still allowed!)
    assert (await client.post(f"/api/relays/{RELAY_1}/undrain", headers=admin_h)).status_code == 200
    assert (
        await client.post(
            "/api/clients/self/relay-actions",
            headers=nas_h,
            json={"relay_id": RELAY_1, "action": "drain", "reason": "high rtt"},
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/clients/self/relay-actions",
            headers=nas_h,
            json={"relay_id": RELAY_1, "action": "undrain"},
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_global_policy_persists_and_enforces_rate_limits_and_live_provider_endpoint(mutual_env) -> None:
    """Regression #6 (policy persistence & enforcement) + #7 (live heartbeat provider_endpoint)."""
    from app.services.relay_v2_service import relay_v2_policy, relay_v2_store

    client, tokens, _ = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}
    nas_h = {"X-Node-Token": tokens[NAS_A]}
    b_h = {"X-Node-Token": tokens[CLIENT_B]}
    r1_h = {"X-Node-Token": tokens[RELAY_1]}

    await client.get("/api/relay-v2/send-pending", headers=nas_h, params={"consumer_id": NAS_A, "limit": 0})
    await client.get(
        "/api/relay-v2/pending",
        headers=b_h,
        params={"consumer_id": CLIENT_B, "worker_id": "b:1", "limit": 0},
    )

    # #7: Relay reports live custom port via PUT /api/nodes/self/data-plane-status
    now_unix = int(__import__("time").time())
    hb = await client.put(
        "/api/nodes/self/data-plane-status",
        headers=r1_h,
        json={
            "sequence": 2,
            "release_sha256": "a" * 64,
            "process_id": 102,
            "process_started_at_unix": 1_700_000_000,
            "observed_at_unix": now_unix,
            "modes": ["provider"],
            "reported_up": True,
            "provider_status": "healthy",
            "consumer_status": "disabled",
            "promotion_status": "disabled",
            "provider_endpoint": "https://45.33.32.10:19444",
        },
    )
    assert hb.status_code == 200, hb.text
    assert relay_v2_store.get_provider_endpoint(RELAY_1) == "https://45.33.32.10:19444"

    # #6: Set global policy + node rate limit, simulate control-plane restart (clear in-memory cache)
    p_upd = await client.patch(
        "/api/relays/policy",
        headers=admin_h,
        json={
            "default_max_providers": 1,
            "default_tail_mirror_ratio": 0.0,
            "global_rate_limit_mbps": 80.0,
        },
    )
    assert p_upd.status_code == 200
    n_upd = await client.patch(
        f"/api/relays/{RELAY_1}/policy",
        headers=admin_h,
        json={"relay_rate_limit_mbps": 45.0},
    )
    assert n_upd.status_code == 200

    # Simulate control plane restart: clear in-memory policy cache, verify DB hydration restores it
    relay_v2_policy.clear()
    restored = (await client.get("/api/relays/policy", headers=admin_h)).json()
    assert restored["default_max_providers"] == 1
    assert restored["default_tail_mirror_ratio"] == 0.0
    assert restored["global_rate_limit_mbps"] == 80.0

    # Open a session without overriding max_providers/tail_mirror_ratio -> policy is truly enforced!
    init_r = await client.post(
        "/api/relay-v2/init",
        headers=nas_h,
        json={
            "file_name": "rate-test.bin",
            "size_bytes": 16 * 1024 * 1024,
            "content_hash": "sha256:" + hashlib.sha256(b"rate-test").hexdigest(),
            "target_node_id": CLIENT_B,
        },
    )
    assert init_r.status_code == 201, init_r.text
    body = init_r.json()
    assert len(body["providers"]) == 1, f"default_max_providers=1 not enforced: {body['providers']}"
    assert body["tail_mirrored_chunks"] == 0, "default_tail_mirror_ratio=0.0 not enforced"
    prov0 = body["providers"][0]
    if prov0["provider_id"] == RELAY_1:
        assert ":19444/" in prov0["put_url_template"], f"live endpoint port not used: {prov0}"
        assert prov0["rate_limit_mbps"] == 45.0
    else:
        assert prov0["rate_limit_mbps"] == 80.0


def test_relay_v2_routers_have_no_duplicate_method_paths() -> None:
    """Guard against accidentally registering the same (method, path) twice."""
    for router_obj in (relay_v2_routes.router, relay_v2_routes.legacy_router):
        seen: set[tuple[str, str]] = set()
        for route in router_obj.routes:
            methods = getattr(route, "methods", None) or set()
            path = getattr(route, "path", "")
            for m in methods:
                key = (m, path)
                assert key not in seen, f"Duplicate route registered: {key}"
                seen.add(key)


@pytest.mark.asyncio
async def test_policy_persists_only_explicit_overrides_and_retries_after_db_error(
    mutual_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un-overridden env defaults must remain dynamic after restart, and DB errors must not lock out retry."""
    from app.services.relay_v2_service import ensure_relay_policy_hydrated, relay_v2_policy

    client, _, _ = mutual_env
    admin_h = {"X-API-Key": ADMIN_KEY}

    # Only override global_rate_limit_mbps; leave default_max_providers & parallelism to env defaults
    monkeypatch.setenv("CP_RELAY_V2_MAX_PROVIDERS", "8")
    r = await client.patch("/api/relays/policy", headers=admin_h, json={"global_rate_limit_mbps": 120.0})
    assert r.status_code == 200 and r.json()["default_max_providers"] == 8

    # Simulate restart with an updated env var: un-overridden default_max_providers must pick up 12
    relay_v2_policy.clear()
    monkeypatch.setenv("CP_RELAY_V2_MAX_PROVIDERS", "12")

    # First, simulate a transient DB error during hydration -> must NOT lock is_hydrated=True
    class _BrokenSession:
        async def execute(self, *_a, **_kw):
            raise RuntimeError("transient db error")

    fallback = await ensure_relay_policy_hydrated(_BrokenSession())
    assert fallback["global_rate_limit_mbps"] is None
    assert not relay_v2_policy.is_hydrated(), "Transient DB failure must not lock out future hydration"

    # Once DB recovers, hydration succeeds: restores explicit rate limit AND honors new env default 12
    recovered = (await client.get("/api/relays/policy", headers=admin_h)).json()
    assert recovered["global_rate_limit_mbps"] == 120.0
    assert recovered["default_max_providers"] == 12
