from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.core.db import Base
from app.core.enums import NodeStatus
from app.models.network import NetworkEnrollmentORM, NetworkIdentityORM
from app.models.node import NodeORM
from app.repositories.network_repo import NetworkRepository
from app.services.network_identity_reconciliation import (
    NetworkIdentityReconciliationError,
    NetworkIdentityReconciliationService,
)
from app.services.overlay_service import OverlayNode, OverlayUnavailableError


def _provider_node(
    node_id: str,
    *,
    tags: list[str] | None = None,
    addresses: list[str] | None = None,
    expiry: str | None = None,
) -> OverlayNode:
    return OverlayNode(
        id=node_id,
        name=f"provider-{node_id}",
        given_name=f"provider-{node_id}",
        user_id="1",
        user="operator",
        ip_addresses=addresses or [f"100.64.0.{node_id}"],
        online=True,
        last_seen="2026-07-22T03:00:00Z",
        expiry=expiry or "2027-07-22T03:00:00Z",
        created_at="2026-07-22T02:00:00Z",
        tags=tags or ["tag:compute"],
        pre_auth_key_id="17",
        register_method="AUTH_KEY",
    )


@pytest_asyncio.fixture
async def identity_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session = async_sessionmaker(engine, expire_on_commit=False)()
    now = datetime(2026, 7, 22, 3, 0, 0)
    session.add(
        NodeORM(
            node_id="node-a",
            name="node-a",
            ip_address="192.0.2.10",
            region="test",
            status=NodeStatus.HEALTHY,
        )
    )
    session.add(
        NetworkIdentityORM(
            identity_id="nid-a",
            node_id="node-a",
            provider="headscale",
            provider_node_id="10",
            dns_name="old-name",
            addresses_json='["100.64.0.9"]',
            state="bound",
            bound_at=now,
            last_seen_at=now,
            metadata_json=json.dumps(
                {
                    "register_method": "AUTH_KEY",
                    "tags": ["tag:compute"],
                    "trust_domain": "default",
                    "trust_domain_source": "control_plane",
                }
            ),
        )
    )
    session.add(
        NetworkEnrollmentORM(
            enrollment_id="nenr-a",
            node_id="node-a",
            provider="headscale",
            provider_key_id="17",
            binding_token_hash="a" * 64,
            state="bound",
            expires_at=now + timedelta(minutes=15),
            identity_id="nid-a",
            completed_at=now,
        )
    )
    await session.commit()
    try:
        yield session, now
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_reconciler_refreshes_exact_identity_and_never_adopts_unknown_node(identity_db) -> None:
    session, now = identity_db
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(revoke_identity=AsyncMock())
    overlay = SimpleNamespace(
        list_nodes=AsyncMock(
            return_value=[
                _provider_node("10", addresses=["100.64.0.10"]),
                _provider_node("99", addresses=["100.64.0.99"]),
            ]
        )
    )
    service = NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        overlay,
        now=lambda: now,
    )

    report = await service.reconcile()

    identity = await session.scalar(
        select(NetworkIdentityORM).where(NetworkIdentityORM.identity_id == "nid-a")
    )
    assert identity is not None
    assert json.loads(identity.addresses_json) == ["100.64.0.10"]
    assert identity.dns_name == "provider-10"
    assert report["managed_identities"] == 1
    assert report["unmanaged_provider_nodes"] == 1
    assert await session.scalar(select(func.count()).select_from(NetworkIdentityORM)) == 1
    lifecycle.revoke_identity.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciler_requires_two_minute_missing_grace_before_lifecycle(identity_db) -> None:
    session, now = identity_db
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(revoke_identity=AsyncMock())
    overlay = SimpleNamespace(list_nodes=AsyncMock(return_value=[]))

    first = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        overlay,
        now=lambda: now,
    ).reconcile()
    assert first["missing_within_grace"] == 1
    lifecycle.revoke_identity.assert_not_awaited()

    lifecycle.revoke_identity.return_value = SimpleNamespace(
        status=SimpleNamespace(value="completed")
    )
    second = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        overlay,
        now=lambda: now + timedelta(seconds=121),
    ).reconcile()
    assert second["drift_detected"] == 1
    assert second["revoked"] == 1
    lifecycle.revoke_identity.assert_awaited_once()
    assert lifecycle.revoke_identity.await_args.kwargs["actor"] == (
        "system:network-identity-reconciler"
    )


@pytest.mark.asyncio
async def test_reconciler_sends_tag_drift_through_durable_lifecycle(identity_db) -> None:
    session, now = identity_db
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(
        revoke_identity=AsyncMock(
            return_value=SimpleNamespace(status=SimpleNamespace(value="completed"))
        )
    )
    overlay = SimpleNamespace(
        list_nodes=AsyncMock(return_value=[_provider_node("10", tags=["tag:relay"])])
    )

    report = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        overlay,
        now=lambda: now,
    ).reconcile()

    assert report["drift_detected"] == 1
    assert report["revoked"] == 1
    assert "provider_tags_drift" in lifecycle.revoke_identity.await_args.kwargs[
        "idempotency_key"
    ]


@pytest.mark.asyncio
async def test_reconciler_does_not_mutate_on_provider_inventory_failure(identity_db) -> None:
    session, now = identity_db
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(revoke_identity=AsyncMock())
    overlay = SimpleNamespace(
        list_nodes=AsyncMock(side_effect=OverlayUnavailableError())
    )

    with pytest.raises(NetworkIdentityReconciliationError):
        await NetworkIdentityReconciliationService(
            repository,
            lifecycle,
            overlay,
            now=lambda: now,
        ).reconcile()
    lifecycle.revoke_identity.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciler_revokes_provider_identity_that_reappears_after_local_revoke(
    identity_db,
) -> None:
    session, now = identity_db
    identity = await session.scalar(
        select(NetworkIdentityORM).where(NetworkIdentityORM.identity_id == "nid-a")
    )
    assert identity is not None
    identity.state = "revoked"
    identity.revoked_at = now - timedelta(minutes=1)
    enrollment = await session.scalar(
        select(NetworkEnrollmentORM).where(
            NetworkEnrollmentORM.enrollment_id == "nenr-a"
        )
    )
    assert enrollment is not None
    enrollment.state = "revoked"
    await session.commit()
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(
        revoke_identity=AsyncMock(
            return_value=SimpleNamespace(status=SimpleNamespace(value="completed"))
        )
    )
    overlay = SimpleNamespace(list_nodes=AsyncMock(return_value=[_provider_node("10")]))

    report = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        overlay,
        now=lambda: now,
    ).reconcile()

    assert report["drift_detected"] == 1
    assert report["revoked"] == 1
    key = lifecycle.revoke_identity.await_args.kwargs["idempotency_key"]
    assert "provider_identity_active_after_revoke" in key


@pytest.mark.asyncio
async def test_reconciler_rejects_provider_preauth_key_drift(identity_db) -> None:
    session, now = identity_db
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(
        revoke_identity=AsyncMock(
            return_value=SimpleNamespace(status=SimpleNamespace(value="completed"))
        )
    )
    provider_node = _provider_node("10")
    provider_node = OverlayNode(
        **{**provider_node.__dict__, "pre_auth_key_id": "unexpected-key"}
    )

    report = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        SimpleNamespace(list_nodes=AsyncMock(return_value=[provider_node])),
        now=lambda: now,
    ).reconcile()

    assert report["drift_detected"] == 1
    assert "provider_preauth_key_drift" in lifecycle.revoke_identity.await_args.kwargs[
        "idempotency_key"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duplicate", "expected_reason"),
    [
        (False, "identity_enrollment_evidence_missing"),
        (True, "identity_enrollment_evidence_duplicate"),
    ],
)
async def test_reconciler_fails_closed_on_missing_or_duplicate_enrollment_evidence(
    identity_db,
    duplicate: bool,
    expected_reason: str,
) -> None:
    session, now = identity_db
    enrollment = await session.scalar(
        select(NetworkEnrollmentORM).where(
            NetworkEnrollmentORM.enrollment_id == "nenr-a"
        )
    )
    assert enrollment is not None
    if duplicate:
        session.add(
            NetworkEnrollmentORM(
                enrollment_id="nenr-duplicate",
                node_id="node-a",
                provider="headscale",
                provider_key_id="18",
                binding_token_hash="b" * 64,
                state="bound",
                expires_at=now + timedelta(minutes=15),
                identity_id="nid-a",
                completed_at=now,
            )
        )
    else:
        enrollment.identity_id = None
    await session.commit()
    repository = NetworkRepository(session)
    repository.commit = session.commit  # type: ignore[method-assign]
    lifecycle = SimpleNamespace(
        revoke_identity=AsyncMock(
            return_value=SimpleNamespace(status=SimpleNamespace(value="completed"))
        )
    )

    report = await NetworkIdentityReconciliationService(
        repository,
        lifecycle,
        SimpleNamespace(list_nodes=AsyncMock(return_value=[_provider_node("10")])),
        now=lambda: now,
    ).reconcile()

    assert report["drift_detected"] == 1
    assert expected_reason in lifecycle.revoke_identity.await_args.kwargs[
        "idempotency_key"
    ]
