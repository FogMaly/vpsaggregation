from __future__ import annotations

import inspect
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.params import Depends

from app.api.routes import transfers
from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.principal import NodePrincipal
from app.core.rbac import PERMISSION_TRANSFER_READ, PERMISSION_TRANSFER_WRITE
from app.services.transfer_service import TransferService


def _dependency_call(endpoint):
    return {
        parameter.name: parameter.default.dependency
        for parameter in inspect.signature(endpoint).parameters.values()
        if isinstance(parameter.default, Depends)
    }


def _admin(*permissions: str) -> AdminPrincipal:
    return AdminPrincipal(
        actor_id="admin_user:1:owner",
        auth_method="local_password",
        role="platform_admin",
        permissions=frozenset(permissions),
        mfa=True,
        step_up=True,
    )


def _plan(*, consumer_id: str = "node-a", token: str | None = None):
    now = datetime.utcnow()
    return SimpleNamespace(
        id=1,
        plan_id="plan-a",
        request_id="request-a",
        consumer_id=consumer_id,
        content_hash="sha256:" + "a" * 64,
        selected_providers_json="[]",
        auth_tokens_json=token,
        created_at=now,
        updated_at=now,
    )


def _chunk():
    now = datetime.utcnow()
    return SimpleNamespace(
        id=1,
        chunk_id="chunk-a",
        plan_id="plan-a",
        ordinal=0,
        offset=0,
        length=10,
        provider_id="provider-a",
        status="pending",
        bytes_completed=0,
        attempt_count=0,
        max_attempts=3,
        created_at=now,
        updated_at=now,
    )


def test_worker_execution_routes_require_direct_node_token() -> None:
    for endpoint in (
        transfers.list_consumer_plans,
        transfers.claim_plan,
        transfers.update_chunk_progress,
        transfers.create_report,
    ):
        dependencies = _dependency_call(endpoint)
        assert dependencies["principal"] is require_direct_node_credential


def test_console_compatible_routes_have_exact_admin_or_direct_node_permissions() -> None:
    expected = {
        transfers.create_request: PERMISSION_TRANSFER_WRITE,
        transfers.create_request_by_search: PERMISSION_TRANSFER_WRITE,
        transfers.preview_download_plan: PERMISSION_TRANSFER_READ,
        transfers.get_plan: PERMISSION_TRANSFER_READ,
        transfers.list_plan_chunks: PERMISSION_TRANSFER_READ,
    }
    for endpoint, permission in expected.items():
        dependency = _dependency_call(endpoint)["principal"]
        assert dependency is not require_direct_node_credential
        assert dependency.required_permissions == frozenset({permission})
        assert dependency.allows_direct_node is True


def test_operator_plan_actions_are_admin_authorized_not_node_impersonation() -> None:
    dependency = _dependency_call(transfers.apply_plan_action)["_"]
    assert getattr(dependency, "required_permissions", frozenset()) == frozenset(
        {PERMISSION_TRANSFER_WRITE}
    )


@pytest.mark.asyncio
async def test_mixed_dependency_selects_one_unambiguous_actor(monkeypatch) -> None:
    dependency = _dependency_call(transfers.create_request)["principal"]
    node = NodePrincipal(node_id="node-a", auth_method="node_token")
    direct_node_resolver = AsyncMock(return_value=node)
    admin_resolver = AsyncMock(return_value=_admin(PERMISSION_TRANSFER_WRITE))
    monkeypatch.setattr(
        transfers,
        "get_direct_node_principal",
        direct_node_resolver,
    )
    monkeypatch.setattr(transfers, "resolve_admin_principal", admin_resolver)

    # The mixed route must not retain the generic resolver: it performs an
    # unlocked SELECT and lets an in-flight old token write after rotation.
    assert not hasattr(transfers, "resolve_node_principal")

    resolved_node = await dependency(
        node_token="direct-node-token",
        api_key=None,
        authorization=None,
        browser_session=None,
        db=object(),
    )
    assert resolved_node is node
    direct_node_resolver.assert_awaited_once_with(
        node_token="direct-node-token",
        db=ANY,
    )
    admin_resolver.assert_not_awaited()

    direct_node_resolver.reset_mock()
    with pytest.raises(HTTPException) as mixed:
        await dependency(
            node_token="direct-node-token",
            api_key="admin-key",
            authorization=None,
            browser_session=None,
            db=object(),
        )
    assert mixed.value.status_code == 403
    direct_node_resolver.assert_not_awaited()
    admin_resolver.assert_not_awaited()

    resolved_admin = await dependency(
        node_token=None,
        api_key="admin-key",
        authorization=None,
        browser_session=None,
        db=object(),
    )
    assert resolved_admin == _admin(PERMISSION_TRANSFER_WRITE)
    admin_resolver.assert_awaited_once()


@pytest.mark.asyncio
async def test_mixed_dependency_denies_scoped_keys_and_wrong_admin_permission(
    monkeypatch,
) -> None:
    dependency = _dependency_call(transfers.create_request)["principal"]
    admin_resolver = AsyncMock(return_value=_admin(PERMISSION_TRANSFER_READ))
    monkeypatch.setattr(transfers, "resolve_admin_principal", admin_resolver)
    monkeypatch.setattr(transfers, "node_id_for_api_key", lambda _: "node-a")

    with pytest.raises(HTTPException) as scoped:
        await dependency(
            node_token=None,
            api_key="legacy-scoped-node-key",
            authorization=None,
            browser_session=None,
            db=object(),
        )
    assert scoped.value.status_code == 403
    admin_resolver.assert_not_awaited()

    monkeypatch.setattr(transfers, "node_id_for_api_key", lambda _: None)
    with pytest.raises(HTTPException) as missing_permission:
        await dependency(
            node_token=None,
            api_key="read-only-admin-key",
            authorization=None,
            browser_session=None,
            db=object(),
        )
    assert missing_permission.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_plan_route_uses_redacted_control_plane_path() -> None:
    plan = _plan(token=None)
    service = SimpleNamespace(
        get_plan_for_admin=AsyncMock(return_value=plan),
        get_plan=AsyncMock(side_effect=AssertionError("worker path used for admin")),
    )
    result = await transfers.get_plan(
        plan_id="plan-a",
        principal=_admin(PERMISSION_TRANSFER_READ),
        service=service,
    )
    assert result is plan
    service.get_plan_for_admin.assert_awaited_once_with("plan-a")
    service.get_plan.assert_not_awaited()


@pytest.mark.asyncio
async def test_node_cannot_read_another_consumers_plan() -> None:
    service = SimpleNamespace(get_plan=AsyncMock(return_value=_plan(consumer_id="node-b")))
    with pytest.raises(HTTPException) as denied:
        await transfers.get_plan(
            plan_id="plan-a",
            principal=NodePrincipal(node_id="node-a", auth_method="node_token"),
            service=service,
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_plan_service_redacts_tokens_without_requiring_online_worker() -> None:
    plan = _plan(token='{"provider-a":{"token":"secret-bearer"}}')
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(get_by_plan_id=AsyncMock(return_value=plan))
    service.chunk_repo = SimpleNamespace(list_for_plan=AsyncMock(return_value=[_chunk()]))
    service._require_plan_manifest_access = AsyncMock(return_value=object())
    service._require_plan_data_plane = AsyncMock(
        side_effect=AssertionError("admin path invoked worker freshness gate")
    )

    response = await service.get_plan_for_admin("plan-a")
    assert response is not None
    assert response.auth_tokens_json is None
    service._require_plan_manifest_access.assert_awaited_once_with(plan)
    service._require_plan_data_plane.assert_not_awaited()

    service._require_plan_manifest_access.reset_mock()
    chunks = await service.list_chunks_for_admin("plan-a")
    assert [item.chunk_id for item in chunks] == ["chunk-a"]
    service._require_plan_manifest_access.assert_awaited_once_with(plan)
    service._require_plan_data_plane.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_plan_action_response_is_redacted() -> None:
    plan = _plan(token='{"provider-a":{"token":"secret-bearer"}}')
    plan.status = "running"
    updated = _plan(token=plan.auth_tokens_json)
    updated.status = "paused"
    service = object.__new__(TransferService)
    service.plan_repo = SimpleNamespace(
        get_by_plan_id_for_update=AsyncMock(return_value=plan),
        update_by_plan_id=AsyncMock(return_value=updated),
    )
    service.request_repo = SimpleNamespace(update_by_request_id=AsyncMock())
    service._require_plan_manifest_access = AsyncMock(return_value=object())

    response = await service.apply_plan_action("plan-a", "pause")
    assert response.status == "paused"
    assert response.auth_tokens_json is None
