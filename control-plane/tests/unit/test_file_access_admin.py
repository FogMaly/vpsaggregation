"""Single-owner file sharing and revocation contracts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.routes import files
from app.core.auth import AdminPrincipal
from app.core.config import settings
from app.core.rbac import permissions_for_role
from app.models.file import FileNodeAccessMutation
from app.services.file_access_service import TransferAuthorizationError
from app.services.file_service import FileService
from app.services.transfer_service import TransferService


def _owner_principal(username: str = "owner") -> AdminPrincipal:
    return AdminPrincipal(
        actor_id="admin_user:1:owner",
        auth_method="password",
        account_id=1,
        username=username,
        role="platform_admin",
        permissions=permissions_for_role("platform_admin"),
        session_id="owner-session",
        mfa=True,
        step_up=True,
    )


def _manifest() -> SimpleNamespace:
    now = datetime.utcnow()
    return SimpleNamespace(
        id=1,
        content_hash="sha256:" + "a" * 64,
        size_bytes=10,
        file_name="shared.bin",
        mime_type="application/octet-stream",
        chunk_size=10,
        chunk_hashes_json=None,
        created_by="provider-a",
        owner_principal="node:provider-a",
        trust_domain="corp.example",
        allowed_principals_json='["group:storage","node:old-consumer"]',
        required_posture_json="{}",
        metadata_json=None,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_file_service_grant_and_revoke_preserve_other_principals() -> None:
    manifest = _manifest()
    session = SimpleNamespace(flush=AsyncMock())
    repository = SimpleNamespace(
        session=session,
        get_by_content_hash_for_update=AsyncMock(return_value=manifest),
    )
    authorizer = SimpleNamespace(require_domain_membership=AsyncMock())
    service = object.__new__(FileService)
    service.manifest_repo = repository
    service.manifest_access_authorizer = authorizer

    granted = await service.grant_node_access(
        manifest.content_hash,
        "new-consumer",
        expected_trust_domain="corp.example",
    )
    assert granted.allowed_principals == [
        "group:storage",
        "node:new-consumer",
        "node:old-consumer",
    ]
    authorizer.require_domain_membership.assert_awaited_once_with(
        manifest,
        "new-consumer",
        for_update=True,
    )

    revoked = await service.revoke_node_access(
        manifest.content_hash,
        "old-consumer",
        expected_trust_domain="corp.example",
    )
    assert revoked.allowed_principals == ["group:storage", "node:new-consumer"]
    # An offline or already-revoked identity must remain removable.
    assert authorizer.require_domain_membership.await_count == 1
    assert session.flush.await_count == 2


@pytest.mark.asyncio
async def test_file_access_approval_fails_on_domain_race_or_owner_revoke() -> None:
    manifest = _manifest()
    session = SimpleNamespace(flush=AsyncMock())
    service = object.__new__(FileService)
    service.manifest_repo = SimpleNamespace(
        session=session,
        get_by_content_hash_for_update=AsyncMock(return_value=manifest),
    )
    service.manifest_access_authorizer = SimpleNamespace(
        require_domain_membership=AsyncMock()
    )

    with pytest.raises(ValueError, match="trust domain changed"):
        await service.grant_node_access(
            manifest.content_hash,
            "new-consumer",
            expected_trust_domain="other.example",
        )
    with pytest.raises(ValueError, match="owner cannot be revoked"):
        await service.revoke_node_access(
            manifest.content_hash,
            "provider-a",
            expected_trust_domain="corp.example",
        )
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_route_requires_configured_owner_and_consumes_exact_approval() -> None:
    original_mode = settings.privileged_access.mode
    original_owner = settings.privileged_access.owner_username
    settings.privileged_access.mode = "single_owner"
    settings.privileged_access.owner_username = "owner"
    manifest = _manifest()
    manifest_response = SimpleNamespace(
        content_hash=manifest.content_hash,
        trust_domain=manifest.trust_domain,
    )
    result = SimpleNamespace(content_hash=manifest.content_hash)
    service = SimpleNamespace(
        get_manifest=AsyncMock(return_value=manifest_response),
        grant_node_access=AsyncMock(return_value=result),
    )
    iam = SimpleNamespace(consume_approval=AsyncMock())
    try:
        response = await files.grant_file_node_access(
            manifest.content_hash,
            FileNodeAccessMutation(consumer_id="consumer-a"),
            approval_id="apr_file_grant",
            principal=_owner_principal(),
            service=service,
            iam=iam,
        )
        assert response is result
        iam.consume_approval.assert_awaited_once_with(
            "apr_file_grant",
            action="file_manifest.access.grant",
            resource_type="file_manifest",
            resource_id=manifest.content_hash,
            payload={
                "content_hash": manifest.content_hash,
                "consumer_id": "consumer-a",
                "trust_domain": "corp.example",
            },
            executor=_owner_principal(),
        )
        service.grant_node_access.assert_awaited_once_with(
            manifest.content_hash,
            "consumer-a",
            expected_trust_domain="corp.example",
        )

        with pytest.raises(HTTPException) as denial:
            await files.grant_file_node_access(
                manifest.content_hash,
                FileNodeAccessMutation(consumer_id="consumer-b"),
                approval_id="apr_other",
                principal=_owner_principal("not-owner"),
                service=service,
                iam=iam,
            )
        assert denial.value.status_code == 403
        assert service.get_manifest.await_count == 1
    finally:
        settings.privileged_access.mode = original_mode
        settings.privileged_access.owner_username = original_owner


@pytest.mark.asyncio
async def test_revoke_blocks_new_plan_token_before_minting() -> None:
    manifest = _manifest()
    manifest.allowed_principals_json = '["node:consumer-a"]'
    session = SimpleNamespace(flush=AsyncMock())
    manifest_repository = SimpleNamespace(
        session=session,
        get_by_content_hash=AsyncMock(return_value=manifest),
        get_by_content_hash_for_update=AsyncMock(return_value=manifest),
    )
    file_service = object.__new__(FileService)
    file_service.manifest_repo = manifest_repository
    file_service.manifest_access_authorizer = SimpleNamespace(
        require_domain_membership=AsyncMock()
    )
    await file_service.revoke_node_access(
        manifest.content_hash,
        "consumer-a",
        expected_trust_domain=manifest.trust_domain,
    )

    class MutableAuthorizer:
        async def require_access(self, current, node_id, **_kwargs):
            if f"node:{node_id}" not in json.loads(current.allowed_principals_json):
                raise TransferAuthorizationError()

        async def require_domain_membership(self, _current, _node_id, **_kwargs):
            return None

    plan = SimpleNamespace(
        plan_id="plan-revoked-grant",
        consumer_id="consumer-a",
        content_hash=manifest.content_hash,
        selected_providers_json='[{"provider_id":"provider-a"}]',
        status="active",
        expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    transfer = object.__new__(TransferService)
    transfer.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        get_by_plan_id=AsyncMock(return_value=plan),
        claim=AsyncMock(),
    )
    transfer.manifest_repo = manifest_repository
    transfer.manifest_access_authorizer = MutableAuthorizer()
    transfer._refreshed_auth_tokens = AsyncMock()

    with pytest.raises(TransferAuthorizationError):
        await transfer.claim_plan(plan.plan_id, worker_id="consumer-a:worker")
    transfer._refreshed_auth_tokens.assert_not_awaited()
    transfer.plan_repo.claim.assert_not_awaited()
