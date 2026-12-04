"""File-manifest ACL and transfer gate contracts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.api.routes import transfers
from app.core.db import Base
from app.core.enums import NodeStatus
from app.core.principal import NodePrincipal
from app.models.enterprise_access import DevicePostureAttestationORM
from app.models.file import FileManifestCreate, ProviderInventoryCreate
from app.models.network import NetworkIdentityORM
from app.models.node import NodeORM
from app.models.transfer import (
    TransferChunkProgressCreate,
    TransferPlanActionCreate,
    TransferPlanClaimCreate,
    TransferReportCreate,
    TransferRequestCreate,
)
from app.repositories.enterprise_access_repo import EnterpriseAccessRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.enterprise_access_service import EnterpriseAccessService
from app.services.file_access_service import (
    AuthoritativeManifestAccessService,
    TransferAuthorizationError,
)
from app.services.file_service import FileService
from app.services.transfer_service import TransferService


def _manifest(
    *,
    owner: str = "node:owner-node",
    trust_domain: str = "default",
    allowed: list[str] | None = None,
    required_posture: dict | None = None,
):
    return SimpleNamespace(
        content_hash="sha256:" + "a" * 64,
        owner_principal=owner,
        trust_domain=trust_domain,
        allowed_principals_json=json.dumps(allowed or []),
        required_posture_json=json.dumps(required_posture or {}),
    )


@pytest.mark.asyncio
async def test_authoritative_file_access_binds_principal_identity_domain_and_posture() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session = async_sessionmaker(engine, expire_on_commit=False)()
    now = datetime.utcnow().replace(microsecond=0)
    try:
        session.add_all(
            [
                NodeORM(node_id="owner-node", name="owner", ip_address="192.0.2.1", region="test", status=NodeStatus.HEALTHY),
                NodeORM(node_id="shared-node", name="shared", ip_address="192.0.2.2", region="test", status=NodeStatus.HEALTHY),
                NodeORM(node_id="no-identity", name="missing", ip_address="192.0.2.3", region="test", status=NodeStatus.HEALTHY),
                NodeORM(node_id="forged-domain", name="forged", ip_address="192.0.2.4", region="test", status=NodeStatus.HEALTHY),
                NetworkIdentityORM(
                    identity_id="identity-owner",
                    node_id="owner-node",
                    provider="headscale",
                    provider_node_id="1",
                    addresses_json='["100.64.0.1"]',
                    metadata_json="{}",
                    state="bound",
                    bound_at=now,
                    last_seen_at=now,
                ),
                NetworkIdentityORM(
                    identity_id="identity-shared",
                    node_id="shared-node",
                    provider="headscale",
                    provider_node_id="2",
                    addresses_json='["100.64.0.2"]',
                    metadata_json='{"trust_domain":"corp.example","trust_domain_source":"control_plane"}',
                    state="bound",
                    bound_at=now,
                    last_seen_at=now,
                ),
                NetworkIdentityORM(
                    identity_id="identity-forged",
                    node_id="forged-domain",
                    provider="headscale",
                    provider_node_id="3",
                    addresses_json='["100.64.0.3"]',
                    metadata_json='{"trust_domain":"corp.example"}',
                    state="bound",
                    bound_at=now,
                    last_seen_at=now,
                ),
            ]
        )
        await session.flush()
        enterprise = EnterpriseAccessService(
            EnterpriseAccessRepository(session),
            NetworkRepository(session),
            NodeRepository(session),
        )
        authorizer = AuthoritativeManifestAccessService(enterprise)

        await authorizer.require_access(_manifest(), "owner-node", now=now)
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_access(_manifest(), "no-identity", now=now)
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_access(
                _manifest(allowed=["node:shared-node"]),
                "shared-node",
                now=now,
            )
        await authorizer.require_access(
            _manifest(
                trust_domain="corp.example",
                allowed=["node:shared-node"],
            ),
            "shared-node",
            now=now,
        )
        # Replica providers need domain membership, not consumer ACL grants.
        await authorizer.require_domain_membership(
            _manifest(trust_domain="corp.example"),
            "shared-node",
            now=now,
        )
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_domain_membership(
                _manifest(trust_domain="corp.example"),
                "owner-node",
                now=now,
            )
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_access(
                _manifest(
                    trust_domain="corp.example",
                    allowed=["node:forged-domain"],
                ),
                "forged-domain",
                now=now,
            )
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_access(
                _manifest(trust_domain="corp.example"),
                "owner-node",
                now=now,
            )

        posture_manifest = _manifest(required_posture={"disk_encrypted": True})
        with pytest.raises(TransferAuthorizationError):
            await authorizer.require_access(posture_manifest, "owner-node", now=now)
        session.add(
            DevicePostureAttestationORM(
                attestation_id="attestation-owner",
                issuer="test-mdm",
                node_id="owner-node",
                identity_id="identity-owner",
                sequence=1,
                claims_json='{"disk_encrypted":true}',
                observed_at=now,
                expires_at=now + timedelta(minutes=5),
                received_at=now,
            )
        )
        await session.flush()
        await authorizer.require_access(posture_manifest, "owner-node", now=now)
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_file_service_defaults_new_manifest_to_owner_only() -> None:
    repository = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=None),
        upsert_manifest=AsyncMock(),
    )

    async def persist(values):
        return SimpleNamespace(
            **values,
            id=1,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )

    repository.upsert_manifest.side_effect = persist
    service = object.__new__(FileService)
    service.manifest_repo = repository
    response = await service.upsert_manifest(
        FileManifestCreate(
            content_hash="sha256:" + "b" * 64,
            size_bytes=12,
            created_by="owner-node",
        )
    )
    assert response.owner_principal == "node:owner-node"
    assert response.trust_domain == "default"
    assert response.allowed_principals_json == "[]"
    assert response.required_posture_json == "{}"


@pytest.mark.asyncio
async def test_file_service_node_owner_cannot_reassign_manifest_policy() -> None:
    existing = SimpleNamespace(
        content_hash="sha256:" + "d" * 64,
        owner_principal="node:owner-node",
        trust_domain="default",
        allowed_principals_json="[]",
        required_posture_json="{}",
    )
    repository = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=existing),
        upsert_manifest=AsyncMock(),
    )
    service = object.__new__(FileService)
    service.manifest_repo = repository

    with pytest.raises(PermissionError):
        await service.upsert_manifest(
            FileManifestCreate(
                content_hash=existing.content_hash,
                size_bytes=12,
                created_by="other-node",
                owner_principal="node:other-node",
            ),
            actor_node_id="other-node",
        )
    repository.upsert_manifest.assert_not_awaited()

    with pytest.raises(PermissionError):
        await service.upsert_manifest(
            FileManifestCreate(
                content_hash=existing.content_hash,
                size_bytes=12,
                created_by="owner-node",
                trust_domain="corp.example",
            ),
            actor_node_id="owner-node",
        )
    repository.upsert_manifest.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_inventory_requires_authoritative_domain_membership() -> None:
    manifest = _manifest()
    service = object.__new__(FileService)
    service.node_repo = SimpleNamespace(
        get_by_node_id=AsyncMock(return_value=SimpleNamespace(node_id="provider-node"))
    )
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.inventory_repo = SimpleNamespace(
        get_for_provider_content=AsyncMock(),
        upsert_inventory=AsyncMock(),
    )
    service.manifest_access_authorizer = SimpleNamespace(
        require_domain_membership=AsyncMock(
            side_effect=TransferAuthorizationError("wrong domain")
        )
    )

    with pytest.raises(TransferAuthorizationError):
        await service.declare_inventory(
            "provider-node",
            ProviderInventoryCreate(content_hash=manifest.content_hash),
            actor_node_id="provider-node",
        )
    service.inventory_repo.upsert_inventory.assert_not_awaited()


@pytest.mark.asyncio
async def test_request_plan_and_claim_fail_before_mutation_when_access_is_denied() -> None:
    denial = TransferAuthorizationError()
    manifest = _manifest()
    request = SimpleNamespace(
        request_id="request-denied",
        consumer_id="consumer-node",
        content_hash=manifest.content_hash,
        status="pending",
    )
    plan = SimpleNamespace(
        plan_id="plan-denied",
        request_id=request.request_id,
        consumer_id=request.consumer_id,
        content_hash=request.content_hash,
        status="active",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    service = object.__new__(TransferService)
    service.node_repo = SimpleNamespace(get_by_node_id=AsyncMock(return_value=object()))
    service.manifest_repo = SimpleNamespace(get_by_content_hash=AsyncMock(return_value=manifest))
    service.manifest_access_authorizer = SimpleNamespace(
        require_access=AsyncMock(side_effect=denial)
    )
    service.request_repo = SimpleNamespace(
        create=AsyncMock(),
        get_by_request_id=AsyncMock(return_value=request),
    )
    service.plan_repo = SimpleNamespace(
        get_by_plan_id=AsyncMock(return_value=plan),
        claim=AsyncMock(),
    )
    service._refreshed_auth_tokens = AsyncMock()

    with pytest.raises(TransferAuthorizationError):
        await service.create_request(
            TransferRequestCreate(
                consumer_id=request.consumer_id,
                content_hash=request.content_hash,
            ),
            auto_plan=False,
        )
    service.request_repo.create.assert_not_awaited()

    with pytest.raises(TransferAuthorizationError):
        await service.create_download_plan(request.request_id)
    service.plan_repo.claim.assert_not_awaited()

    with pytest.raises(TransferAuthorizationError):
        await service.claim_plan(plan.plan_id, worker_id="worker-denied")
    service._refreshed_auth_tokens.assert_not_awaited()
    service.plan_repo.claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_persisted_plan_rechecks_provider_domain_before_token_issuance() -> None:
    manifest = _manifest()
    plan = SimpleNamespace(
        plan_id="plan-provider-revoked",
        consumer_id="consumer-node",
        content_hash=manifest.content_hash,
        selected_providers_json=json.dumps([{"provider_id": "provider-node"}]),
        status="active",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    service = object.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(
        get_by_content_hash=AsyncMock(return_value=manifest)
    )
    service.manifest_access_authorizer = SimpleNamespace(
        require_access=AsyncMock(return_value=None),
        require_domain_membership=AsyncMock(
            side_effect=TransferAuthorizationError("provider identity revoked")
        ),
    )
    service.plan_repo = SimpleNamespace(
        get_by_plan_id=AsyncMock(return_value=plan),
        claim=AsyncMock(),
    )
    service._refreshed_auth_tokens = AsyncMock()

    with pytest.raises(TransferAuthorizationError):
        await service.claim_plan(plan.plan_id, worker_id="worker-a")
    service.manifest_access_authorizer.require_domain_membership.assert_awaited_once_with(
        manifest,
        "provider-node",
    )
    service._refreshed_auth_tokens.assert_not_awaited()
    service.plan_repo.claim.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_routes_map_manifest_denial_to_generic_403() -> None:
    service = SimpleNamespace(
        create_request=AsyncMock(side_effect=TransferAuthorizationError("private reason")),
        get_plan=AsyncMock(
            return_value=SimpleNamespace(plan_id="plan-a", consumer_id="consumer-node")
        ),
        claim_plan=AsyncMock(side_effect=TransferAuthorizationError("private reason")),
    )
    principal = NodePrincipal(node_id="consumer-node")
    with pytest.raises(HTTPException) as request_error:
        await transfers.create_request(
            TransferRequestCreate(
                consumer_id="consumer-node",
                content_hash="sha256:" + "c" * 64,
            ),
            auto_plan=False,
            principal=principal,
            service=service,
        )
    assert request_error.value.status_code == 403
    assert request_error.value.detail == "Transfer data access denied"

    with pytest.raises(HTTPException) as claim_error:
        await transfers.claim_plan(
            "plan-a",
            TransferPlanClaimCreate(worker_id="worker-a"),
            principal=principal,
            service=service,
        )
    assert claim_error.value.status_code == 403
    assert claim_error.value.detail == "Transfer data access denied"


@pytest.mark.asyncio
async def test_existing_plan_paths_recheck_manifest_acl_before_data_access() -> None:
    """A revoked manifest grant blocks every persisted-plan data path."""
    manifest = _manifest()
    request = SimpleNamespace(
        request_id="request-revoked",
        consumer_id="consumer-node",
        content_hash=manifest.content_hash,
    )
    plan = SimpleNamespace(
        plan_id="plan-revoked",
        request_id=request.request_id,
        consumer_id=request.consumer_id,
        content_hash=manifest.content_hash,
        status="failed",
    )
    denied = AsyncMock(side_effect=TransferAuthorizationError("private reason"))
    service = object.__new__(TransferService)
    service.manifest_repo = SimpleNamespace(get_by_content_hash=AsyncMock(return_value=manifest))
    service.manifest_access_authorizer = SimpleNamespace(require_access=denied)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id=AsyncMock(return_value=plan),
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        list_for_request=AsyncMock(return_value=[plan]),
        list_for_consumer=AsyncMock(return_value=[plan]),
    )
    service.chunk_repo = SimpleNamespace(
        list_for_plan=AsyncMock(),
        get_by_chunk_id=AsyncMock(),
    )
    service.report_repo = SimpleNamespace(list_for_plan=AsyncMock())
    service.request_repo = SimpleNamespace(
        get_by_request_id=AsyncMock(return_value=request),
        update_by_request_id=AsyncMock(),
    )
    service.strategy_service = SimpleNamespace(active_weights=AsyncMock(return_value={}))
    service.provider_selector = SimpleNamespace(set_weight_multipliers=lambda _weights: None)

    calls = (
        service.get_plan("plan-revoked"),
        service.list_chunks_for_plan("plan-revoked"),
        service.list_plans_for_request(request.request_id),
        service.list_plans_for_consumer(request.consumer_id),
        service.update_chunk_progress(
            "plan-revoked",
            "chunk-revoked",
            TransferChunkProgressCreate(
                worker_id="worker",
                bytes_completed=0,
                status="in_progress",
                attempt_scope="chunk",
                attempt_id="attempt-provider-a-0001",
                provider_id="provider-a",
            ),
        ),
        service.apply_plan_action("plan-revoked", "cancel"),
        service.create_report(
            "plan-revoked",
            TransferReportCreate(
                participant_id=request.consumer_id,
                bytes_transferred=0,
                success=False,
                error_code="revoked",
            ),
        ),
        service.list_reports_for_plan("plan-revoked"),
        service.retry_failed_plan("plan-revoked"),
        service.list_candidate_providers(request.request_id),
    )
    for call in calls:
        with pytest.raises(TransferAuthorizationError):
            await call

    assert denied.await_count == len(calls)
    service.chunk_repo.list_for_plan.assert_not_awaited()
    service.chunk_repo.get_by_chunk_id.assert_not_awaited()
    service.report_repo.list_for_plan.assert_not_awaited()
    service.request_repo.update_by_request_id.assert_not_awaited()


def test_overview_plan_response_never_contains_provider_bearer_tokens() -> None:
    plan = SimpleNamespace(
        id=1,
        plan_id="plan-redacted",
        request_id="request-redacted",
        consumer_id="consumer-node",
        content_hash="sha256:" + "e" * 64,
        selected_providers_json="[]",
        chunks_json="[]",
        auth_tokens_json='{"provider":{"token":"secret-bearer"}}',
        strategy="single_provider",
        total_bytes=0,
        requested_offset=0,
        requested_length=0,
        parallelism=1,
        progress_bytes=0,
        max_attempts=3,
        attempt_count=0,
        status="running",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    redacted = TransferService._overview_plan_response(plan)
    assert redacted.auth_tokens_json is None
