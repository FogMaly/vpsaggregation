"""End-to-end contracts for the encrypted transfer data plane."""
from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import os
import socket
import ssl
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401 -- register every ORM table with Base
from app.agent.consumer_downloader import download_from_plan, report_payload
from app.agent.provider_server import FileCatalog, build_handler
from app.agent.transfer_auth import issue_transfer_token, verify_transfer_token
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import NetworkIdentityORM
from app.models.node import NodeORM
from app.models.transfer import DownloadPlanORM
from app.repositories.enterprise_access_repo import EnterpriseAccessRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.repositories.transfer_repo import DownloadPlanRepository
from app.services.enterprise_access_service import EnterpriseAccessService
from app.services.file_access_service import (
    AuthoritativeManifestAccessService,
    TransferAuthorizationError,
)
from app.services.transfer_service import TransferService


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _tls_material(root: Path, hostname: str) -> tuple[Path, Path]:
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
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate_path = root / "provider-ca.pem"
    private_key_path = root / "provider-key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private_key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return certificate_path, private_key_path


def _start_tls_server(
    handler: type[BaseHTTPRequestHandler],
    certificate_path: Path,
    private_key_path: Path,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate_path, private_key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _range(value: str | None, size: int) -> tuple[int, int, bool]:
    if not value:
        return 0, size - 1, False
    start_raw, end_raw = value.removeprefix("bytes=").split("-", 1)
    return int(start_raw), int(end_raw), True


def _corrupting_handler(
    data: bytes,
    token: str,
    records: list[dict[str, object]],
) -> type[BaseHTTPRequestHandler]:
    class CorruptingHandler(BaseHTTPRequestHandler):
        def _authorized(self) -> bool:
            if self.headers.get("Authorization") == f"Bearer {token}":
                return True
            self.send_error(HTTPStatus.UNAUTHORIZED)
            return False

        def _record(self, method: str) -> None:
            records.append(
                {
                    "method": method,
                    "range": self.headers.get("Range"),
                    "tls": isinstance(self.connection, ssl.SSLSocket),
                    "plan_id": self.headers.get("X-VPSAgg-Plan-ID"),
                    "consumer_id": self.headers.get("X-VPSAgg-Consumer-ID"),
                }
            )

        def do_HEAD(self) -> None:
            self._record("HEAD")
            if not self._authorized():
                return
            start, end, partial = _range(self.headers.get("Range"), len(data))
            self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
            self.send_header("Content-Length", str(end - start + 1))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()

        def do_GET(self) -> None:
            self._record("GET")
            if not self._authorized():
                return
            start, end, partial = _range(self.headers.get("Range"), len(data))
            expected = data[start : end + 1]
            corrupted = bytes(value ^ 0xFF for value in expected)
            self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
            self.send_header("Content-Length", str(len(corrupted)))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()
            self.wfile.write(corrupted)

        def log_message(self, fmt: str, *args) -> None:
            return

    return CorruptingHandler


def _recording_provider_handler(
    catalog: FileCatalog,
    token: str,
    records: list[dict[str, object]],
) -> type[BaseHTTPRequestHandler]:
    provider_handler = build_handler(catalog, token=token)

    class RecordingProviderHandler(provider_handler):
        def _record(self, method: str) -> None:
            records.append(
                {
                    "method": method,
                    "range": self.headers.get("Range"),
                    "tls": isinstance(self.connection, ssl.SSLSocket),
                    "plan_id": self.headers.get("X-VPSAgg-Plan-ID"),
                    "consumer_id": self.headers.get("X-VPSAgg-Consumer-ID"),
                }
            )

        def do_HEAD(self) -> None:
            self._record("HEAD")
            super().do_HEAD()

        def do_GET(self) -> None:
            self._record("GET")
            super().do_GET()

    return RecordingProviderHandler


def _chunked_plan(data: bytes, bad_url: str, good_url: str, token: str) -> dict:
    chunk_size = 1024
    chunks = []
    for ordinal, offset in enumerate(range(0, len(data), chunk_size)):
        payload = data[offset : offset + chunk_size]
        chunks.append(
            {
                "chunk_id": f"chunk-{ordinal}",
                "ordinal": ordinal,
                "offset": offset,
                "length": len(payload),
                "provider_id": "provider-tls",
                "alternate_provider_ids": [],
                "sha256": _sha256(payload),
            }
        )
    return {
        "plan_id": "plan-tls-e2e",
        "consumer_id": "consumer-tls",
        "content_hash": f"sha256:{_sha256(data)}",
        "strategy": "single_provider_range",
        "selected_providers_json": json.dumps(
            [
                {
                    "provider_id": "provider-tls",
                    "endpoint": bad_url,
                    "endpoint_candidates": [
                        {"url": bad_url, "path_type": "relay"},
                        {"url": good_url, "path_type": "overlay"},
                    ],
                }
            ]
        ),
        "chunks_json": json.dumps(chunks),
        "auth_tokens_json": json.dumps({"provider-tls": {"token": token}}),
        "total_bytes": len(data),
        "requested_offset": 0,
        "requested_length": len(data),
        "parallelism": 2,
    }


def test_tls_range_hash_and_endpoint_failover_e2e(tmp_path: Path) -> None:
    data = bytes(range(256)) * 24
    source = tmp_path / "provider-data"
    source.mkdir()
    (source / "payload.bin").write_bytes(data)
    catalog = FileCatalog(source)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]
    token = "tls-static-test-token"
    hostname = "provider.example"
    certificate_path, private_key_path = _tls_material(tmp_path, hostname)
    bad_records: list[dict[str, object]] = []
    good_records: list[dict[str, object]] = []
    bad_server, bad_thread = _start_tls_server(
        _corrupting_handler(data, token, bad_records),
        certificate_path,
        private_key_path,
    )
    good_server, good_thread = _start_tls_server(
        _recording_provider_handler(catalog, token, good_records),
        certificate_path,
        private_key_path,
    )
    bad_url = (
        f"https://{hostname}:{bad_server.server_address[1]}"
        f"/agent/files/{content_hash}"
    )
    good_url = (
        f"https://{hostname}:{good_server.server_address[1]}"
        f"/agent/files/{content_hash}"
    )
    plan = _chunked_plan(data, bad_url, good_url, token)
    original_getaddrinfo = socket.getaddrinfo

    def local_dns(host, port, *args, **kwargs):
        if host == hostname:
            host = "127.0.0.1"
        return original_getaddrinfo(host, port, *args, **kwargs)

    try:
        output_dir = tmp_path / "downloads"
        with (
            patch("socket.getaddrinfo", side_effect=local_dns),
            patch.dict(os.environ, {"SSL_CERT_FILE": str(certificate_path)}),
        ):
            result = download_from_plan(plan, output_dir, timeout=5)
    finally:
        _stop_server(bad_server, bad_thread)
        _stop_server(good_server, good_thread)

    assert Path(result["output_path"]).read_bytes() == data
    assert result["actual_hash"] == plan["content_hash"]
    assert result["full_hash_verified"] is True
    assert result["verified_chunk_count"] == result["chunk_count"]
    assert result["bytes_transferred"] == len(data)
    assert {item["result"] for item in result["endpoint_evidence"]} == {"validated"}
    assert {item["transport_security"] for item in result["endpoint_evidence"]} == {"tls"}
    assert all(item["candidate_index"] == 1 for item in result["endpoints_used"].values())
    assert result["endpoint_failovers"]
    assert all(item["candidate_index"] == 0 for item in result["endpoint_failovers"])
    assert {record["method"] for record in bad_records} == {"HEAD", "GET"}
    assert {record["method"] for record in good_records} == {"HEAD", "GET"}
    assert all(record["tls"] is True for record in [*bad_records, *good_records])
    assert all(record["range"] for record in [*bad_records, *good_records])
    assert all(record["plan_id"] == plan["plan_id"] for record in [*bad_records, *good_records])
    assert all(
        record["consumer_id"] == plan["consumer_id"]
        for record in [*bad_records, *good_records]
    )
    metadata = json.loads(report_payload(result)["metadata_json"])
    assert metadata["verification"] == "full_hash"
    assert metadata["endpoint_failovers"] == result["endpoint_failovers"]


@pytest.mark.asyncio
async def test_identity_revoke_blocks_claim_renewal_before_token_refresh() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.utcnow().replace(microsecond=0)
    content_hash = "sha256:" + "9" * 64
    try:
        async with session_factory() as session:
            session.add_all(
                [
                    NodeORM(
                        node_id="consumer-a",
                        name="consumer",
                        ip_address="192.0.2.10",
                        region="test",
                        status=NodeStatus.HEALTHY,
                    ),
                    NodeORM(
                        node_id="provider-a",
                        name="provider",
                        ip_address="192.0.2.11",
                        region="test",
                        status=NodeStatus.HEALTHY,
                    ),
                    NetworkIdentityORM(
                        identity_id="identity-consumer",
                        node_id="consumer-a",
                        provider="headscale",
                        provider_node_id="202",
                        state="bound",
                        addresses_json='["100.64.0.10"]',
                        metadata_json=(
                            '{"trust_domain":"default",'
                            '"trust_domain_source":"control_plane"}'
                        ),
                        bound_at=now,
                        last_seen_at=now,
                    ),
                    NetworkIdentityORM(
                        identity_id="identity-provider",
                        node_id="provider-a",
                        provider="headscale",
                        provider_node_id="101",
                        state="bound",
                        addresses_json='["100.64.0.11"]',
                        metadata_json=(
                            '{"trust_domain":"default",'
                            '"trust_domain_source":"control_plane"}'
                        ),
                        bound_at=now,
                        last_seen_at=now,
                    ),
                    DownloadPlanORM(
                        plan_id="plan-revoke-e2e",
                        request_id="request-revoke-e2e",
                        consumer_id="consumer-a",
                        content_hash=content_hash,
                        selected_providers_json=json.dumps(
                            [
                                {
                                    "provider_id": "provider-a",
                                    "endpoint": (
                                        "http://100.64.0.11:18080/agent/files/"
                                        f"{content_hash}"
                                    ),
                                    "endpoint_candidates": [
                                        {
                                            "url": (
                                                "http://100.64.0.11:18080/agent/files/"
                                                f"{content_hash}"
                                            ),
                                            "path_type": "overlay",
                                            "transport_mode": "tailscale_localapi",
                                            "overlay_provider": "headscale",
                                            "expected_provider_peer_id": "101",
                                            "expected_consumer_peer_id": "202",
                                            "expected_address": "100.64.0.11",
                                            "transport_security": "wireguard",
                                        }
                                    ],
                                }
                            ]
                        ),
                        chunks_json="[]",
                        auth_tokens_json="{}",
                        total_bytes=32,
                        requested_length=32,
                        status="active",
                        max_attempts=3,
                        expires_at=now + timedelta(minutes=10),
                    ),
                ]
            )
            await session.commit()

            manifest = SimpleNamespace(
                content_hash=content_hash,
                owner_principal="node:consumer-a",
                trust_domain="default",
                allowed_principals_json="[]",
                required_posture_json="{}",
            )
            node_repo = NodeRepository(session)
            service = object.__new__(TransferService)
            service.plan_repo = DownloadPlanRepository(session)
            service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
            service.node_repo = node_repo
            service.manifest_repo = SimpleNamespace(
                get_by_content_hash=AsyncMock(return_value=manifest)
            )
            service.manifest_access_authorizer = AuthoritativeManifestAccessService(
                EnterpriseAccessService(
                    EnterpriseAccessRepository(session),
                    NetworkRepository(session),
                    node_repo,
                )
            )
            service.network_repo = NetworkRepository(session)
            credential_recovery = Mock(return_value="provider-secret")
            service.node_credential_manager = SimpleNamespace(recover=credential_recovery)

            claimed = await service.claim_plan(
                "plan-revoke-e2e",
                worker_id="worker-a",
                lease_seconds=60,
            )
            await session.commit()
            token_entry = json.loads(claimed.auth_tokens_json)["provider-a"]
            claims = verify_transfer_token(
                token_entry["token"],
                "provider-secret",
                provider_id="provider-a",
                consumer_id="consumer-a",
                content_hash=content_hash,
                plan_id="plan-revoke-e2e",
                overlay_provider="headscale",
                provider_peer_id="101",
                consumer_peer_id="202",
            )
            assert 0 < claims["exp"] - int(datetime.now(timezone.utc).timestamp()) <= 60
            assert credential_recovery.call_count == 1
            before_revoke_tokens = claimed.auth_tokens_json

            identity = (
                await session.execute(
                    select(NetworkIdentityORM).where(
                        NetworkIdentityORM.identity_id == "identity-consumer"
                    )
                )
            ).scalar_one()
            identity.state = "revoked"
            identity.revoked_at = datetime.utcnow()
            await session.commit()

            with pytest.raises(TransferAuthorizationError):
                await service.claim_plan(
                    "plan-revoke-e2e",
                    worker_id="worker-a",
                    lease_seconds=60,
                )
            assert credential_recovery.call_count == 1
            persisted = await service.plan_repo.get_by_plan_id("plan-revoke-e2e")
            assert persisted is not None
            assert persisted.auth_tokens_json == before_revoke_tokens
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_revoke_is_rechecked_under_claim_lock_before_minting() -> None:
    plan = SimpleNamespace(
        plan_id="plan-concurrent-revoke",
        request_id="request-concurrent-revoke",
        consumer_id="consumer-a",
        content_hash="sha256:" + "8" * 64,
        selected_providers_json='[{"provider_id":"provider-a"}]',
        expires_at=datetime.utcnow() + timedelta(minutes=5),
        status="active",
    )
    manifest = SimpleNamespace(
        content_hash=plan.content_hash,
        owner_principal="node:consumer-a",
        trust_domain="default",
        allowed_principals_json="[]",
        required_posture_json="{}",
    )
    authorization_started = asyncio.Event()
    allow_authorization_to_finish = asyncio.Event()
    events: list[str] = []

    class ConcurrentEnterpriseAccess:
        revoked = False

        async def authoritative_file_principals_and_posture(
            self,
            node_id: str,
            *,
            trust_domain: str,
            now: datetime,
            for_update: bool = False,
        ):
            assert for_update is True
            events.append(f"identity-lock:{node_id}")
            if node_id == "consumer-a":
                authorization_started.set()
                await allow_authorization_to_finish.wait()
            if self.revoked and node_id == "consumer-a":
                return set(), {}, None
            return {f"node:{node_id}"}, {}, trust_domain

        @staticmethod
        def posture_matches(required, actual) -> bool:
            return True

    enterprise = ConcurrentEnterpriseAccess()

    async def locked_plan(_plan_id: str):
        events.append("plan-lock")
        return plan

    plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(side_effect=locked_plan),
        get_by_plan_id=AsyncMock(),
        claim=AsyncMock(),
    )
    service = object.__new__(TransferService)
    service.plan_repo = plan_repo
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.manifest_access_authorizer = AuthoritativeManifestAccessService(enterprise)
    service.node_repo = SimpleNamespace(get_by_node_id=AsyncMock())
    service.node_credential_manager = SimpleNamespace(recover=Mock())

    claim = asyncio.create_task(
        service.claim_plan(plan.plan_id, worker_id="worker-a", lease_seconds=60)
    )
    await asyncio.wait_for(authorization_started.wait(), timeout=2)
    enterprise.revoked = True
    allow_authorization_to_finish.set()
    with pytest.raises(TransferAuthorizationError):
        await claim

    assert events[:2] == ["plan-lock", "identity-lock:consumer-a"]
    plan_repo.get_by_plan_id.assert_not_awaited()
    plan_repo.claim.assert_not_awaited()
    service.node_credential_manager.recover.assert_not_called()


def test_provider_terminates_dynamic_stream_when_token_expires(tmp_path: Path) -> None:
    data = b"x" * (128 * 1024)
    (tmp_path / "payload.bin").write_bytes(data)
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]
    token = issue_transfer_token(
        "node-secret",
        provider_id="provider-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        plan_id="plan-expiry",
        overlay_provider="headscale",
        provider_peer_id="101",
        consumer_peer_id="202",
        now=100,
        expires_at=102,
        range_start=0,
        range_length=len(data),
    )
    localapi = SimpleNamespace(
        status=Mock(
            return_value=SimpleNamespace(
                backend_state="Running",
                self_peer_id="101",
                addresses=("127.0.0.1",),
            )
        ),
        whois=Mock(
            return_value=SimpleNamespace(
                peer_id="202",
                address="127.0.0.1",
            )
        ),
    )
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        build_handler(
            catalog,
            node_id="provider-a",
            node_token="node-secret",
            expected_self_peer_id="101",
            localapi_client=localapi,
        ),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = (
        f"http://127.0.0.1:{server.server_address[1]}"
        f"/agent/files/{content_hash}"
    )
    request = urllib.request.Request(
        endpoint,
        headers={
            "Authorization": f"Bearer {token}",
            "X-VPSAgg-Plan-ID": "plan-expiry",
            "X-VPSAgg-Consumer-ID": "consumer-a",
            "Range": f"bytes=0-{len(data) - 1}",
        },
    )
    try:
        # Token verification sees t=101, then the streaming loop observes
        # t=102 and closes before sending a capability past its expiry.
        with (
            patch("app.agent.transfer_auth._timestamp", return_value=101),
            patch("app.agent.provider_server.time.time", return_value=102),
        ):
            with urllib.request.urlopen(request, timeout=5) as response:
                try:
                    body = response.read()
                except http.client.IncompleteRead as exc:
                    body = exc.partial
                assert response.status == HTTPStatus.PARTIAL_CONTENT
    finally:
        _stop_server(server, thread)
    assert len(body) < len(data)
