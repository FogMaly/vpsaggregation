"""Fail-closed contract for node remote-control authority changes."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response

from app.api.routes import nodes
from app.models.node import NodeControlPolicyUpdate, NodeUpdate
from app.core.enums import NodeStatus


@pytest.mark.asyncio
async def test_generic_node_update_rejects_control_policy_fields() -> None:
    service = SimpleNamespace(update_node=AsyncMock())

    with pytest.raises(HTTPException) as raised:
        await nodes.update_node(
            "node-a",
            NodeUpdate(remote_exec_enabled=True),
            Response(),
            idempotency_key=None,
            approval_id=None,
            admin=SimpleNamespace(mfa=True, step_up=True),
            service=service,
            lifecycle=SimpleNamespace(),
            iam=SimpleNamespace(),
            device_enrollments=SimpleNamespace(),
        )

    assert raised.value.status_code == 409
    service.update_node.assert_not_awaited()


@pytest.mark.parametrize(
    "forbidden_state",
    (NodeStatus.DRAFT, NodeStatus.DOWN, NodeStatus.DRAINING, NodeStatus.HEALTHY),
)
@pytest.mark.asyncio
async def test_generic_node_update_rejects_authoritative_health_states(
    forbidden_state: NodeStatus,
) -> None:
    service = SimpleNamespace(update_node=AsyncMock())

    with pytest.raises(HTTPException) as raised:
        await nodes.update_node(
            "node-a",
            NodeUpdate(status=forbidden_state),
            Response(),
            idempotency_key=None,
            approval_id=None,
            admin=SimpleNamespace(mfa=True, step_up=True),
            service=service,
            lifecycle=SimpleNamespace(),
            iam=SimpleNamespace(),
            device_enrollments=SimpleNamespace(),
        )

    assert raised.value.status_code == 409
    service.update_node.assert_not_awaited()


@pytest.mark.asyncio
async def test_control_policy_consumes_exact_approval_before_update() -> None:
    expected = SimpleNamespace(node_id="node-a", remote_exec_enabled=True)
    service = SimpleNamespace(update_node=AsyncMock(return_value=expected))
    iam = SimpleNamespace(consume_approval=AsyncMock())
    admin = SimpleNamespace(actor_id="admin_user:1:owner", mfa=True, step_up=True)

    result = await nodes.update_node_control_policy(
        "node-a",
        NodeControlPolicyUpdate(remote_exec_enabled=True),
        approval_id="apr_control_policy",
        admin=admin,
        service=service,
        iam=iam,
    )

    assert result is expected
    iam.consume_approval.assert_awaited_once_with(
        "apr_control_policy",
        action="node.control_policy.update",
        resource_type="node",
        resource_id="node-a",
        payload={"remote_exec_enabled": True},
        executor=admin,
    )
    update = service.update_node.await_args.args[1]
    assert update.model_dump(exclude_unset=True) == {"remote_exec_enabled": True}


@pytest.mark.asyncio
async def test_control_policy_missing_approval_has_no_side_effect() -> None:
    service = SimpleNamespace(update_node=AsyncMock())
    with pytest.raises(HTTPException) as raised:
        await nodes.update_node_control_policy(
            "node-a",
            NodeControlPolicyUpdate(auto_update_enabled=False),
            approval_id=None,
            admin=SimpleNamespace(actor_id="admin_user:1:owner", mfa=True, step_up=True),
            service=service,
            iam=SimpleNamespace(consume_approval=AsyncMock()),
        )

    assert raised.value.status_code == 403
    service.update_node.assert_not_awaited()
