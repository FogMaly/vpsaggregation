from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import io
import shutil
import subprocess
import tarfile
import time
from pathlib import Path
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import HTTPException
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.responses import Response

from app.agent.data_endpoint_policy import is_authorized_provider_endpoint_for_node
from app.agent.provider_runtime import StreamingTlsProxy, compute_release_sha256
from app.api.routes.data_plane import (
    ProviderCertificateSignRequest,
    ProviderEmptyCatalogVerifyRequest,
    get_data_plane_status_service,
    issue_self_provider_certificate,
    report_data_plane_status,
    verify_empty_provider_catalog,
)
from app.api.routes.desktop import (
    _is_upload_provider_candidate,
    _resolve_provider_base_url,
    get_external_nodes_readiness,
)
from app.api.routes.install import (
    PROVIDER_INSTALL_SCRIPT,
    download_provider_agent_module,
    download_provider_ca_cert,
    install_provider_script,
)
from app.api.routes.nodes import (
    AdminProviderCertificateSignRequest,
    admin_issue_provider_certificate,
)
from app.core.auth import AdminPrincipal
from app.core.config import settings
from app.core.db import Base
from app.core.enums import NodeStatus
from app.core.node_credentials import NodeCredentialManager
from app.core.node_egress_policy import node_egress_rejection, strip_privileged_node_tags
from app.core.principal import NodePrincipal
from app.models.data_plane import NodeDataPlaneStatusReport
from app.models.node import NodeCreate, NodeORM
from app.models.resource_pool import ResourcePoolMemberORM, ResourcePoolORM
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.file_service import FileService
from app.services.node_service import NodeService


SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rollout_provider_fleet as fleet_rollout


def _attach_cred(node: NodeORM, mgr: NodeCredentialManager) -> str:
    mat = mgr.derive(node.node_id, 1)
    node.access_token_hash = mat.token_hash
    node.access_token_prefix = mat.token_prefix
    node.access_token_version = mat.version
    node.access_token_revoked_at = None
    return mat.token


def _make_ephemeral_ca(tmp_path: Path) -> tuple[Path, Path]:
    ca_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FogNAS Test Provider CA")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FogNAS Test Provider CA")]))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_cert_path = tmp_path / "ca.crt"
    ca_key_path = tmp_path / "ca.key"
    ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    ca_key_path.write_bytes(
        ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return ca_cert_path, ca_key_path


def _make_csr(common_name: str, forged_dns: str | None = None) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    builder = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    )
    if forged_dns:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(forged_dns)]),
            critical=False,
        )
    csr = builder.sign(key, hashes.SHA256())
    return csr.public_bytes(serialization.Encoding.PEM).decode("ascii")


def test_resolve_provider_base_url_enforces_host_scheme_and_path_ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "desktop_upload_provider_tls_port", 18444)
    monkeypatch.setattr(settings, "environment", "production")
    node = NodeORM(node_id="ext-home-1", name="Home 1", ip_address="203.0.113.10", role="provider")

    # Authoritative own-IP HTTPS and relay-prefixed own-IP HTTPS are accepted
    assert _resolve_provider_base_url(node, None) == "https://203.0.113.10:18444"
    assert (
        _resolve_provider_base_url(node, "https://203.0.113.10:18444/agent/files/sha256:abcd")
        == "https://203.0.113.10:18444"
    )
    assert (
        _resolve_provider_base_url(node, "https://203.0.113.10:18444/r/ext-home-1/agent/files/sha256:abcd")
        == "https://203.0.113.10:18444/r/ext-home-1"
    )

    # Finding #6: Tampered hints (wrong host, loopback, metadata IP, HTTP, path traversal) MUST be ignored!
    forged_hints = [
        "http://127.0.0.1:18180/agent/files/sha256:abcd",
        "https://127.0.0.1:18444/agent/files/sha256:abcd",
        "https://169.254.169.254/agent/files/sha256:abcd",
        "https://evil.example.com:18444/agent/files/sha256:abcd",
        "http://203.0.113.10:18444/agent/files/sha256:abcd",
        "https://203.0.113.10:18444/../../admin/agent/files/sha256:abcd",
    ]
    for forged in forged_hints:
        assert not is_authorized_provider_endpoint_for_node(
            forged,
            node_ip=node.ip_address,
            allow_loopback_http=False,
        )
        assert _resolve_provider_base_url(node, forged) == "https://203.0.113.10:18444"

    # FileService inventory endpoint_hint validation rejects forged hints in production
    with pytest.raises(ValueError, match="endpoint_hint"):
        FileService._validate_node_reported_endpoint_hint(
            "https://evil.example.com:18444/agent/files/sha256:abcd",
            provider=node,
        )
    with pytest.raises(ValueError, match="endpoint_hint"):
        FileService._validate_node_reported_endpoint_hint(
            "http://127.0.0.1:18180/agent/files/sha256:abcd",
            provider=node,
        )
    # Valid HTTPS matching registered IP and valid Overlay IP are accepted
    FileService._validate_node_reported_endpoint_hint(
        "https://203.0.113.10:18444/agent/files/sha256:abcd",
        provider=node,
    )
    FileService._validate_node_reported_endpoint_hint(
        "http://100.96.0.6:18080/agent/files/sha256:abcd",
        provider=node,
    )


def test_tag_decoupling_and_self_registration_strips_privileged_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.transfer, "desktop_upload_allow_cn_providers", False)
    monkeypatch.setattr(settings.transfer, "desktop_upload_allow_user_device_providers", False)

    # Finding #3a: upload_provider MUST NOT open CN egress!
    cn_upload_only = NodeORM(
        node_id="cn-upload-only",
        name="CN Upload Only",
        ip_address="203.0.113.21",
        region="CN",
        status=NodeStatus.ACTIVE,
        role="provider",
        roles="provider",
        tags="upload_provider",
    )
    assert node_egress_rejection(cn_upload_only) == "cn_egress_forbidden"
    assert _is_upload_provider_candidate(cn_upload_only) is False

    # allow_cn_egress alone permits CN download egress, but NOT multi-node upload without upload_provider
    cn_egress_only = NodeORM(
        node_id="cn-egress-only",
        name="CN Egress Only",
        ip_address="203.0.113.22",
        region="CN",
        status=NodeStatus.ACTIVE,
        role="provider",
        roles="provider",
        tags="allow_cn_egress",
    )
    assert node_egress_rejection(cn_egress_only) is None
    assert _is_upload_provider_candidate(cn_egress_only) is False

    # Both admin-set tags together authorize CN upload + egress
    cn_both = NodeORM(
        node_id="cn-both",
        name="CN Both",
        ip_address="203.0.113.23",
        region="CN",
        status=NodeStatus.ACTIVE,
        role="provider",
        roles="provider",
        tags="allow_cn_egress,upload_provider",
    )
    assert node_egress_rejection(cn_both) is None
    assert _is_upload_provider_candidate(cn_both) is True

    # Finding #3b: strip_privileged_node_tags strips CSV and JSON privileged tags
    assert (
        strip_privileged_node_tags("external_provider,upload_provider,allow_cn_egress,reverse_relay,no_egress=1,zone-a")
        == "external_provider,zone-a"
    )
    assert (
        strip_privileged_node_tags('{"upload_provider":true,"allow_cn_egress":"yes","rack":"r1"}')
        == '{"rack":"r1"}'
    )


@pytest.mark.asyncio
async def test_non_admin_registration_strips_privileged_tags_and_cert_issuance_is_pool_gated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        settings.api,
        "secret_key",
        "test-only-deterministic-hmac-key-for-stage1-pki-0123456789",
    )
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    ca_cert_path, ca_key_path = _make_ephemeral_ca(tmp_path)
    monkeypatch.setattr(settings.transfer, "provider_ca_file", str(ca_cert_path))
    monkeypatch.setattr(settings.transfer, "provider_ca_key_file", str(ca_key_path))

    # Finding #1a: GET /provider-ca.crt serves ONLY the public CA certificate
    ca_resp = await download_provider_ca_cert()
    assert ca_resp.status_code == 200
    ca_body = ca_resp.body.decode("utf-8")
    assert "BEGIN CERTIFICATE" in ca_body
    assert "PRIVATE KEY" not in ca_body

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with session_factory() as session:
            node_service = NodeService(NodeRepository(session), EventRepository(session))

            # Non-admin enrollment-key registration tries to self-grant privileged tags -> stripped!
            reg = await node_service.register_node(
                NodeCreate(
                    node_id="ext-self-reg",
                    name="Self Reg Node",
                    ip_address="154.40.43.55",
                    region="JP",
                    role="provider",
                    roles="provider",
                    tags="external_provider,upload_provider,allow_cn_egress,reverse_relay",
                ),
                allow_privileged_tags=False,
            )
            assert reg.tags == "external_provider"

            # Admin registration preserves privileged tags when explicitly authorized
            admin_reg = await node_service.register_node(
                NodeCreate(
                    node_id="ext-admin-reg",
                    name="Admin Reg Node",
                    ip_address="154.40.43.56",
                    region="CN",
                    role="provider",
                    roles="provider",
                    tags="external_provider,allow_cn_egress,upload_provider",
                ),
                allow_privileged_tags=True,
            )
            assert "allow_cn_egress" in (admin_reg.tags or "")
            assert "upload_provider" in (admin_reg.tags or "")

            # Finding #1b: Self-service CSR signing is REJECTED before admin adds node to storage pool
            csr_with_forged_san = _make_csr("ext-self-reg", forged_dns="attacker.evil.com")
            self_principal = NodePrincipal(node_id="ext-self-reg", auth_method="node_token", is_admin=False)
            with pytest.raises(HTTPException) as exc_info:
                await issue_self_provider_certificate(
                    ProviderCertificateSignRequest(csr_pem=csr_with_forged_san),
                    Response(),
                    principal=self_principal,
                    db=session,
                )
            assert exc_info.value.status_code == 403
            assert exc_info.value.detail["code"] == "provider_storage_authority_missing"

            # Once admin authorizes node in an enabled storage pool, CSR signing succeeds and IGNORES forged CSR SAN!
            pool = ResourcePoolORM(
                pool_id="pool-ext-pki",
                name="External PKI Pool",
                pool_type="storage",
                enabled=True,
            )
            session.add(pool)
            await session.flush()
            session.add(
                ResourcePoolMemberORM(
                    pool_id="pool-ext-pki",
                    node_id="ext-self-reg",
                    allocation_ratio=1.0,
                    enabled=True,
                )
            )
            await session.flush()

            signed_resp = await issue_self_provider_certificate(
                ProviderCertificateSignRequest(csr_pem=csr_with_forged_san),
                Response(),
                principal=self_principal,
                db=session,
            )
            assert signed_resp.san_ips == ["154.40.43.55"]
            assert signed_resp.san_dns == []
            cert = x509.load_pem_x509_certificate(signed_resp.certificate_pem.encode("ascii"))
            ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
            ca_cert.public_key().verify(
                cert.signature,
                cert.tbs_certificate_bytes,
                ec.ECDSA(cert.signature_hash_algorithm),
            )
            eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            assert ExtendedKeyUsageOID.SERVER_AUTH in eku
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            assert "attacker.evil.com" not in san.get_values_for_type(x509.DNSName)

            # Admin-only cert endpoint can also bind approved DNS SANs
            admin_principal = AdminPrincipal(
                actor_id="admin:owner",
                auth_method="api_key",
                username="owner",
                role="platform_admin",
                permissions=frozenset({"*"}),
            )
            admin_signed = await admin_issue_provider_certificate(
                "ext-self-reg",
                AdminProviderCertificateSignRequest(
                    csr_pem=csr_with_forged_san,
                    dns_names=["jp01.fogidc.example"],
                ),
                Response(),
                _=admin_principal,
                db=session,
            )
            assert admin_signed.san_ips == ["154.40.43.55"]
            assert admin_signed.san_dns == ["jp01.fogidc.example"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_readiness_diagnostics_auth_redaction_and_empty_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings.api,
        "secret_key",
        "test-only-deterministic-hmac-key-for-stage1-readiness-0123456789",
    )
    monkeypatch.setattr(settings.data_plane, "direct_https_enabled", True)
    cred_mgr = NodeCredentialManager()

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    now_unix = int(time.time())
    rel_sha = "b" * 64

    try:
        async with session_factory() as session:
            pool = ResourcePoolORM(
                pool_id="pool-external-storage",
                name="External Transport Storage",
                pool_type="storage",
                enabled=True,
            )
            session.add(pool)

            ready_node = NodeORM(
                node_id="ext-jp-01",
                name="External JP 01",
                ip_address="203.0.113.31",
                region="JP",
                status=NodeStatus.ACTIVE,
                role="provider",
                roles="provider",
                tags="external_provider",
                last_heartbeat_at=now,
            )
            _attach_cred(ready_node, cred_mgr)

            unauth_node = NodeORM(
                node_id="ext-us-unauth",
                name="External US Unauth",
                ip_address="203.0.113.32",
                region="US",
                status=NodeStatus.ACTIVE,
                role="provider",
                roles="provider",
                last_heartbeat_at=now,
            )
            _attach_cred(unauth_node, cred_mgr)

            cn_unverified = NodeORM(
                node_id="ext-cn-unverified",
                name="External CN Unverified",
                ip_address="203.0.113.33",
                region="CN",
                status=NodeStatus.ACTIVE,
                role="provider",
                roles="provider",
                tags="external_provider,allow_cn_egress,upload_provider",
                last_heartbeat_at=now,
            )
            _attach_cred(cn_unverified, cred_mgr)

            nas_node = NodeORM(
                node_id="fs-cn-synology-sa6400",
                name="Synology SA6400",
                ip_address="192.168.1.10",
                region="CN",
                status=NodeStatus.ACTIVE,
                role="consumer",
                roles="consumer",
                os_name="Synology DSM 7.2",
                last_heartbeat_at=now,
            )
            _attach_cred(nas_node, cred_mgr)

            session.add_all([ready_node, unauth_node, cn_unverified, nas_node])
            await session.flush()

            session.add_all(
                [
                    ResourcePoolMemberORM(
                        pool_id="pool-external-storage",
                        node_id="ext-jp-01",
                        allocation_ratio=1.0,
                        enabled=True,
                    ),
                    ResourcePoolMemberORM(
                        pool_id="pool-external-storage",
                        node_id="ext-cn-unverified",
                        allocation_ratio=1.0,
                        enabled=True,
                    ),
                ]
            )
            await session.flush()

            dp_service = get_data_plane_status_service(session)

            ready_principal = NodePrincipal(node_id="ext-jp-01", auth_method="node_token", is_admin=False)
            await report_data_plane_status(
                NodeDataPlaneStatusReport(
                    sequence=1,
                    release_sha256=rel_sha,
                    process_id=2002,
                    process_started_at_unix=now_unix - 5,
                    observed_at_unix=now_unix,
                    modes=["provider"],
                    reported_up=True,
                    provider_status="healthy",
                    consumer_status="disabled",
                    promotion_status="disabled",
                ),
                Response(),
                principal=ready_principal,
                service=dp_service,
            )
            verified_resp = await verify_empty_provider_catalog(
                ProviderEmptyCatalogVerifyRequest(
                    sequence=1,
                    release_sha256=rel_sha,
                    process_id=2002,
                    process_started_at_unix=now_unix - 5,
                ),
                Response(),
                principal=ready_principal,
                service=dp_service,
            )
            assert verified_resp.provider_verified_up is True
            await session.commit()

            # Finding #4a: External VPS/provider node MUST be blocked with 403!
            with pytest.raises(HTTPException) as forbidden_exc:
                await get_external_nodes_readiness(principal=ready_principal, session=session)
            assert forbidden_exc.value.status_code == 403

            # Finding #4b: Registered user device succeeds, with backend VPS IPs & endpoints REDACTED
            nas_caller = NodePrincipal(node_id="fs-cn-synology-sa6400", auth_method="node_token", is_admin=False)
            redacted = await get_external_nodes_readiness(principal=nas_caller, session=session)
            assert redacted.summary.total_providers == 3
            assert redacted.summary.ready_providers == 1
            by_id = {item.node_id: item for item in redacted.nodes}
            assert by_id["ext-jp-01"].ip_address == ""
            assert by_id["ext-jp-01"].endpoint_base is None
            assert by_id["ext-jp-01"].tags == []
            assert by_id["ext-jp-01"].has_https_endpoint is True
            assert by_id["ext-jp-01"].ready_for_download is True

            # Finding #4c: Admin receives unredacted full IPs & endpoints
            admin_caller = AdminPrincipal(
                actor_id="admin:owner",
                auth_method="api_key",
                username="owner",
                role="platform_admin",
                permissions=frozenset({"*"}),
            )
            full = await get_external_nodes_readiness(principal=admin_caller, session=session)
            full_by_id = {item.node_id: item for item in full.nodes}
            assert full_by_id["ext-jp-01"].ip_address == "203.0.113.31"
            assert full_by_id["ext-jp-01"].endpoint_base == "https://203.0.113.31:18444"
            assert full_by_id["ext-jp-01"].transport_mode == "direct_https"
            assert full.summary.reverse_relay_providers == 0

            # Stage 2: Reverse-relay NAT/Windows node with no public IP resolves /r/<node_id>
            win_reverse = NodeORM(
                node_id="home-win-01",
                name="Home Windows Reverse",
                ip_address="192.168.1.99",
                region="CN",
                status=NodeStatus.ACTIVE,
                role="provider",
                roles="provider",
                tags="reverse_relay,allow_cn_egress,upload_provider",
                os_name="Windows 11",
                last_heartbeat_at=now,
            )
            _attach_cred(win_reverse, cred_mgr)
            session.add(win_reverse)
            await session.flush()
            session.add(
                ResourcePoolMemberORM(
                    pool_id="pool-external-storage",
                    node_id="home-win-01",
                    allocation_ratio=1.0,
                    enabled=True,
                )
            )
            await session.flush()

            rev_principal = NodePrincipal(node_id="home-win-01", auth_method="node_token", is_admin=False)
            await report_data_plane_status(
                NodeDataPlaneStatusReport(
                    sequence=1,
                    release_sha256=rel_sha,
                    process_id=3003,
                    process_started_at_unix=now_unix - 5,
                    observed_at_unix=now_unix,
                    modes=["provider"],
                    reported_up=True,
                    provider_status="healthy",
                    consumer_status="disabled",
                    promotion_status="disabled",
                ),
                Response(),
                principal=rev_principal,
                service=dp_service,
            )
            await verify_empty_provider_catalog(
                ProviderEmptyCatalogVerifyRequest(
                    sequence=1,
                    release_sha256=rel_sha,
                    process_id=3003,
                    process_started_at_unix=now_unix - 5,
                ),
                Response(),
                principal=rev_principal,
                service=dp_service,
            )
            await session.commit()

            # Without reverse_relay_origin configured, reverse node reports clear blocking reason
            monkeypatch.setattr(settings.data_plane, "reverse_relay_origin", "")
            no_origin = await get_external_nodes_readiness(principal=admin_caller, session=session)
            no_origin_win = {item.node_id: item for item in no_origin.nodes}["home-win-01"]
            assert no_origin_win.transport_mode == "reverse_relay"
            assert no_origin_win.has_https_endpoint is False
            assert no_origin_win.ready_for_download is False
            assert any("CP_DATA_PLANE_REVERSE_RELAY_ORIGIN" in r for r in no_origin_win.blocking_reasons)

            # With reverse_relay_origin configured, reverse node is fully ready & redacted for non-admin
            monkeypatch.setattr(settings.data_plane, "reverse_relay_origin", "https://nas.fogidc.com")
            with_origin_admin = await get_external_nodes_readiness(principal=admin_caller, session=session)
            assert with_origin_admin.reverse_relay_origin == "https://nas.fogidc.com"
            assert with_origin_admin.summary.reverse_relay_providers == 1
            win_admin = {item.node_id: item for item in with_origin_admin.nodes}["home-win-01"]
            assert win_admin.transport_mode == "reverse_relay"
            assert win_admin.has_https_endpoint is True
            assert win_admin.ready_for_download is True
            assert win_admin.upload_candidate is True
            assert win_admin.endpoint_base == "https://nas.fogidc.com/r/home-win-01"

            with_origin_nas = await get_external_nodes_readiness(principal=nas_caller, session=session)
            assert with_origin_nas.reverse_relay_origin == "https://nas.fogidc.com"
            win_nas = {item.node_id: item for item in with_origin_nas.nodes}["home-win-01"]
            assert win_nas.transport_mode == "reverse_relay"
            assert win_nas.has_https_endpoint is True
            assert win_nas.ready_for_download is True
            assert win_nas.endpoint_base is None
            assert win_nas.ip_address == ""
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_provider_installer_hardening_ca_env_and_bash_syntax() -> None:
    resp = await install_provider_script()
    assert resp.status_code == 200
    body = resp.body.decode("utf-8")
    assert body == PROVIDER_INSTALL_SCRIPT

    # Finding #1: Automatic CSR cert signing + /provider-ca.crt
    assert "/nodes/self/provider-certificate" in body
    assert "/provider-ca.crt" in body
    assert "openssl verify -CAfile" in body

    # Finding #2: Exact env var name read by provider_server.py
    assert "VPSAGG_PROVIDER_CA_FILE=" in body
    assert "VPSAGG_UPLOAD_CA_FILE" not in body

    # Finding #5: Dedicated non-root users & TLS proxy isolated from VPSAGG_NODE_TOKEN
    assert "User=$PROVIDER_USER" in body
    assert "User=$TLS_USER" in body
    assert "EnvironmentFile=$TLS_ENV_FILE" in body
    assert "InaccessiblePaths=$ENV_FILE $PROVIDER_ROOT" in body
    assert "InaccessiblePaths=$KEY_FILE $TLS_ENV_FILE" in body
    tls_env_block = body.split('cat >"$TLS_ENV_FILE" <<EOF', 1)[1].split("EOF", 1)[0]
    assert "VPSAGG_NODE_TOKEN" not in tls_env_block

    bash_candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        shutil.which("bash") or "",
    ]
    bash_bin = next(
        (
            cand
            for cand in bash_candidates
            if cand and Path(cand).is_file() and "system32\\bash.exe" not in cand.lower()
        ),
        None,
    )
    if bash_bin:
        check = subprocess.run(
            [bash_bin, "-n"],
            input=PROVIDER_INSTALL_SCRIPT.encode("utf-8"),
            capture_output=True,
            timeout=10,
        )
        assert check.returncode == 0, check.stderr.decode("utf-8", errors="replace")

    mod_resp = await download_provider_agent_module("provider_runtime.py")
    assert mod_resp.status_code == 200
    assert "ProviderSupervisor" in mod_resp.body.decode("utf-8")

    with pytest.raises(HTTPException) as bad:
        await download_provider_agent_module("../core/config.py")
    assert bad.value.status_code == 404


def test_provider_runtime_guards_and_scoped_fleet_rollout(tmp_path: Path) -> None:
    agent_dir = Path(__file__).resolve().parents[2] / "app" / "agent"
    sha = compute_release_sha256(agent_dir)
    assert len(sha) == 64

    with pytest.raises(ValueError, match="loopback"):
        StreamingTlsProxy(
            listen_host="0.0.0.0",
            listen_port=18444,
            backend_host="203.0.113.10",
            backend_port=18180,
            cert_file=tmp_path / "c.pem",
            key_file=tmp_path / "k.pem",
        )

    # Finding #7a: Unscoped rollout MUST fail closed!
    with pytest.raises(ValueError, match="Explicit target scope"):
        fleet_rollout.build_provider_query()

    q_pool = fleet_rollout.build_provider_query(pool_id="pool-overseas-storage")
    assert "pool-overseas-storage" in q_pool
    assert "NOT LIKE 'CN%'" in q_pool

    q_cn = fleet_rollout.build_provider_query(include_cn=True, pool_id="pool-ext")
    assert "NOT LIKE 'CN%'" not in q_cn

    # Dynamic fleet rollout handles 1, 15, and 22 public-IP nodes with zero 15-node cap
    for count in (1, 15, 22):
        discovered = [(f"ext-node-{i:02d}", f"154.40.43.{i + 1}") for i in range(count)]
        targets = fleet_rollout.validate_fleet_targets(discovered, min_nodes=1)
        assert len(targets) == count

    # Finding #7b: Loopback, link-local, and private IPs rejected by default
    for forbidden_ip in ("127.0.0.1", "169.254.169.254", "0.0.0.0", "10.0.0.5"):
        with pytest.raises(RuntimeError, match="Refusing SSH"):
            fleet_rollout.validate_fleet_targets([("bad-node", forbidden_ip)], min_nodes=1)

    assert len(fleet_rollout.validate_fleet_targets([("lan-node", "10.0.0.5")], allow_private_ip=True)) == 1

    bundle_bytes, digests = fleet_rollout.build_bundle_bytes()
    with tarfile.open(fileobj=io.BytesIO(bundle_bytes), mode="r:gz") as tar:
        names = set(tar.getnames())
        assert "provider_runtime.py" in names
        assert "provider_server.py" in names
        for name, want in digests.items():
            extracted = tar.extractfile(name)
            assert extracted is not None
            assert hashlib.sha256(extracted.read()).hexdigest() == want


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_installer_cert_request_block_runs_under_errexit(tmp_path: Path) -> None:
    """Run the real CSR-request lines under set -e: the auth file must exist before chmod-like steps."""
    lines = PROVIDER_INSTALL_SCRIPT.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith('CURL_AUTH_CFG="$STAGE_DIR/'))
    end = next(i for i, line in enumerate(lines) if line.strip() == 'rm -f "$CURL_AUTH_CFG"')
    block = "\n".join(lines[start:end])
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "server.csr").write_text("-----BEGIN CERTIFICATE REQUEST-----\nx\n-----END CERTIFICATE REQUEST-----\n")
    script = tmp_path / "block.sh"
    script.write_text(
        "set -euo pipefail\numask 077\n"
        f'STAGE_DIR="{stage.as_posix()}"\nNODE_TOKEN="tok_test"\nENDPOINT="http://127.0.0.1:1/api"\n'
        'curl() { cp "$STAGE_DIR/curl-auth.cfg" "$STAGE_DIR/seen-auth.cfg"; printf 200; }\n'
        f"{block}\n"
        'printf "%s" "$HTTP_CODE" >"$STAGE_DIR/code"\n',
        encoding="utf-8",
    )
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert (stage / "code").read_text() == "200"
    assert "X-Node-Token: tok_test" in (stage / "seen-auth.cfg").read_text()
    assert (stage / "curl-auth.cfg").stat().st_mode & 0o077 == 0


def test_installer_requires_python_39() -> None:
    assert "sys.version_info >= (3, 9)" in PROVIDER_INSTALL_SCRIPT


def test_tls_proxy_caps_connections_per_source_and_drops_silent_clients(tmp_path: Path) -> None:
    import socket
    import ssl
    import threading

    cert_path, key_path = _make_ephemeral_ca(tmp_path)
    backend = socket.socket()
    backend.bind(("127.0.0.1", 0))
    backend.listen(16)
    backend_port = backend.getsockname()[1]

    def serve_backend() -> None:
        while True:
            try:
                conn, _ = backend.accept()
            except OSError:
                return

            def answer(c=conn) -> None:
                with c:
                    try:
                        if c.recv(1024):
                            c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok")
                    except OSError:
                        pass

            threading.Thread(target=answer, daemon=True).start()

    threading.Thread(target=serve_backend, daemon=True).start()
    listen_port = _free_port()
    proxy = StreamingTlsProxy(
        listen_host="127.0.0.1",
        listen_port=listen_port,
        backend_host="127.0.0.1",
        backend_port=backend_port,
        cert_file=cert_path,
        key_file=key_path,
        max_connections=16,
        max_connections_per_source=2,
        idle_timeout_seconds=30,
        first_request_timeout_seconds=1.5,
    )
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE

    def open_tls() -> ssl.SSLSocket:
        deadline = time.monotonic() + 5
        while True:
            try:
                raw = socket.create_connection(("127.0.0.1", listen_port), timeout=5)
                return client_ctx.wrap_socket(raw)
            except ConnectionRefusedError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    try:
        first = open_tls()
        first.sendall(b"GET / HTTP/1.0\r\n\r\n")
        assert first.recv(64).startswith(b"HTTP/1.0 200")
        first.close()
        time.sleep(0.2)

        held = [open_tls(), open_tls()]
        with pytest.raises((ssl.SSLError, OSError)):
            extra = open_tls()
            extra.sendall(b"GET / HTTP/1.0\r\n\r\n")
            if not extra.recv(64):
                raise ConnectionResetError("closed by per-source cap")

        started = time.monotonic()
        try:
            assert held[0].recv(1) == b""
        except (ssl.SSLError, OSError):
            pass
        assert time.monotonic() - started < 5
        for sock in held:
            sock.close()
        time.sleep(0.3)

        again = open_tls()
        again.sendall(b"GET / HTTP/1.0\r\n\r\n")
        assert again.recv(64).startswith(b"HTTP/1.0 200")
        again.close()
    finally:
        proxy.stop()
        backend.close()
