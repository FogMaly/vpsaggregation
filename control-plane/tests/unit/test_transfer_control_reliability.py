from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.data_endpoint_policy import (
    data_endpoint_transport_security,
    is_safe_data_endpoint,
)
from app.agent.provider_server import (
    MAX_CATALOG_CHUNKS,
    MAX_CHUNK_SIZE,
    FileCatalog,
    _is_loopback_bind,
    _transfer_token_rejection_code,
    build_handler,
    catalog_chunk_size,
    parse_range,
)
from app.agent.provider_sync import (
    SyncError,
    endpoint_for_content,
    is_safe_provider_endpoint_advertisement,
    load_remote_manifests,
    request_json as provider_request_json,
    sync_manifests,
)
from app.agent.transfer_auth import (
    MAX_CLOCK_SKEW_SECONDS,
    MAX_TTL_SECONDS,
    TRANSFER_TOKEN_VERSION,
    ExpiredTransferToken,
    InvalidTransferToken,
    issue_transfer_token,
    verify_transfer_token,
)
from app.models.transfer import DownloadPlanORM, TransferChunkProgressCreate, TransferReportCreate
from app.repositories.transfer_repo import DownloadPlanRepository
from app.services.file_access_service import TransferAuthorizationError
from app.services.transfer_service import TransferService


_OVERLAY_SCOPE = {
    "overlay_provider": "headscale",
    "provider_peer_id": "101",
    "consumer_peer_id": "202",
}


class _LoopbackProviderLocalAPI:
    """Identity-validating LocalAPI double for legacy Provider HTTP tests."""

    def status(self, *, expected_self_peer_id: str) -> SimpleNamespace:
        assert expected_self_peer_id == _OVERLAY_SCOPE["provider_peer_id"]
        return SimpleNamespace(
            backend_state="Running",
            self_peer_id=expected_self_peer_id,
            addresses=("127.0.0.1",),
        )

    def whois(self, address: str, *, expected_peer_id: str) -> SimpleNamespace:
        assert address == "127.0.0.1"
        assert expected_peer_id == _OVERLAY_SCOPE["consumer_peer_id"]
        return SimpleNamespace(peer_id=expected_peer_id, address=address)


def _dynamic_provider_handler(catalog: FileCatalog):
    return build_handler(
        catalog,
        node_id="provider-a",
        node_token="node-secret",
        expected_self_peer_id=_OVERLAY_SCOPE["provider_peer_id"],
        localapi_client=_LoopbackProviderLocalAPI(),
    )


def _signed_transfer_claims(secret: str, claims: dict[str, object]) -> str:
    payload = json.dumps(
        claims,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode('ascii')}"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ExpiredTransferToken("transfer token has expired"), "expired"),
        (InvalidTransferToken("invalid transfer token signature"), "signature"),
        (InvalidTransferToken("transfer token plan_id scope mismatch"), "scope_plan_id"),
        (InvalidTransferToken("attacker-controlled diagnostic text"), "invalid"),
    ],
)
def test_transfer_token_rejection_code_is_bounded(error, expected: str) -> None:
    assert _transfer_token_rejection_code(error) == expected


def test_unicode_transfer_token_scopes_verify_as_utf8() -> None:
    token = issue_transfer_token(
        "provider-secret",
        provider_id="提供者-伦敦",
        consumer_id="消费者-东京",
        content_hash="sha256:" + "a" * 64,
        plan_id="计划-一",
        **_OVERLAY_SCOPE,
        now=100,
        expires_at=160,
        range_start=7,
        range_length=11,
    )

    claims = verify_transfer_token(
        token,
        "provider-secret",
        provider_id="提供者-伦敦",
        consumer_id="消费者-东京",
        content_hash="sha256:" + "a" * 64,
        plan_id="计划-一",
        **_OVERLAY_SCOPE,
        now=150,
    )
    assert claims["provider_id"] == "提供者-伦敦"
    assert claims["ver"] == TRANSFER_TOKEN_VERSION
    assert claims["iat"] == 100
    assert claims["overlay_provider"] == "headscale"
    assert claims["provider_peer_id"] == "101"
    assert claims["consumer_peer_id"] == "202"
    assert claims["range_start"] == 7
    assert claims["range_length"] == 11
    with pytest.raises(ExpiredTransferToken):
        verify_transfer_token(
            token,
            "provider-secret",
            provider_id="提供者-伦敦",
            consumer_id="消费者-东京",
            content_hash="sha256:" + "a" * 64,
            plan_id="计划-一",
            **_OVERLAY_SCOPE,
            now=160,
        )
    with pytest.raises(InvalidTransferToken, match="provider_id"):
        verify_transfer_token(
            token,
            "provider-secret",
            provider_id="另一个提供者",
            consumer_id="消费者-东京",
            content_hash="sha256:" + "a" * 64,
            plan_id="计划-一",
            **_OVERLAY_SCOPE,
            now=150,
        )
    with pytest.raises(InvalidTransferToken, match="provider_peer_id"):
        verify_transfer_token(
            token,
            "provider-secret",
            provider_id="提供者-伦敦",
            consumer_id="消费者-东京",
            content_hash="sha256:" + "a" * 64,
            plan_id="计划-一",
            overlay_provider="headscale",
            provider_peer_id="303",
            consumer_peer_id="202",
            now=150,
        )
    tampered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}"
    with pytest.raises(InvalidTransferToken):
        verify_transfer_token(
            tampered,
            "provider-secret",
            provider_id="提供者-伦敦",
            consumer_id="消费者-东京",
            content_hash="sha256:" + "a" * 64,
            plan_id="计划-一",
            **_OVERLAY_SCOPE,
            now=150,
        )


def test_transfer_capability_requires_range_and_confines_replay() -> None:
    common = {
        "provider_id": "provider-a",
        "consumer_id": "consumer-a",
        "content_hash": "sha256:" + "f" * 64,
        "plan_id": "plan-a",
        **_OVERLAY_SCOPE,
    }
    with pytest.raises(TypeError):
        issue_transfer_token("provider-secret", **common, now=100, expires_at=110)
    for start, length in ((-1, 1), (0, -1), (True, 1), ((1 << 63) - 1, 1)):
        with pytest.raises(ValueError, match="byte range"):
            issue_transfer_token(
                "provider-secret",
                **common,
                now=100,
                expires_at=110,
                range_start=start,
                range_length=length,
            )

    token = issue_transfer_token(
        "provider-secret",
        **common,
        now=100,
        expires_at=110,
        range_start=4096,
        range_length=8192,
    )
    # Retrying the same capability is required for HEAD probes, parallel Range
    # GETs, and resume. Every replay remains confined to the same signed scope.
    first = verify_transfer_token(token, "provider-secret", **common, now=101)
    replay = verify_transfer_token(token, "provider-secret", **common, now=109)
    assert replay == first
    with pytest.raises(InvalidTransferToken, match="plan_id"):
        verify_transfer_token(
            token,
            "provider-secret",
            **{**common, "plan_id": "plan-b"},
            now=101,
        )
    with pytest.raises(ExpiredTransferToken):
        verify_transfer_token(token, "provider-secret", **common, now=110)

    legacy_unbounded = _signed_transfer_claims(
        "provider-secret",
        {**common, "exp": 110},
    )
    with pytest.raises(InvalidTransferToken, match="missing required claims"):
        verify_transfer_token(
            legacy_unbounded,
            "provider-secret",
            **common,
            now=101,
        )


def test_transfer_capability_rejects_missing_unknown_or_noncanonical_overlay_claims() -> None:
    expected = {
        "provider_id": "provider-a",
        "consumer_id": "consumer-a",
        "content_hash": "sha256:" + "e" * 64,
        "plan_id": "plan-authority",
        **_OVERLAY_SCOPE,
    }
    complete = {
        **expected,
        "ver": TRANSFER_TOKEN_VERSION,
        "iat": 100,
        "exp": 160,
        "range_start": 0,
        "range_length": 1,
    }

    for missing in ("overlay_provider", "provider_peer_id", "consumer_peer_id"):
        token = _signed_transfer_claims(
            "provider-secret",
            {name: value for name, value in complete.items() if name != missing},
        )
        with pytest.raises(InvalidTransferToken, match="missing required claims"):
            verify_transfer_token(token, "provider-secret", **expected, now=100)

    unknown = _signed_transfer_claims(
        "provider-secret",
        {**complete, "transport_mode": "ordinary_tcp"},
    )
    with pytest.raises(InvalidTransferToken, match="unsupported claims"):
        verify_transfer_token(unknown, "provider-secret", **expected, now=100)

    for name, invalid in (
        ("overlay_provider", "zerotier"),
        ("provider_peer_id", "01"),
        ("provider_peer_id", "0"),
        ("provider_peer_id", 101),
        ("consumer_peer_id", "9223372036854775808"),
    ):
        token = _signed_transfer_claims(
            "provider-secret",
            {**complete, name: invalid},
        )
        with pytest.raises(InvalidTransferToken):
            verify_transfer_token(token, "provider-secret", **expected, now=100)

    with pytest.raises(ValueError, match="overlay_provider"):
        issue_transfer_token(
            "provider-secret",
            **{**expected, "overlay_provider": "tailscale"},
            now=100,
            expires_at=160,
            range_start=0,
            range_length=1,
        )
    with pytest.raises(ValueError, match="canonical Headscale peer ID"):
        issue_transfer_token(
            "provider-secret",
            **{**expected, "provider_peer_id": "001"},
            now=100,
            expires_at=160,
            range_start=0,
            range_length=1,
        )


def test_transfer_token_v2_enforces_version_issued_at_and_sixty_second_lifetime() -> None:
    expected = {
        "provider_id": "provider-a",
        "consumer_id": "consumer-a",
        "content_hash": "sha256:" + "6" * 64,
        "plan_id": "plan-v2",
        **_OVERLAY_SCOPE,
    }
    boundary = issue_transfer_token(
        "provider-secret",
        **expected,
        now=100,
        expires_at=100 + MAX_TTL_SECONDS,
        range_start=0,
        range_length=1,
    )
    claims = verify_transfer_token(boundary, "provider-secret", **expected, now=100)
    assert claims["ver"] == TRANSFER_TOKEN_VERSION
    assert claims["iat"] == 100
    assert claims["exp"] - claims["iat"] == MAX_TTL_SECONDS
    # ProviderServer supplies only request scopes; v2/lifetime validation is
    # intrinsic to verify_transfer_token and does not depend on extra identity
    # arguments from the HTTP request.
    assert verify_transfer_token(
        boundary,
        "provider-secret",
        provider_id=expected["provider_id"],
        consumer_id=expected["consumer_id"],
        content_hash=expected["content_hash"],
        plan_id=expected["plan_id"],
        now=100,
    )["ver"] == TRANSFER_TOKEN_VERSION

    default_lifetime = issue_transfer_token(
        "provider-secret",
        **expected,
        now=200,
        range_start=0,
        range_length=1,
    )
    default_claims = verify_transfer_token(
        default_lifetime,
        "provider-secret",
        **expected,
        now=200,
    )
    assert default_claims["exp"] - default_claims["iat"] == MAX_TTL_SECONDS

    with pytest.raises(ValueError, match="lifetime"):
        issue_transfer_token(
            "provider-secret",
            **expected,
            now=100,
            expires_at=161,
            range_start=0,
            range_length=1,
        )
    with pytest.raises(ValueError, match="ttl_seconds"):
        issue_transfer_token(
            "provider-secret",
            **expected,
            now=100,
            ttl_seconds=61,
            range_start=0,
            range_length=1,
        )

    complete = {
        **expected,
        "ver": TRANSFER_TOKEN_VERSION,
        "iat": 100,
        "exp": 160,
        "range_start": 0,
        "range_length": 1,
    }
    old_v1 = _signed_transfer_claims(
        "provider-secret",
        {name: value for name, value in complete.items() if name not in {"ver", "iat"}},
    )
    with pytest.raises(InvalidTransferToken, match="missing required claims"):
        verify_transfer_token(old_v1, "provider-secret", **expected, now=100)

    for changes, message in (
        ({"ver": 1}, "version"),
        ({"ver": True}, "version"),
        ({"iat": True}, "issued-at"),
        ({"iat": 100.0}, "issued-at"),
        ({"exp": True}, "expiry"),
        ({"exp": 161}, "lifetime"),
        ({"exp": 100}, "lifetime"),
    ):
        malformed = _signed_transfer_claims(
            "provider-secret",
            {**complete, **changes},
        )
        with pytest.raises(InvalidTransferToken, match=message):
            verify_transfer_token(malformed, "provider-secret", **expected, now=100)

    skew_boundary = _signed_transfer_claims(
        "provider-secret",
        {
            **complete,
            "iat": 100 + MAX_CLOCK_SKEW_SECONDS,
            "exp": 160,
        },
    )
    assert verify_transfer_token(
        skew_boundary,
        "provider-secret",
        **expected,
        now=100,
    )["iat"] == 100 + MAX_CLOCK_SKEW_SECONDS
    future = _signed_transfer_claims(
        "provider-secret",
        {
            **complete,
            "iat": 101 + MAX_CLOCK_SKEW_SECONDS,
            "exp": 160,
        },
    )
    with pytest.raises(InvalidTransferToken, match="future"):
        verify_transfer_token(future, "provider-secret", **expected, now=100)


def test_transfer_service_cannot_bypass_v2_lifetime_limit() -> None:
    service = object.__new__(TransferService)
    with pytest.raises(ValueError, match="lifetime"):
        service._issue_transfer_token(
            "provider-secret",
            provider_id="provider-a",
            consumer_id="consumer-a",
            content_hash="sha256:" + "5" * 64,
            plan_id="plan-service-v2",
            overlay_provider="headscale",
            provider_peer_id="101",
            consumer_peer_id="202",
            expires_at=datetime.utcnow() + timedelta(seconds=MAX_TTL_SECONDS + 60),
            range_start=0,
            range_length=1,
        )


def test_range_parser_rejects_ambiguous_or_unsatisfiable_ranges() -> None:
    assert parse_range("bytes=0-4", 10) == (0, 4, True)
    assert parse_range("bytes=-3", 10) == (7, 9, True)
    assert parse_range("bytes=8-99", 10) == (8, 9, True)
    for value in ("bytes=0-1,3-4", "items=0-1", "bytes=", "bytes=4-3", "bytes=10-"):
        with pytest.raises(ValueError):
            parse_range(value, 10)
    with pytest.raises(ValueError):
        parse_range("bytes=0-0", 0)


def test_provider_defaults_fail_closed_and_health_omits_catalog_size(tmp_path: Path) -> None:
    (tmp_path / "payload.bin").write_bytes(b"private payload")
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(("127.0.0.1", 0), build_handler(catalog))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base_url}/agent/health", timeout=5) as response:
            assert json.loads(response.read()) == {"status": "ok"}
        for path in ("/agent/manifest", f"/agent/files/{content_hash}"):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(f"{base_url}{path}", timeout=5)
            assert exc_info.value.code == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert _is_loopback_bind("127.0.0.1") is True
    assert _is_loopback_bind("::1") is True
    assert _is_loopback_bind("0.0.0.0") is False


def test_static_token_remains_valid_for_loopback_lab(tmp_path: Path) -> None:
    (tmp_path / "payload.bin").write_bytes(b"static fallback")
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        build_handler(catalog, token="local-static"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}",
            headers={"Authorization": "Bearer local-static"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
            assert response.read() == b"static fallback"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_provider_enforces_all_dynamic_token_scope_headers(tmp_path: Path) -> None:
    (tmp_path / "payload.bin").write_bytes(b"dynamic scope")
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]
    token = issue_transfer_token(
        "node-secret",
        provider_id="provider-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        plan_id="plan-a",
        **_OVERLAY_SCOPE,
        ttl_seconds=60,
        range_start=0,
        range_length=len(b"dynamic scope"),
    )

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        _dynamic_provider_handler(catalog),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}"
    try:
        valid = urllib.request.Request(
            endpoint,
            headers={
                "Authorization": f"Bearer {token}",
                "X-VPSAgg-Plan-ID": "plan-a",
                "X-VPSAgg-Consumer-ID": "consumer-a",
            },
        )
        with urllib.request.urlopen(valid, timeout=5) as response:
            assert response.read() == b"dynamic scope"

        wrong_scope = urllib.request.Request(
            endpoint,
            headers={
                "Authorization": f"Bearer {token}",
                "X-VPSAgg-Plan-ID": "plan-b",
                "X-VPSAgg-Consumer-ID": "consumer-a",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(wrong_scope, timeout=5)
        assert exc_info.value.code == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_provider_enforces_signed_transfer_byte_range(tmp_path: Path) -> None:
    payload = b"0123456789"
    (tmp_path / "payload.bin").write_bytes(payload)
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]
    token = issue_transfer_token(
        "node-secret",
        provider_id="provider-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        plan_id="plan-range",
        **_OVERLAY_SCOPE,
        ttl_seconds=60,
        range_start=2,
        range_length=4,
    )

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        _dynamic_provider_handler(catalog),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}"

    def request(byte_range: str | None = None, *, method: str = "GET"):
        headers = {
            "Authorization": f"Bearer {token}",
            "X-VPSAgg-Plan-ID": "plan-range",
            "X-VPSAgg-Consumer-ID": "consumer-a",
        }
        if byte_range is not None:
            headers["Range"] = byte_range
        return urllib.request.Request(endpoint, headers=headers, method=method)

    try:
        with urllib.request.urlopen(request("bytes=2-5"), timeout=5) as response:
            assert response.status == 206
            assert response.read() == payload[2:6]
        with urllib.request.urlopen(request("bytes=3-4", method="HEAD"), timeout=5) as response:
            assert response.status == 206
            assert response.headers["Content-Length"] == "2"
        for attempted in (request(), request("bytes=1-3"), request("bytes=2-6")):
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(attempted, timeout=5)
            assert exc_info.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.asyncio
async def test_claim_renewal_does_not_consume_attempt_and_exhaustion_closes_plan() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(DownloadPlanORM.__table__.create)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.utcnow()
    try:
        async with session_factory() as session:
            row = DownloadPlanORM(
                plan_id="plan-lease",
                request_id="request-lease",
                consumer_id="consumer-a",
                content_hash="sha256:" + "b" * 64,
                selected_providers_json="[]",
                auth_tokens_json="{}",
                total_bytes=10,
                requested_length=10,
                attempt_count=0,
                max_attempts=2,
                status="active",
                expires_at=now + timedelta(minutes=10),
            )
            session.add(row)
            await session.commit()
            repo = DownloadPlanRepository(session)

            first = await repo.claim(
                row.plan_id,
                worker_id="worker-a",
                now=now,
                lease_expires_at=now + timedelta(seconds=30),
                plan_expires_at=now + timedelta(minutes=11),
                auth_tokens_json='{"generation":1}',
            )
            assert first is not None and first.attempt_count == 1
            await session.commit()

            renewed = await repo.claim(
                row.plan_id,
                worker_id="worker-a",
                now=now + timedelta(seconds=1),
                lease_expires_at=now + timedelta(seconds=31),
                plan_expires_at=now + timedelta(minutes=12),
                auth_tokens_json='{"generation":2}',
            )
            assert renewed is not None and renewed.attempt_count == 1
            assert renewed.auth_tokens_json == '{"generation":2}'
            await session.commit()

            assert await repo.list_for_consumer("consumer-a", status="claimable") == []
            owned = await repo.list_for_consumer(
                "consumer-a",
                status="claimable",
                worker_id="worker-a",
            )
            assert [plan.plan_id for plan in owned] == [row.plan_id]
            assert await repo.list_for_consumer(
                "consumer-a",
                status="claimable",
                worker_id="worker-b",
            ) == []

            assert await repo.claim(
                row.plan_id,
                worker_id="worker-b",
                now=now + timedelta(seconds=2),
                lease_expires_at=now + timedelta(seconds=32),
                plan_expires_at=now + timedelta(minutes=13),
                auth_tokens_json='{"generation":3}',
            ) is None
            await session.commit()

            await repo.update_by_plan_id(
                row.plan_id,
                {"lease_expires_at": now + timedelta(seconds=2)},
            )
            await session.commit()
            second_attempt = await repo.claim(
                row.plan_id,
                worker_id="worker-b",
                now=now + timedelta(seconds=3),
                lease_expires_at=now + timedelta(seconds=33),
                plan_expires_at=now + timedelta(minutes=14),
                auth_tokens_json='{"generation":4}',
            )
            assert second_attempt is not None and second_attempt.attempt_count == 2
            await session.commit()

            await repo.update_by_plan_id(
                row.plan_id,
                {"lease_expires_at": now + timedelta(seconds=3)},
            )
            await session.commit()
            assert await repo.claim(
                row.plan_id,
                worker_id="worker-c",
                now=now + timedelta(seconds=4),
                lease_expires_at=now + timedelta(seconds=34),
                plan_expires_at=now + timedelta(minutes=15),
                auth_tokens_json='{"generation":5}',
            ) is None
            exhausted = await repo.fail_if_retry_budget_exhausted(
                row.plan_id,
                now=now + timedelta(seconds=4),
            )
            assert exhausted is not None
            assert exhausted.status == "failed"
            assert exhausted.claimed_by is None
            assert exhausted.lease_expires_at is None
            await session.commit()
            assert await repo.list_for_consumer("consumer-a", status="claimable") == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_claim_refresh_issues_provider_specific_tokens() -> None:
    service = object.__new__(TransferService)
    secrets = {"提供者-a": "secret-a", "provider-b": "secret-b"}
    service.node_repo = SimpleNamespace(
        get_by_node_id=AsyncMock(side_effect=lambda node_id: SimpleNamespace(access_token=secrets[node_id]))
    )
    service.node_credential_manager = SimpleNamespace(recover=lambda node: node.access_token)
    identity_by_node = {
        "提供者-a": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="101",
                state="bound",
                expires_at=None,
                addresses_json='["100.64.0.11"]',
                metadata_json="{}",
            )
        ],
        "provider-b": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="102",
                state="bound",
                expires_at=None,
                addresses_json='["100.64.0.12"]',
                metadata_json="{}",
            )
        ],
        "consumer-a": [
            SimpleNamespace(
                provider="headscale",
                provider_node_id="202",
                state="bound",
                expires_at=None,
                addresses_json='["100.64.0.20"]',
                metadata_json="{}",
            )
        ],
    }
    service.network_repo = SimpleNamespace(
        identities=AsyncMock(
            side_effect=lambda *, node_id, **_kwargs: identity_by_node[node_id]
        )
    )
    content_hash = "sha256:" + "c" * 64
    providers = []
    for provider_id, peer_id, host in (
        ("提供者-a", "101", "provider-a.example"),
        ("provider-b", "102", "provider-b.example"),
    ):
        endpoint = f"https://{host}/data/{content_hash}"
        providers.append(
            {
                "provider_id": provider_id,
                "endpoint": endpoint,
                "endpoint_candidates": [
                    {
                        "url": endpoint,
                        "path_type": "advertised",
                        "transport_security": "tls",
                        "overlay_provider": "headscale",
                        "expected_provider_peer_id": peer_id,
                        "expected_consumer_peer_id": "202",
                    }
                ],
            }
        )
    plan = SimpleNamespace(
        plan_id="计划-renew",
        consumer_id="consumer-a",
        content_hash=content_hash,
        requested_offset=4096,
        requested_length=8192,
        selected_providers_json=json.dumps(providers, ensure_ascii=False),
    )
    expires_at = datetime.utcnow() + timedelta(seconds=MAX_TTL_SECONDS)

    payload = json.loads(await service._refreshed_auth_tokens(plan, expires_at))

    assert set(payload) == set(secrets)
    for provider_id, secret in secrets.items():
        claims = verify_transfer_token(
            payload[provider_id]["token"],
            secret,
            provider_id=provider_id,
            consumer_id=plan.consumer_id,
            content_hash=plan.content_hash,
            plan_id=plan.plan_id,
            overlay_provider="headscale",
            provider_peer_id="101" if provider_id == "提供者-a" else "102",
            consumer_peer_id="202",
        )
        assert claims["range_start"] == plan.requested_offset
        assert claims["range_length"] == plan.requested_length
        assert claims["ver"] == TRANSFER_TOKEN_VERSION
        assert 1 <= claims["exp"] - claims["iat"] <= MAX_TTL_SECONDS
        assert payload[provider_id]["expires_at"] == expires_at.isoformat()
    assert all(
        call.kwargs.get("for_update") is True
        for call in service.network_repo.identities.await_args_list
    )


@pytest.mark.asyncio
async def test_token_refresh_rejects_rebound_revoked_expired_or_ambiguous_authority() -> None:
    content_hash = "sha256:" + "7" * 64
    endpoint = f"http://100.64.0.11:18080/agent/files/{content_hash}"
    plan = SimpleNamespace(
        plan_id="plan-authority-refresh",
        consumer_id="consumer-a",
        content_hash=content_hash,
        requested_offset=0,
        requested_length=1,
        selected_providers_json=json.dumps(
            [
                {
                    "provider_id": "provider-a",
                    "endpoint": endpoint,
                    "endpoint_candidates": [
                        {
                            "url": endpoint,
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
    )

    def identity(
        peer_id: str,
        *,
        address: str = "100.64.0.11",
        state: str = "bound",
        expires_at=None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            provider="headscale",
            provider_node_id=peer_id,
            state=state,
            expires_at=expires_at,
            addresses_json=json.dumps([address]),
            metadata_json="{}",
        )

    consumer = identity("202", address="100.64.0.20")
    variants = {
        "rebound": [identity("303")],
        "address_changed": [identity("101", address="100.64.0.99")],
        "revoked": [identity("101", state="revoked")],
        "expired": [
            identity("101", expires_at=datetime.utcnow() - timedelta(seconds=1))
        ],
        "ambiguous": [identity("101"), identity("303")],
    }
    for provider_rows in variants.values():
        service = object.__new__(TransferService)
        service.network_repo = SimpleNamespace(
            identities=AsyncMock(
                side_effect=lambda *, node_id, **_kwargs: (
                    provider_rows if node_id == "provider-a" else [consumer]
                )
            )
        )
        service.node_repo = SimpleNamespace(get_by_node_id=AsyncMock())
        service.node_credential_manager = SimpleNamespace(recover=AsyncMock())

        with pytest.raises(TransferAuthorizationError):
            await service._refreshed_auth_tokens(
                plan,
                datetime.utcnow() + timedelta(seconds=60),
                trust_domain="default",
                lock_context=True,
            )
        service.node_repo.get_by_node_id.assert_not_awaited()
        assert all(
            awaited.kwargs.get("for_update") is True
            for awaited in service.network_repo.identities.await_args_list
        )


@pytest.mark.asyncio
async def test_claim_closes_exhausted_plan_and_requeues_request() -> None:
    now = datetime.utcnow()
    plan = SimpleNamespace(
        plan_id="plan-exhausted",
        request_id="request-exhausted",
        consumer_id="consumer-a",
        content_hash="sha256:" + "d" * 64,
        requested_offset=0,
        requested_length=1,
        selected_providers_json='[{"provider_id":"provider-a"}]',
        expires_at=now + timedelta(minutes=5),
        status="running",
        attempt_count=3,
        max_attempts=3,
    )
    exhausted = SimpleNamespace(request_id=plan.request_id)
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id=AsyncMock(return_value=plan),
        claim=AsyncMock(return_value=None),
        fail_if_retry_budget_exhausted=AsyncMock(return_value=exhausted),
    )
    service.node_repo = SimpleNamespace(
        get_by_node_id=AsyncMock(return_value=SimpleNamespace(access_token="provider-secret"))
    )
    service.node_credential_manager = SimpleNamespace(recover=lambda node: node.access_token)
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=SimpleNamespace(content_hash=plan.content_hash))
    )
    service.manifest_access_authorizer = SimpleNamespace(require_access=AsyncMock())
    # This deliberately narrow repository test exercises exhausted-lease
    # handling, not authority issuance. Production instances always use the
    # real identity-bound refresher before calling the repository.
    service._refreshed_auth_tokens = AsyncMock(return_value="{}")

    with pytest.raises(RuntimeError, match="retry budget"):
        await service.claim_plan(plan.plan_id, worker_id="worker-b", lease_seconds=60)

    service.plan_repo.fail_if_retry_budget_exhausted.assert_awaited_once()
    service.request_repo.update_by_request_id.assert_awaited_once_with(
        plan.request_id,
        {"status": "pending"},
    )


def test_report_transition_rejects_terminal_rewrites_and_wrong_success_size() -> None:
    service = object.__new__(TransferService)
    success = TransferReportCreate(
        participant_id="consumer-a",
        bytes_transferred=100,
        success=True,
    )
    assert service._report_mode(SimpleNamespace(status="running", requested_length=100), success) == "finalize"
    assert service._report_mode(SimpleNamespace(status="completed", requested_length=100), success) == "record_only"

    for status in ("cancelled", "failed", "paused"):
        with pytest.raises(ValueError, match=status):
            service._report_mode(SimpleNamespace(status=status, requested_length=100), success)
    with pytest.raises(ValueError, match="requested length"):
        service._report_mode(
            SimpleNamespace(status="running", requested_length=101),
            success,
        )


@pytest.mark.asyncio
async def test_completed_chunk_progress_is_idempotent() -> None:
    now = datetime.utcnow()
    plan = SimpleNamespace(
        status="completed",
        claimed_by="worker-a",
        selected_providers_json='[{"provider_id":"provider-a","endpoint_candidates":[]}]',
    )
    chunk = SimpleNamespace(
        id=1,
        chunk_id="chunk-a",
        plan_id="plan-a",
        ordinal=0,
        offset=0,
        length=10,
        sha256=None,
        provider_id="provider-a",
        alternate_provider_ids_json="[]",
        status="completed",
        bytes_completed=10,
        attempt_count=0,
        max_attempts=3,
        error_code=None,
        error_message=None,
        created_at=now,
        updated_at=now,
        started_at=now,
        completed_at=now,
    )
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(get_by_plan_id_for_update=AsyncMock(return_value=plan))
    service.chunk_repo = SimpleNamespace(
        get_by_chunk_id=AsyncMock(return_value=chunk),
        update_progress=AsyncMock(),
    )

    result = await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        TransferChunkProgressCreate(
                worker_id="worker-a",
                bytes_completed=10,
                status="completed",
                attempt_scope="chunk",
                attempt_id="attempt-provider-a-0001",
                provider_id="provider-a",
                resumed=True,
        ),
    )

    assert result.status == "completed"
    service.chunk_repo.update_progress.assert_not_awaited()


@pytest.mark.asyncio
async def test_last_chunk_waits_for_success_report_before_plan_completion() -> None:
    now = datetime.utcnow()
    plan = SimpleNamespace(
        status="running",
        claimed_by="worker-a",
        lease_expires_at=now + timedelta(minutes=10),
        requested_length=10,
        request_id="request-a",
        selected_providers_json=(
            '[{"provider_id":"provider-a","endpoint_candidates":[{"url":"https://provider-a.test/file"}]}]'
        ),
    )
    pending = SimpleNamespace(
        id=1,
        chunk_id="chunk-a",
        plan_id="plan-a",
        ordinal=0,
        offset=0,
        length=10,
        sha256=None,
        provider_id="provider-a",
        alternate_provider_ids_json="[]",
        status="pending",
        bytes_completed=0,
        attempt_count=0,
        max_attempts=3,
        error_code=None,
        error_message=None,
        created_at=now,
        updated_at=now,
        started_at=None,
        completed_at=None,
    )
    completed = SimpleNamespace(**{**pending.__dict__, "status": "completed", "bytes_completed": 10})
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(),
    )
    service.chunk_repo = SimpleNamespace(
        get_by_chunk_id=AsyncMock(return_value=pending),
        update_progress=AsyncMock(return_value=completed),
        progress_for_plan=AsyncMock(return_value=(10, 1, 1)),
    )
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())

    result = await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        TransferChunkProgressCreate(
            worker_id="worker-a",
            bytes_completed=10,
            status="completed",
            attempt_scope="chunk",
            attempt_id="attempt-provider-a-0002",
            provider_id="provider-a",
            endpoint_candidate_index=0,
        ),
    )

    assert result.status == "completed"
    plan_values = service.plan_repo.update_by_plan_id.await_args.args[1]
    assert plan_values["progress_bytes"] == 10
    assert plan_values["lease_expires_at"] == plan.lease_expires_at
    assert "status" not in plan_values
    service.request_repo.update_by_request_id.assert_not_awaited()


@pytest.mark.asyncio
async def test_endpoint_failure_does_not_change_chunk_progress_or_retry_budget() -> None:
    now = datetime.utcnow()
    plan = SimpleNamespace(
        status="running",
        claimed_by="worker-a",
        lease_expires_at=now + timedelta(minutes=10),
        selected_providers_json=json.dumps(
            [
                {
                    "provider_id": "provider-a",
                    "endpoint_candidates": [
                        {"url": "https://provider-a.test/one"},
                        {"url": "https://provider-a.test/two"},
                    ],
                }
            ]
        ),
    )
    chunk = SimpleNamespace(
        id=1,
        chunk_id="chunk-a",
        plan_id="plan-a",
        ordinal=0,
        offset=0,
        length=4096,
        sha256="a" * 64,
        provider_id="provider-a",
        alternate_provider_ids_json="[]",
        status="pending",
        bytes_completed=1024,
        attempt_count=1,
        max_attempts=3,
        error_code=None,
        error_message=None,
        created_at=now,
        updated_at=now,
        started_at=now,
        completed_at=None,
    )
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(),
    )
    service.chunk_repo = SimpleNamespace(
        get_by_chunk_id=AsyncMock(return_value=chunk),
        update_progress=AsyncMock(),
    )

    result = await service.update_chunk_progress(
        "plan-a",
        "chunk-a",
        TransferChunkProgressCreate(
            worker_id="worker-a",
            bytes_completed=0,
            status="failed",
            attempt_scope="endpoint",
            attempt_id="attempt-provider-a-0003",
            provider_id="provider-a",
            endpoint_candidate_index=0,
            error_code="connection_reset",
        ),
    )

    assert result.bytes_completed == 1024
    assert result.attempt_count == 1
    assert result.provider_id == "provider-a"
    service.chunk_repo.update_progress.assert_not_awaited()
    service.plan_repo.update_by_plan_id.assert_not_awaited()


@pytest.mark.asyncio
async def test_success_report_requires_completed_chunks_and_rewards_only_actual_provider() -> None:
    now = datetime.utcnow()
    content_hash = f"sha256:{'a' * 64}"
    plan = SimpleNamespace(
        plan_id="plan-a",
        request_id="request-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        status="running",
        requested_offset=0,
        requested_length=20,
        total_bytes=20,
        selected_providers_json=json.dumps(
            [{"provider_id": "provider-a"}, {"provider_id": "provider-b"}]
        ),
    )
    chunks = [
        SimpleNamespace(
            chunk_id=f"chunk-{index}",
            status="completed",
            bytes_completed=10,
            length=10,
            sha256=None,
            provider_id="provider-b",
        )
        for index in range(2)
    ]
    metadata = {
        "content_hash": content_hash,
        "actual_hash": content_hash,
        "full_hash_verified": True,
        "partial_range": False,
        "verification": "full_hash",
        "verified_chunk_count": 0,
        "chunk_count": 2,
        "range": {"offset": 0, "length": 20, "total_bytes": 20},
        "providers_used": {"chunk-0": "provider-b", "chunk-1": "provider-b"},
        "providers_failed": ["provider-a"],
    }
    payload = TransferReportCreate(
        plan_id="plan-a",
        participant_id="consumer-a",
        bytes_transferred=20,
        success=True,
        metadata_json=json.dumps(metadata),
    )
    report_row = SimpleNamespace(
        id=1,
        report_id="report-a",
        plan_id="plan-a",
        participant_id="consumer-a",
        bytes_transferred=20,
        duration_ms=None,
        avg_mbps=None,
        success=True,
        error_code=None,
        metadata_json=payload.metadata_json,
        created_at=now,
    )
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(),
    )
    service.chunk_repo = SimpleNamespace(list_for_plan=AsyncMock(return_value=chunks))
    service.report_repo = SimpleNamespace(create=AsyncMock(return_value=report_row))
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
    service.inventory_repo = SimpleNamespace(
        get_for_provider_content=AsyncMock(return_value=SimpleNamespace(failure_count=0)),
        mark_failure=AsyncMock(),
        mark_success=AsyncMock(),
    )
    service.reputation_repo = SimpleNamespace(
        mark_failure=AsyncMock(),
        mark_success=AsyncMock(),
    )
    service._require_plan_manifest_access = AsyncMock()
    service._require_plan_data_plane = AsyncMock()

    result = await service.create_report("plan-a", payload)

    assert result.success is True
    service.inventory_repo.mark_success.assert_awaited_once_with("provider-b", content_hash)
    service.reputation_repo.mark_success.assert_awaited_once_with("provider-b")
    service.inventory_repo.mark_failure.assert_awaited_once()
    assert service.inventory_repo.mark_failure.await_args.args[:2] == (
        "provider-a",
        content_hash,
    )
    service.reputation_repo.mark_failure.assert_awaited_once_with("provider-a")
    assert all(
        call.args[0] != "provider-a"
        for call in service.inventory_repo.mark_success.await_args_list
    )
    service.plan_repo.update_by_plan_id.assert_awaited_once()


@pytest.mark.asyncio
async def test_success_report_cannot_complete_unverified_chunks() -> None:
    now = datetime.utcnow()
    content_hash = f"sha256:{'b' * 64}"
    plan = SimpleNamespace(
        plan_id="plan-a",
        request_id="request-a",
        consumer_id="consumer-a",
        content_hash=content_hash,
        status="running",
        requested_offset=0,
        requested_length=10,
        total_bytes=10,
        selected_providers_json='[{"provider_id":"provider-a"}]',
    )
    chunk = SimpleNamespace(
        chunk_id="chunk-0",
        status="pending",
        bytes_completed=0,
        length=10,
        sha256=None,
        provider_id="provider-a",
    )
    payload = TransferReportCreate(
        plan_id="plan-a",
        participant_id="consumer-a",
        bytes_transferred=10,
        success=True,
        metadata_json=json.dumps(
            {
                "content_hash": content_hash,
                "actual_hash": content_hash,
                "full_hash_verified": True,
                "partial_range": False,
                "verification": "full_hash",
                "chunk_count": 1,
                "range": {"offset": 0, "length": 10, "total_bytes": 10},
                "providers_used": {"chunk-0": "provider-a"},
            }
        ),
    )
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(get_by_plan_id_for_update=AsyncMock(return_value=plan))
    service.chunk_repo = SimpleNamespace(list_for_plan=AsyncMock(return_value=[chunk]))
    service.report_repo = SimpleNamespace(create=AsyncMock())
    service._require_plan_manifest_access = AsyncMock()
    service._require_plan_data_plane = AsyncMock()

    with pytest.raises(ValueError, match="every chunk"):
        await service.create_report("plan-a", payload)

    service.report_repo.create.assert_not_awaited()


def test_provider_catalog_does_not_follow_symlinks_outside_export_root(tmp_path: Path) -> None:
    export_root = tmp_path / "shared"
    export_root.mkdir()
    (export_root / "inside.bin").write_bytes(b"inside")
    outside = tmp_path / "outside-secret.bin"
    outside.write_bytes(b"outside-secret")
    (export_root / "linked-secret.bin").symlink_to(outside)

    catalog = FileCatalog(export_root)
    catalog.refresh()

    manifests = catalog.manifests()
    assert [item["file_name"] for item in manifests] == ["inside.bin"]


def test_provider_catalog_publishes_hashes_for_resumable_chunks(tmp_path: Path) -> None:
    chunk = b"a" * (4 * 1024 * 1024)
    tail = b"tail" * 257
    payload = chunk + chunk + tail
    (tmp_path / "resumable.bin").write_bytes(payload)

    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    manifest = catalog.manifests()[0]
    hashes = json.loads(manifest["chunk_hashes_json"])

    assert manifest["chunk_size"] == 4 * 1024 * 1024
    assert hashes == [
        hashlib.sha256(chunk).hexdigest(),
        hashlib.sha256(chunk).hexdigest(),
        hashlib.sha256(tail).hexdigest(),
    ]


def test_provider_catalog_reuses_unchanged_file_record_without_rehashing(tmp_path: Path) -> None:
    source = tmp_path / "stable.bin"
    source.write_bytes(b"stable-catalog-payload" * 128)
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    original = next(iter(catalog.records.values()))

    with patch(
        "app.agent.provider_server.hash_stream_with_chunks",
        side_effect=AssertionError("unchanged file was rehashed"),
    ):
        catalog.refresh()

    assert next(iter(catalog.records.values())) is original


def test_provider_catalog_keeps_500_gib_within_verifiable_chunk_budget(
    tmp_path: Path,
) -> None:
    size_bytes = 500 * 1024 * 1024 * 1024
    chunk_size = catalog_chunk_size(size_bytes)
    chunk_count = (size_bytes + chunk_size - 1) // chunk_size

    assert chunk_size <= MAX_CHUNK_SIZE
    assert chunk_count <= MAX_CATALOG_CHUNKS

    logical_file = tmp_path / "logical-500g.bin"
    descriptor = os.open(logical_file, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.ftruncate(descriptor, size_bytes)
    finally:
        os.close(descriptor)
    observed: dict[str, object] = {}

    def fake_hash(handle, *, chunk_size: int, collect_chunks: bool):
        observed.update(chunk_size=chunk_size, collect_chunks=collect_chunks)
        return "sha256:" + "f" * 64, ("e" * 64,)

    with patch("app.agent.provider_server.hash_stream_with_chunks", side_effect=fake_hash):
        catalog = FileCatalog(tmp_path)
        catalog.refresh()

    assert observed == {"chunk_size": chunk_size, "collect_chunks": True}
    assert catalog.manifests()[0]["chunk_hashes_json"] is not None


def test_provider_rejects_file_swapped_to_symlink_after_catalog_refresh(tmp_path: Path) -> None:
    export_root = tmp_path / "shared"
    export_root.mkdir()
    exported = export_root / "payload.bin"
    exported.write_bytes(b"authorized-content")
    outside = tmp_path / "outside-secret.bin"
    outside.write_bytes(b"must-not-be-served")
    catalog = FileCatalog(export_root)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    exported.unlink()
    exported.symlink_to(outside)

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        build_handler(catalog, token="static-test-token"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}",
            headers={"Authorization": "Bearer static-test-token"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(request, timeout=5)
        assert exc_info.value.code == 409
        assert b"must-not-be-served" not in exc_info.value.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_provider_content_disposition_cannot_inject_file_name_headers(tmp_path: Path) -> None:
    file_name = 'payload\r\nX-Injected: yes".bin'
    (tmp_path / file_name).write_bytes(b"safe-header")
    catalog = FileCatalog(tmp_path)
    catalog.refresh()
    content_hash = catalog.manifests()[0]["content_hash"]

    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        build_handler(catalog, token="static-test-token"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/agent/files/{content_hash}",
            headers={"Authorization": "Bearer static-test-token"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            disposition = response.headers["Content-Disposition"]
            assert response.read() == b"safe-header"
        assert "\r" not in disposition and "\n" not in disposition
        assert response.headers.get("X-Injected") is None
        assert "%0D%0AX-Injected%3A%20yes%22.bin" in disposition
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_provider_control_sync_never_redirects_node_credentials() -> None:
    target_tokens: list[str | None] = []

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class CaptureHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            target_tokens.append(self.headers.get("X-Node-Token"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, fmt: str, *args) -> None:
            return

    target = ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
    target_thread = threading.Thread(target=target.serve_forever, daemon=True)
    target_thread.start()
    target_url = f"http://127.0.0.1:{target.server_address[1]}/capture"

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(302)
            self.send_header("Location", target_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, fmt: str, *args) -> None:
            return

    redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
    redirect_thread.start()
    try:
        with pytest.raises(SyncError, match="HTTP 302"):
            provider_request_json(
                "POST",
                f"http://127.0.0.1:{redirect.server_address[1]}/redirect",
                {"content_hash": "sha256:" + "a" * 64},
                node_token="provider-secret",
            )
        assert target_tokens == []
    finally:
        redirect.shutdown()
        redirect.server_close()
        redirect_thread.join(timeout=5)
        target.shutdown()
        target.server_close()
        target_thread.join(timeout=5)


def test_remote_manifest_auth_is_direct_and_bounded() -> None:
    observed_tokens: list[str | None] = []
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class ManifestHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            observed_tokens.append(self.headers.get("Authorization"))
            body = json.dumps([{"content_hash": "sha256:" + "b" * 64}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ManifestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = load_remote_manifests(
            f"http://127.0.0.1:{server.server_address[1]}/agent/manifest",
            manifest_token="manifest-only-secret",
        )
        assert payload == [{"content_hash": "sha256:" + "b" * 64}]
        assert observed_tokens == ["Bearer manifest-only-secret"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_provider_endpoint_advertisement_is_not_consumer_transport_authority() -> None:
    content_hash = "sha256:" + "a" * 64
    overlay_endpoint = endpoint_for_content("http://100.96.0.2:18080", content_hash)
    ipv6_endpoint = endpoint_for_content(
        "http://[fd7a:115c:a1e0::2]:18080", content_hash
    )

    assert is_safe_provider_endpoint_advertisement(overlay_endpoint)
    assert is_safe_provider_endpoint_advertisement(ipv6_endpoint)
    assert not is_safe_data_endpoint(overlay_endpoint)
    assert data_endpoint_transport_security(overlay_endpoint) == "unprotected"
    assert is_safe_provider_endpoint_advertisement(
        f"https://provider.example/agent/files/{content_hash}"
    )
    assert is_safe_provider_endpoint_advertisement(
        f"http://127.0.0.1:18080/agent/files/{content_hash}"
    )

    for base in (
        "http://provider.mesh.internal:18080",
        "http://203.0.113.20:18080",
        "http://10.0.0.20:18080",
        "http://user:secret@100.96.0.2:18080",
        "http://100.96.0.2:18080?token=secret",
    ):
        with pytest.raises(SyncError, match="advertisement"):
            endpoint_for_content(base, content_hash)


def test_provider_sync_reuses_existing_manifest_before_trying_to_create_it() -> None:
    manifest = {
        "content_hash": "sha256:" + "c" * 64,
        "size_bytes": 123,
        "file_name": "replica.bin",
    }
    with patch(
        "app.agent.provider_sync.request_json",
        return_value={"inventory_id": "inv-existing"},
    ) as request:
        result = sync_manifests(
            [manifest],
            control_url="https://control.example/api",
            provider_id="provider-b",
            endpoint_base="http://100.96.0.2:18080",
            node_token="provider-token",
        )

    assert result["items"][0]["manifest_action"] == "reused"
    assert result["items"][0]["manifest"] is None
    assert request.call_count == 1
    assert request.call_args.args[1].endswith("/providers/provider-b/inventory")


def test_provider_sync_creates_manifest_only_after_inventory_not_found() -> None:
    manifest = {
        "content_hash": "sha256:" + "d" * 64,
        "size_bytes": 456,
        "file_name": "first.bin",
    }
    with patch(
        "app.agent.provider_sync.request_json",
        side_effect=[
            SyncError("inventory missing", status_code=404),
            {"content_hash": manifest["content_hash"]},
            {"inventory_id": "inv-first"},
        ],
    ) as request:
        result = sync_manifests(
            [manifest],
            control_url="https://control.example/api",
            provider_id="provider-a",
            endpoint_base="http://100.96.0.3:18080",
            node_token="provider-token",
        )

    assert result["items"][0]["manifest_action"] == "created"
    assert request.call_count == 3
    assert request.call_args_list[0].args[1].endswith("/providers/provider-a/inventory")
    assert request.call_args_list[1].args[1].endswith("/files/manifests")
    assert request.call_args_list[2].args[1].endswith("/providers/provider-a/inventory")


def test_provider_sync_does_not_bypass_inventory_authorization_failure() -> None:
    with patch(
        "app.agent.provider_sync.request_json",
        side_effect=SyncError("forbidden", status_code=403),
    ) as request:
        with pytest.raises(SyncError, match="forbidden"):
            sync_manifests(
                [{"content_hash": "sha256:" + "e" * 64, "size_bytes": 1}],
                control_url="https://control.example/api",
                provider_id="provider-a",
                endpoint_base="http://100.96.0.3:18080",
                node_token="provider-token",
            )
    assert request.call_count == 1
