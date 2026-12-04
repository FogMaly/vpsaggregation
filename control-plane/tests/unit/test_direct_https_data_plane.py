"""Unit and integration tests for opt-in Headscale-free direct_https mode."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import socket
import ssl
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.agent.consumer_downloader import (
    _endpoint_candidate,
    _open_candidate_request,
    _providers,
    _validated_endpoint_candidates,
    download_from_plan,
)
from app.agent.provider_server import (
    TRANSPORT_MODE_OVERLAY,
    TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
    FileCatalog,
    build_handler,
    serve,
)
from app.agent.tailscale_localapi import TailscaleLocalStatus
from app.agent.transfer_auth import (
    InvalidTransferToken,
    issue_transfer_token,
    verify_transfer_token,
)
from app.api.routes.data_plane import router as data_plane_router
from app.api.routes.transfers import router as transfers_router
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.models.data_plane import NodeDataPlaneStatusReport
from app.models.file import FileManifestORM, ProviderInventoryORM
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.models.transfer import TransferRequestCreate
from app.repositories.data_plane_status_repo import DataPlaneStatusRepository
from app.repositories.file_repo import (
    FileManifestRepository,
    ProviderInventoryRepository,
    ProviderReputationRepository,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import (
    DownloadPlanRepository,
    TransferReportRepository,
    TransferRequestRepository,
)
from app.services.data_plane_status_service import (
    DataPlaneStatusError,
    DataPlaneStatusService,
)
from app.services.file_access_service import TransferAuthorizationError
from app.services.transfer_service import TransferService


RELEASE = "a" * 64


def _status_payload(
    now: datetime,
    *,
    sequence: int = 1,
    modes: list[str] | None = None,
    provider_status: str = "disabled",
    consumer_status: str = "healthy",
) -> dict[str, object]:
    return {
        "sequence": sequence,
        "release_sha256": RELEASE,
        "process_id": 4242,
        "process_started_at_unix": int(
            (now - timedelta(minutes=1)).replace(tzinfo=timezone.utc).timestamp()
        ),
        "observed_at_unix": int(now.replace(tzinfo=timezone.utc).timestamp()),
        "modes": modes or ["consumer"],
        "reported_up": True,
        "provider_status": provider_status,
        "consumer_status": consumer_status,
        "promotion_status": "disabled",
    }


def _tls_cert(root: Path, hostname: str) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]),
            critical=False,
        )
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = root / "direct-ca.pem"
    key_path = root / "direct-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _load_agent_data_plane_module():
    repo_root = Path(__file__).resolve().parents[3]
    agent_dir = str(repo_root / "agent")
    if agent_dir not in sys.path:
        sys.path.insert(0, agent_dir)
    module_path = repo_root / "agent" / "vpsagg_data_plane.py"
    spec = importlib.util.spec_from_file_location("vpsagg_data_plane_direct_test", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_direct_https_gate_http_routes_opt_in_and_fail_closed_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-hmac-secret-key-0123456789"),
    )
    manager = NodeCredentialManager(key="test-node-hmac-secret-key-0123456789")

    material = manager.derive("fs-cn-synology-sa6400", 1)
    consumer_node = NodeORM(
        node_id="fs-cn-synology-sa6400",
        name="SA6400",
        ip_address="192.168.1.20",
        region="CN",
        role="consumer",
        status=NodeStatus.HEALTHY,
        access_token_hash=material.token_hash,
        access_token_prefix=material.token_prefix,
        access_token_version=material.version,
    )
    consumer_token = material.token
    async with factory() as session:
        session.add(consumer_node)
        await session.commit()

    app = FastAPI()
    app.include_router(data_plane_router, prefix="/api")
    app.include_router(transfers_router, prefix="/api")

    async def override_db():
        async with factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = override_db

    now = datetime.utcnow().replace(microsecond=0)
    transport = httpx.ASGITransport(app=app)
    headers = {"X-Node-Token": consumer_token}

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Default: CP_DATA_PLANE_DIRECT_HTTPS_ENABLED=False -> fail closed!
            monkeypatch.setattr(settings.data_plane, "direct_https_enabled", False)
            status_resp = await client.put(
                "/api/nodes/self/data-plane-status",
                json=_status_payload(now, sequence=1),
                headers=headers,
            )
            assert status_resp.status_code == 409
            assert status_resp.json()["detail"]["code"] == "network_identity_unbound"

            plans_resp = await client.get(
                "/api/transfers/plans",
                params={"consumer_id": "fs-cn-synology-sa6400", "status": "claimable"},
                headers=headers,
            )
            assert plans_resp.status_code == 503

            # Opt-in: CP_DATA_PLANE_DIRECT_HTTPS_ENABLED=True -> status 200 & plans 200!
            monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
            status_ok = await client.put(
                "/api/nodes/self/data-plane-status",
                json=_status_payload(now, sequence=1),
                headers=headers,
            )
            assert status_ok.status_code == 200
            body = status_ok.json()
            assert body["node_id"] == "fs-cn-synology-sa6400"
            assert body["consumer_verified_up"] is True
            assert body["provider_verified_up"] is False

            plans_ok = await client.get(
                "/api/transfers/plans",
                params={"consumer_id": "fs-cn-synology-sa6400", "status": "claimable"},
                headers=headers,
            )
            assert plans_ok.status_code == 200
            assert plans_ok.json() == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_direct_https_preserves_cn_egress_blocking_and_provider_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)

    now = datetime.utcnow().replace(microsecond=0)
    try:
        async with factory() as session:
            session.add_all(
                [
                    NodeORM(
                        node_id="vps-jp-01",
                        name="JP Provider",
                        ip_address="203.0.113.10",
                        region="JP",
                        role="data",
                        status=NodeStatus.HEALTHY,
                    ),
                    NodeORM(
                        node_id="nas-cn-01",
                        name="CN NAS",
                        ip_address="203.0.113.20",
                        region="CN",
                        role="data",
                        status=NodeStatus.HEALTHY,
                    ),
                    ResourcePoolORM(
                        pool_id="pool-egress",
                        name="Overseas Egress",
                        pool_type="egress",
                        enabled=True,
                        scheduling_weight=100,
                    ),
                    ResourcePoolMemberORM(
                        pool_id="pool-egress",
                        node_id="vps-jp-01",
                        enabled=True,
                        allocation_ratio=1.0,
                        priority=0,
                    ),
                    ResourcePoolMemberORM(
                        pool_id="pool-egress",
                        node_id="nas-cn-01",
                        enabled=True,
                        allocation_ratio=1.0,
                        priority=0,
                    ),
                ]
            )
            await session.commit()

            service = DataPlaneStatusService(DataPlaneStatusRepository(session))
            provider_report = NodeDataPlaneStatusReport(
                **_status_payload(
                    now,
                    sequence=1,
                    modes=["provider"],
                    provider_status="healthy",
                    consumer_status="disabled",
                )
            )
            await service.receive("vps-jp-01", provider_report, now=now)
            verified = await service.verify_provider_inventory(
                "vps-jp-01",
                generation=(RELEASE, 4242, provider_report.process_started_at_unix),
                declared_sequence=1,
                now=now,
            )
            assert verified is not None
            assert verified.provider_verified_up is True
            gated = await service.provider_gate("vps-jp-01", now=now, require_verified=True)
            assert gated is not None

            # CN node still cannot be authorized as a provider even with direct_https_enabled=True
            await service.receive("nas-cn-01", provider_report, now=now)
            with pytest.raises(DataPlaneStatusError) as cn_exc:
                await service.verify_provider_inventory(
                    "nas-cn-01",
                    generation=(RELEASE, 4242, provider_report.process_started_at_unix),
                    declared_sequence=1,
                    now=now,
                )
            assert cn_exc.value.code == "provider_storage_authority_missing"
    finally:
        await engine.dispose()


def test_direct_https_transfer_token_issue_and_verify() -> None:
    content_hash = "sha256:" + "d" * 64
    token = issue_transfer_token(
        "provider-node-secret",
        provider_id="vps-jp-01",
        consumer_id="fs-cn-synology-sa6400",
        content_hash=content_hash,
        plan_id="plan-direct-1",
        overlay_provider="direct_https",
        provider_peer_id="vps-jp-01",
        consumer_peer_id="fs-cn-synology-sa6400",
        now=1000,
        expires_at=1060,
        range_start=0,
        range_length=4096,
    )
    claims = verify_transfer_token(
        token,
        "provider-node-secret",
        provider_id="vps-jp-01",
        consumer_id="fs-cn-synology-sa6400",
        content_hash=content_hash,
        plan_id="plan-direct-1",
        overlay_provider="direct_https",
        provider_peer_id="vps-jp-01",
        consumer_peer_id="fs-cn-synology-sa6400",
        now=1020,
    )
    assert claims["overlay_provider"] == "direct_https"
    assert claims["provider_peer_id"] == "vps-jp-01"
    assert claims["consumer_peer_id"] == "fs-cn-synology-sa6400"

    # Mismatched direct_https peer_id must fail closed
    with pytest.raises(ValueError, match="direct_https provider_peer_id"):
        issue_transfer_token(
            "provider-node-secret",
            provider_id="vps-jp-01",
            consumer_id="fs-cn-synology-sa6400",
            content_hash=content_hash,
            plan_id="plan-direct-1",
            overlay_provider="direct_https",
            provider_peer_id="other-provider",
            consumer_peer_id="fs-cn-synology-sa6400",
            now=1000,
            expires_at=1060,
            range_start=0,
            range_length=4096,
        )

    # Headscale still strictly rejects non-numeric peer IDs
    with pytest.raises(ValueError, match="canonical Headscale peer ID"):
        issue_transfer_token(
            "provider-node-secret",
            provider_id="vps-jp-01",
            consumer_id="fs-cn-synology-sa6400",
            content_hash=content_hash,
            plan_id="plan-direct-1",
            overlay_provider="headscale",
            provider_peer_id="vps-jp-01",
            consumer_peer_id="202",
            now=1000,
            expires_at=1060,
            range_start=0,
            range_length=4096,
        )

    with pytest.raises(InvalidTransferToken):
        verify_transfer_token(
            token,
            "provider-node-secret",
            provider_id="vps-jp-01",
            consumer_id="wrong-consumer",
            content_hash=content_hash,
            plan_id="plan-direct-1",
            now=1020,
        )


@pytest.mark.asyncio
async def test_direct_https_endpoint_candidates_are_strictly_https_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = TransferService.__new__(TransferService)
    service.network_repo = SimpleNamespace(identities=AsyncMock(return_value=[]))
    content_hash = "sha256:" + "e" * 64
    inventory = SimpleNamespace(
        metadata_json=json.dumps(
            {
                "endpoint_candidates": [
                    f"http://203.0.113.10:18080/agent/files/{content_hash}",
                    f"http://100.64.0.10:18080/agent/files/{content_hash}",
                    f"http://127.0.0.1:18080/agent/files/{content_hash}",
                    f"https://127.0.0.1:8443/agent/files/{content_hash}",
                    f"https://jp-edge.example.net/agent/files/{content_hash}",
                ]
            }
        ),
        endpoint_hint=f"https://jp-edge.example.net/agent/files/{content_hash}",
    )
    node = SimpleNamespace(node_id="vps-jp-01", ip_address="203.0.113.10")

    # Fail closed by default
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", False)
    with pytest.raises(TransferAuthorizationError):
        await service._provider_endpoint_candidates(
            inventory,
            node,
            content_hash,
            consumer_id="fs-cn-synology-sa6400",
        )

    # Opt-in direct_https builds strictly HTTPS remote candidates only
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    candidates = await service._provider_endpoint_candidates(
        inventory,
        node,
        content_hash,
        consumer_id="fs-cn-synology-sa6400",
    )
    assert len(candidates) == 1
    assert candidates[0] == {
        "url": f"https://jp-edge.example.net/agent/files/{content_hash}",
        "path_type": "advertised",
        "transport_security": "tls",
        "overlay_provider": "direct_https",
        "expected_provider_peer_id": "vps-jp-01",
        "expected_consumer_peer_id": "fs-cn-synology-sa6400",
    }

    # Consumer candidate parser accepts direct_https on HTTPS and rejects it on HTTP
    parsed = _endpoint_candidate(
        candidates[0],
        provider_id="vps-jp-01",
        candidate_index=0,
        allow_loopback=False,
    )
    assert parsed.transport_mode == "https"
    assert parsed.overlay_provider == "direct_https"
    assert parsed.expected_provider_peer_id == "vps-jp-01"
    assert parsed.expected_consumer_peer_id == "fs-cn-synology-sa6400"

    with pytest.raises(ValueError, match="overlay_provider"):
        _endpoint_candidate(
            {
                "url": f"http://100.64.0.10:18080/agent/files/{content_hash}",
                "transport_mode": "tailscale_localapi",
                "overlay_provider": "direct_https",
                "expected_provider_peer_id": "vps-jp-01",
                "expected_consumer_peer_id": "fs-cn-synology-sa6400",
                "expected_address": "100.64.0.10",
            },
            provider_id="vps-jp-01",
            candidate_index=0,
            allow_loopback=False,
        )


def test_direct_https_provider_server_and_consumer_downloader_e2e_with_custom_ca(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    data = b"direct-https-overseas-vps-payload-" * 256
    source_dir = tmp_path / "shared"
    source_dir.mkdir()
    (source_dir / "archive.bin").write_bytes(data)
    catalog = FileCatalog(source_dir)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    # Fail-closed check: require_localapi_identity=False is forbidden for overlay mode
    with pytest.raises(ValueError, match="token_tls_gateway"):
        build_handler(
            catalog,
            node_id="vps-jp-01",
            node_token="provider-node-secret",
            transport_mode=TRANSPORT_MODE_OVERLAY,
            require_localapi_identity=False,
        )

    # Start loopback token_tls_gateway provider WITHOUT LocalAPI, wrapped in TLS
    hostname = "jp-edge.example.test"
    ca_path, key_path = _tls_cert(tmp_path, hostname)
    handler = build_handler(
        catalog,
        node_id="vps-jp-01",
        node_token="provider-node-secret",
        transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
        require_localapi_identity=False,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ssl_ctx.load_cert_chain(ca_path, key_path)
    server.socket = ssl_ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    token = issue_transfer_token(
        "provider-node-secret",
        provider_id="vps-jp-01",
        consumer_id="fs-cn-synology-sa6400",
        content_hash=content_hash,
        plan_id="plan-e2e-direct",
        overlay_provider="direct_https",
        provider_peer_id="vps-jp-01",
        consumer_peer_id="fs-cn-synology-sa6400",
        ttl_seconds=60,
        range_start=0,
        range_length=len(data),
    )

    chunk_size = 2048
    chunks = []
    for ordinal, offset in enumerate(range(0, len(data), chunk_size)):
        piece = data[offset : offset + chunk_size]
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": len(piece),
                "provider_id": "vps-jp-01",
                "alternate_provider_ids": [],
                "sha256": hashlib.sha256(piece).hexdigest(),
            }
        )

    endpoint_url = f"https://{hostname}:{server.server_address[1]}/agent/files/{content_hash}"
    plan = {
        "plan_id": "plan-e2e-direct",
        "consumer_id": "fs-cn-synology-sa6400",
        "content_hash": content_hash,
        "strategy": "single_provider_range",
        "selected_providers_json": json.dumps(
            [
                {
                    "provider_id": "vps-jp-01",
                    "endpoint": endpoint_url,
                    "endpoint_candidates": [
                        {
                            "url": endpoint_url,
                            "path_type": "advertised",
                            "transport_security": "tls",
                            "overlay_provider": "direct_https",
                            "expected_provider_peer_id": "vps-jp-01",
                            "expected_consumer_peer_id": "fs-cn-synology-sa6400",
                        }
                    ],
                }
            ]
        ),
        "chunks_json": json.dumps(chunks),
        "auth_tokens_json": json.dumps({"vps-jp-01": {"token": token}}),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": 2,
    }

    original_getaddrinfo = socket.getaddrinfo

    def local_dns(host, port, *args, **kwargs):
        if host == hostname:
            host = "127.0.0.1"
        return original_getaddrinfo(host, port, *args, **kwargs)

    try:
        output_dir = tmp_path / "downloads"
        with (
            patch("socket.getaddrinfo", side_effect=local_dns),
            patch(
                "app.agent.consumer_downloader.TailscaleLocalAPI",
                side_effect=AssertionError("LocalAPI must not be touched for direct_https"),
            ),
        ):
            parsed_providers = _providers(plan)
            validated, evidence = _validated_endpoint_candidates(
                plan,
                parsed_providers,
                probe_chunk=None,
                total_bytes=len(data),
                expected_length=len(data),
                range_required=False,
                token_resolver=None,
                continue_callback=None,
                timeout=5,
                ca_file=str(ca_path),
            )
            assert validated["vps-jp-01"].endpoint_candidates
            assert evidence[0]["result"] == "validated"
            assert evidence[0]["overlay_provider"] == "direct_https"

            # Verify live HTTPS Range GET using VPSAGG_DATA_CA_FILE env var too
            candidate = validated["vps-jp-01"].endpoint_candidates[0]
            with patch.dict(os.environ, {"VPSAGG_DATA_CA_FILE": str(ca_path)}):
                with _open_candidate_request(
                    candidate,
                    method="GET",
                    headers={
                        "Accept-Encoding": "identity",
                        "X-VPSAgg-Plan-ID": "plan-e2e-direct",
                        "X-VPSAgg-Consumer-ID": "fs-cn-synology-sa6400",
                        "Range": "bytes=0-2047",
                    },
                    token=token,
                    timeout=5,
                ) as resp:
                    assert resp.status == 206
                    assert resp.read() == data[:2048]

            if hasattr(os, "fchmod") and hasattr(os, "pwrite"):
                result = download_from_plan(plan, output_dir, timeout=5, ca_file=str(ca_path))
                assert result["success"] is True
                assert result["actual_hash"] == content_hash
                assert Path(result["output_path"]).read_bytes() == data
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_headscale_bound_token_tls_gateway_also_accepts_direct_https_consumer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An existing Headscale-bound token_tls_gateway VPS can serve a Headscale-less NAS."""
    monkeypatch.setenv("VPSAGG_AGENT_QUIET", "1")
    payload = b"mixed-mode-gateway-bytes"
    (tmp_path / "item.bin").write_bytes(payload)
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    localapi = SimpleNamespace(
        status=Mock(
            return_value=TailscaleLocalStatus(
                backend_state="Running",
                self_peer_id="101",
                addresses=("100.96.0.6",),
            )
        )
    )
    handler = build_handler(
        catalog,
        node_id="vps-hk-01",
        node_token="hk-secret",
        expected_self_peer_id="101",
        localapi_client=localapi,  # type: ignore[arg-type]
        transport_mode=TRANSPORT_MODE_TOKEN_TLS_GATEWAY,
        require_localapi_identity=True,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        token = issue_transfer_token(
            "hk-secret",
            provider_id="vps-hk-01",
            consumer_id="fs-cn-synology-sa6400",
            content_hash=content_hash,
            plan_id="plan-mixed",
            overlay_provider="direct_https",
            provider_peer_id="vps-hk-01",
            consumer_peer_id="fs-cn-synology-sa6400",
            ttl_seconds=60,
            range_start=0,
            range_length=len(payload),
        )
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}",
            headers={
                "Authorization": f"Bearer {token}",
                "X-VPSAgg-Plan-ID": "plan-mixed",
                "X-VPSAgg-Consumer-ID": "fs-cn-synology-sa6400",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == payload
        # Still verified its own Headscale LocalAPI status on startup + request!
        assert localapi.status.call_count == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_agent_data_plane_config_supports_direct_https_provider_and_ca_files(
    tmp_path: Path,
) -> None:
    dp = _load_agent_data_plane_module()
    env = {
        "VPSAGG_CONTROL_URL": "https://control.example.net/api",
        "VPSAGG_NODE_ID": "vps-jp-01",
        "VPSAGG_NODE_TOKEN": "node-secret-value-012345",
        "VPSAGG_DATA_PLANE_MODES": "provider",
        "VPSAGG_OVERLAY_HOST": "127.0.0.1",
        "VPSAGG_TRANSPORT_MODE": "token_tls_gateway",
        "VPSAGG_REQUIRE_LOCALAPI_IDENTITY": "false",
        "VPSAGG_PROVIDER_ENDPOINT": "https://jp-edge.example.net",
        "VPSAGG_RELEASE_SHA256": RELEASE,
        "VPSAGG_CONTROL_CA_FILE": "/etc/ssl/control-ca.pem",
        "VPSAGG_DATA_CA_FILE": "/etc/ssl/data-ca.pem",
    }
    with patch.dict(os.environ, env, clear=True):
        config = dp.DataPlaneConfig.load()
    assert config.provider_transport_mode == "token_tls_gateway"
    assert config.require_localapi_identity is False
    assert config.expected_self_peer_id is None
    assert config.tailscale_socket is None
    assert config.control_ca_file == "/etc/ssl/control-ca.pem"
    assert config.data_ca_file == "/etc/ssl/data-ca.pem"

    # Runtime passes require_localapi_identity=False to serve() without touching LocalAPI
    runtime = dp.DataPlaneRuntime(
        dp.DataPlaneConfig(
            control_url=config.control_url,
            node_id=config.node_id,
            node_token=config.node_token,
            modes=frozenset({"provider"}),
            overlay_host="127.0.0.1",
            provider_port=18080,
            provider_root=tmp_path / "shared",
            download_root=tmp_path / "downloads",
            state_root=tmp_path / "state",
            inventory_interval=60,
            consumer_interval=15,
            provider_timeout=60,
            release_digest=RELEASE,
            require_localapi_identity=False,
            provider_transport_mode="token_tls_gateway",
            provider_endpoint_base="https://jp-edge.example.net",
            control_ca_file="/etc/ssl/control-ca.pem",
            data_ca_file="/etc/ssl/data-ca.pem",
        )
    )
    fake_server = SimpleNamespace(serve_forever=lambda: None)
    with (
        patch.object(dp, "serve", return_value=fake_server) as mock_serve,
        patch.object(dp, "TailscaleLocalAPI") as mock_localapi,
        patch.object(runtime, "_thread"),
    ):
        runtime.start()
    mock_localapi.assert_not_called()
    mock_serve.assert_called_once_with(
        tmp_path / "shared",
        host="127.0.0.1",
        port=18080,
        node_id="vps-jp-01",
        node_token="node-secret-value-012345",
        expected_self_peer_id=None,
        transport_mode="token_tls_gateway",
        require_localapi_identity=False,
    )


@pytest.mark.asyncio
async def test_direct_https_multi_provider_plan_claim_and_concurrency_gt_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    monkeypatch.setattr(settings.transfer, "primary_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "fallback_provider_ids", "")
    monkeypatch.setattr(settings.transfer, "require_configured_primary", False)

    manager = NodeCredentialManager(key="test-node-hmac-secret-key-0123456789")
    now = datetime.utcnow().replace(microsecond=0)
    content_hash = "sha256:" + "9" * 64
    file_size = 128 * 1024 * 1024

    try:
        async with factory() as session:
            jp_mat = manager.derive("vps-jp-01", 1)
            sg_mat = manager.derive("vps-sg-01", 1)
            nas_mat = manager.derive("fs-cn-synology-sa6400", 1)
            session.add_all(
                [
                    NodeORM(
                        node_id="vps-jp-01",
                        name="JP Edge",
                        ip_address="203.0.113.11",
                        region="JP",
                        role="data",
                        status=NodeStatus.HEALTHY,
                        free_bandwidth_mbps=500.0,
                        access_token_hash=jp_mat.token_hash,
                        access_token_prefix=jp_mat.token_prefix,
                        access_token_version=jp_mat.version,
                    ),
                    NodeORM(
                        node_id="vps-sg-01",
                        name="SG Edge",
                        ip_address="203.0.113.12",
                        region="SG",
                        role="data",
                        status=NodeStatus.HEALTHY,
                        free_bandwidth_mbps=500.0,
                        access_token_hash=sg_mat.token_hash,
                        access_token_prefix=sg_mat.token_prefix,
                        access_token_version=sg_mat.version,
                    ),
                    NodeORM(
                        node_id="fs-cn-synology-sa6400",
                        name="SA6400",
                        ip_address="192.168.1.20",
                        region="CN",
                        role="consumer",
                        status=NodeStatus.HEALTHY,
                        access_token_hash=nas_mat.token_hash,
                        access_token_prefix=nas_mat.token_prefix,
                        access_token_version=nas_mat.version,
                    ),
                    ResourcePoolORM(
                        pool_id="pool-overseas",
                        name="Overseas Egress",
                        pool_type="egress",
                        enabled=True,
                        scheduling_weight=100,
                    ),
                    ResourcePoolMemberORM(
                        pool_id="pool-overseas",
                        node_id="vps-jp-01",
                        enabled=True,
                        allocation_ratio=1.0,
                        priority=0,
                    ),
                    ResourcePoolMemberORM(
                        pool_id="pool-overseas",
                        node_id="vps-sg-01",
                        enabled=True,
                        allocation_ratio=1.0,
                        priority=0,
                    ),
                    FileManifestORM(
                        content_hash=content_hash,
                        size_bytes=file_size,
                        file_name="archive-128m.bin",
                        created_by="vps-jp-01",
                        owner_principal="node:vps-jp-01",
                        trust_domain="default",
                        allowed_principals_json='["node:fs-cn-synology-sa6400"]',
                        required_posture_json="{}",
                    ),
                ]
            )
            await session.flush()

            dp_service = DataPlaneStatusService(DataPlaneStatusRepository(session))
            consumer_rep = NodeDataPlaneStatusReport(
                **_status_payload(now, sequence=1, modes=["consumer"], consumer_status="healthy")
            )
            await dp_service.receive("fs-cn-synology-sa6400", consumer_rep, now=now)

            provider_rep = NodeDataPlaneStatusReport(
                **_status_payload(
                    now,
                    sequence=1,
                    modes=["provider"],
                    provider_status="healthy",
                    consumer_status="disabled",
                )
            )
            for pid, host in (
                ("vps-jp-01", "jp-edge.example.net"),
                ("vps-sg-01", "sg-edge.example.net"),
            ):
                await dp_service.receive(pid, provider_rep, now=now)
                await dp_service.verify_provider_inventory(
                    pid,
                    generation=(RELEASE, 4242, provider_rep.process_started_at_unix),
                    declared_sequence=1,
                    now=now,
                )
                session.add(
                    ProviderInventoryORM(
                        inventory_id=f"inv-{pid}",
                        provider_id=pid,
                        content_hash=content_hash,
                        protocols="http_range",
                        endpoint_hint=f"https://{host}/agent/files/{content_hash}",
                        status="available",
                        declared_sequence=1,
                        declared_release_sha256=RELEASE,
                        declared_process_id=4242,
                        declared_process_started_at_unix=provider_rep.process_started_at_unix,
                    )
                )
            await session.commit()

            transfer_service = TransferService(
                TransferRequestRepository(session),
                DownloadPlanRepository(session),
                TransferReportRepository(session),
                FileManifestRepository(session),
                ProviderInventoryRepository(session),
                NodeRepository(session),
                ProviderReputationRepository(session),
                node_credential_manager=manager,
                data_plane_status_service=dp_service,
            )
            req = await transfer_service.create_request(
                TransferRequestCreate(
                    consumer_id="fs-cn-synology-sa6400",
                    content_hash=content_hash,
                ),
                auto_plan=False,
            )
            plan = await transfer_service.create_download_plan(req.request_id)
            assert plan.strategy == "multi_provider_range"
            assert plan.parallelism == 8

            selected = json.loads(plan.selected_providers_json)
            assert {item["provider_id"] for item in selected} == {"vps-jp-01", "vps-sg-01"}
            for item in selected:
                assert item["endpoint"].startswith("https://")
                assert item["endpoint_candidates"][0]["overlay_provider"] == "direct_https"
                assert item["endpoint_candidates"][0]["expected_provider_peer_id"] == item["provider_id"]
                assert item["endpoint_candidates"][0]["expected_consumer_peer_id"] == "fs-cn-synology-sa6400"

            claimed = await transfer_service.claim_plan(
                plan.plan_id,
                worker_id="fs-cn-synology-sa6400:system",
                lease_seconds=60,
            )
            tokens = json.loads(claimed.auth_tokens_json or "{}")
            for pid, mat in (("vps-jp-01", jp_mat), ("vps-sg-01", sg_mat)):
                claims = verify_transfer_token(
                    tokens[pid]["token"],
                    mat.token,
                    provider_id=pid,
                    consumer_id="fs-cn-synology-sa6400",
                    content_hash=content_hash,
                    plan_id=plan.plan_id,
                    overlay_provider="direct_https",
                    provider_peer_id=pid,
                    consumer_peer_id="fs-cn-synology-sa6400",
                )
                assert claims["overlay_provider"] == "direct_https"
    finally:
        await engine.dispose()

