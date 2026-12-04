"""Exact approval contracts for credential- and authority-producing entrypoints."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response

from app.api.routes import device_enrollments, network_domain
from app.models.device_enrollment import DeviceEnrollmentCreate
from app.models.network_domain import (
    CloudflareCredentialWrite,
    NetworkDomainDraftWrite,
)


def owner() -> SimpleNamespace:
    return SimpleNamespace(
        actor_id="admin_user:1:owner",
        account_id=1,
        mfa=True,
        step_up=True,
    )


@pytest.mark.asyncio
async def test_device_ticket_creation_consumes_exact_request_before_issuing() -> None:
    payload = DeviceEnrollmentCreate(
        name="storage-a",
        device_type="vps",
        requested_group="storage",
        ephemeral=False,
        accept_site_routes=True,
        site_id=None,
        advertise_routes=[],
    )
    expected = SimpleNamespace(enrollment_id="denr_test")
    service = SimpleNamespace(create=AsyncMock(return_value=expected))
    iam = SimpleNamespace(consume_approval=AsyncMock())
    principal = owner()

    result = await device_enrollments.create_device_enrollment(
        payload,
        Response(),
        approval_id="apr_device_create",
        principal=principal,
        service=service,
        iam=iam,
    )

    assert result is expected
    iam.consume_approval.assert_awaited_once_with(
        "apr_device_create",
        action="device_enrollment.create",
        resource_type="device_enrollment_request",
        resource_id="storage-a",
        payload=payload.model_dump(mode="json"),
        executor=principal,
    )
    service.create.assert_awaited_once_with(payload, actor=principal.actor_id)


@pytest.mark.asyncio
async def test_device_ticket_missing_approval_issues_nothing() -> None:
    service = SimpleNamespace(create=AsyncMock())
    with pytest.raises(HTTPException) as raised:
        await device_enrollments.create_device_enrollment(
            DeviceEnrollmentCreate(name="compute-a", device_type="vps"),
            Response(),
            approval_id=None,
            principal=owner(),
            service=service,
            iam=SimpleNamespace(consume_approval=AsyncMock()),
        )
    assert raised.value.status_code == 403
    service.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_domain_draft_approval_binds_revision_and_credential_clear() -> None:
    current = SimpleNamespace(
        revision=7,
        desired_domain="old.example.test",
        dns_provider="cloudflare",
        state="active",
        credential_configured=True,
    )
    expected = SimpleNamespace(desired_domain="mesh.example.test", revision=8)
    service = SimpleNamespace(
        status=AsyncMock(return_value=current),
        save_draft=AsyncMock(return_value=expected),
    )
    iam = SimpleNamespace(consume_approval=AsyncMock())
    principal = owner()
    payload = NetworkDomainDraftWrite(
        domain="mesh.example.test",
        dns_provider="cloudflare",
        expected_revision=7,
    )

    result = await network_domain.save_network_domain_draft(
        payload,
        approval_id="apr_domain_draft",
        principal=principal,
        service=service,
        iam=iam,
    )

    assert result is expected
    approval_payload = iam.consume_approval.await_args.kwargs["payload"]
    assert approval_payload == {
        "expected_revision": 7,
        "previous_domain": "old.example.test",
        "previous_dns_provider": "cloudflare",
        "previous_state": "active",
        "domain": "mesh.example.test",
        "dns_provider": "cloudflare",
        "clears_credential": True,
    }
    iam.consume_approval.assert_awaited_once_with(
        "apr_domain_draft",
        action="network_domain.draft.save",
        resource_type="network_domain",
        resource_id="old.example.test",
        payload=approval_payload,
        executor=principal,
    )


@pytest.mark.asyncio
async def test_cloudflare_approval_contains_only_bound_digest_not_token() -> None:
    token = "cloudflare-private-token-material-123456"
    digest = hashlib.sha256(token.encode()).hexdigest()
    payload = CloudflareCredentialWrite(
        api_token=token,
        domain="mesh.example.test",
        expected_revision=11,
        auth_material_sha256=digest,
    )
    current = SimpleNamespace(
        desired_domain="mesh.example.test",
        revision=11,
        dns_provider="cloudflare",
    )
    expected = SimpleNamespace(configured=True)
    service = SimpleNamespace(
        status=AsyncMock(return_value=current),
        save_cloudflare_credential=AsyncMock(return_value=expected),
    )
    iam = SimpleNamespace(consume_approval=AsyncMock())
    principal = owner()

    result = await network_domain.save_cloudflare_credential(
        payload,
        approval_id="apr_domain_credential",
        principal=principal,
        service=service,
        iam=iam,
    )

    assert result is expected
    approval_payload = iam.consume_approval.await_args.kwargs["payload"]
    assert approval_payload == {
        "domain": "mesh.example.test",
        "expected_revision": 11,
        "auth_material_sha256": digest,
    }
    assert token not in repr(iam.consume_approval.await_args)
