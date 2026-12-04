"""Regression tests for platform split D4/D6/D12 requirements."""
from __future__ import annotations

import hashlib
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import create_app
from app.api.routes.install import INSTALL_SCRIPT, PROVIDER_INSTALL_SCRIPT
from app.core.config import settings
from app.core.db import Base, get_db
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.models.node import NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM

REPO_ROOT = Path(__file__).resolve().parents[3]


def _generate_test_ca(tmp_path: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FogNAS Test Provider CA")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    ca_cert_path = tmp_path / "ca.crt"
    ca_key_path = tmp_path / "ca.key"
    ca_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ca_key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_cert_path, ca_key_path


def _generate_csr(cn: str) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode("utf-8")


@pytest.mark.asyncio
async def test_d12_self_provider_certificate_route_order_regression(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """D12 bug (b): POST /api/nodes/self/provider-certificate MUST reach data_plane (200), not nodes admin (401)."""
    ca_cert, ca_key = _generate_test_ca(tmp_path)
    monkeypatch.setattr(
        settings.node_credential,
        "hmac_key",
        SecretStr("test-node-credential-hmac-key-32-bytes-minimum"),
    )
    monkeypatch.setattr(settings.transfer, "provider_ca_file", str(ca_cert))
    monkeypatch.setattr(settings.transfer, "provider_ca_key_file", str(ca_key))

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    cred = NodeCredentialManager()
    mat = cred.derive("fs-fr-ovh-rbx", 1)
    async with SessionLocal() as db:
        node = NodeORM(
            node_id="fs-fr-ovh-rbx",
            name="FR OVH RBX",
            ip_address="135.126.26.131",
            region="FR",
            role="data",
            roles="data,provider,egress",
            status=NodeStatus.ACTIVE,
            access_token_hash=mat.token_hash,
            access_token_prefix=mat.token_prefix,
            access_token_version=mat.version,
        )
        pool = ResourcePoolORM(pool_id="pool-fs-west-egress", name="West", pool_type="egress", enabled=True)
        db.add_all([node, pool])
        await db.flush()
        db.add(ResourcePoolMemberORM(pool_id="pool-fs-west-egress", node_id="fs-fr-ovh-rbx", allocation_ratio=1.0, enabled=True))
        await db.commit()

    app = create_app()

    async def _override_db():
        async with SessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    csr_pem = _generate_csr("fs-fr-ovh-rbx")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/nodes/self/provider-certificate",
            headers={"X-Node-Token": mat.token},
            json={"csr_pem": csr_pem},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["node_id"] == "fs-fr-ovh-rbx"
    assert "135.126.26.131" in data["san_ips"]
    assert "BEGIN CERTIFICATE" in data["certificate_pem"]
    await engine.dispose()


def test_d12_installers_and_nginx_config_fixes() -> None:
    """D12: install-node uses /api/install-agent.py; install-provider installs Rust with --disable-v1 & 410 probe."""
    # (a) install-node.sh uses /api/install-agent.py
    assert 'AGENT_DOWNLOAD_URL="$CONTROL_BASE/api/install-agent.py"' in INSTALL_SCRIPT
    # nginx routes /install-agent.py and /provider-bin/, drops removed desktop upload locations
    nginx_conf = (REPO_ROOT / "deploy" / "nginx" / "vpsaggregation.conf").read_text(encoding="utf-8")
    assert "location = /install-agent.py" in nginx_conf
    assert "location ^~ /provider-bin/" in nginx_conf
    assert "/api/desktop/uploads/" not in nginx_conf
    assert "/api/desktop/blob/" not in nginx_conf

    # Rust provider installer invariants
    assert "/api/provider-bin/fognas-provider" in PROVIDER_INSTALL_SCRIPT
    assert "sha256sum -c" in PROVIDER_INSTALL_SCRIPT
    assert "--disable-v1" in PROVIDER_INSTALL_SCRIPT
    assert "MemoryHigh=384M" in PROVIDER_INSTALL_SCRIPT
    assert "MemoryMax=512M" in PROVIDER_INSTALL_SCRIPT
    assert "LimitNOFILE=65535" in PROVIDER_INSTALL_SCRIPT
    assert 'if [[ "$PROBE_CODE" != "410" ]]; then' in PROVIDER_INSTALL_SCRIPT
    assert 'if [[ "$R2_PROBE_CODE" != "401" ]]; then' in PROVIDER_INSTALL_SCRIPT
    assert "provider_runtime" not in PROVIDER_INSTALL_SCRIPT
    assert "fognas-provider-tls" in PROVIDER_INSTALL_SCRIPT  # only for cleanup of legacy unit

    # Both scripts pass bash syntax validation
    for name, script in [("install-node.sh", INSTALL_SCRIPT), ("install-provider.sh", PROVIDER_INSTALL_SCRIPT)]:
        res = subprocess.run(["bash", "-n"], input=script.encode("utf-8"), capture_output=True)
        assert res.returncode == 0, f"{name} failed bash -n: {res.stderr.decode()}"


@pytest.mark.asyncio
async def test_d12_provider_binary_and_sha256_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "fognas-provider"
    payload = b"\x7fELFfake-fognas-provider-binary"
    fake_bin.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setenv("VPSAGG_PROVIDER_BIN_PATH", str(fake_bin))

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bin_resp = await client.get("/api/provider-bin/fognas-provider")
        sha_resp = await client.get("/api/provider-bin/fognas-provider.sha256")
    assert bin_resp.status_code == 200
    assert bin_resp.content == payload
    assert sha_resp.status_code == 200
    assert sha_resp.text.strip() == f"{expected_sha}  fognas-provider"


@pytest.mark.asyncio
async def test_d4_d6_retired_desktop_v1_and_landings_routes_return_404() -> None:
    """All removed desktop, v1 transfer/file/distribution/storage-connector, and landings-audit routes return 404."""
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        retired = [
            ("GET", "/api/desktop/devices"),
            ("GET", "/api/desktop/files"),
            ("GET", "/api/desktop/storage/browse"),
            ("POST", "/api/desktop/uploads/init"),
            ("POST", "/api/desktop/dispatch"),
            ("GET", "/api/files"),
            ("GET", "/api/transfers"),
            ("GET", "/api/distributions"),
            ("GET", "/api/storage-connectors"),
            ("GET", "/api/relay-v2/landings-audit"),
            ("POST", "/api/relay-v2/landings-audit"),
            ("GET", "/api/desktop/relay-v2/landings-audit"),
            ("POST", "/api/desktop/relay-v2/landings-audit"),
        ]
        for method, path in retired:
            r = await client.request(method, path)
            assert r.status_code == 404, (method, path, r.status_code, r.text)


def test_main_entrypoint_imports_cleanly() -> None:
    """Ensure uvicorn entrypoint `main:app` imports without referencing deleted modules."""
    import importlib

    mod = importlib.import_module("main")
    assert getattr(mod, "app", None) is not None
