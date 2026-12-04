"""Fail-closed authentication matrix for node-owned mutation channels."""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.params import Depends

from app.api.routes import (
    enterprise_access,
    device_enrollments,
    komari,
    network,
    network_probes,
    nodes,
    remote_exec,
    resource_pools,
)
from app.api.routes.data_plane import (
    require_direct_node_credential,
    require_serial_managed_node_credential,
)
from app.core.principal import NodePrincipal, get_node_principal
from app.models.node import NodeHeartbeatUpdate


def _dependencies(endpoint) -> dict[str, object]:
    return {
        parameter.name: parameter.default.dependency
        for parameter in inspect.signature(endpoint).parameters.values()
        if isinstance(parameter.default, Depends)
    }


DIRECT_NODE_MUTATIONS = (
    device_enrollments.claim_managed_node_enrollment,
    nodes.process_token_heartbeat,
    nodes.record_install_result,
    nodes.process_heartbeat,
    network.bind_network_identity,
    network.report_network_link,
    network.report_provider_network_link,
    network.advertise_network_route,
    network.resolve_network_services_for_self,
    enterprise_access.resolve_authoritative_services,
    enterprise_access.issue_connector_grant,
    remote_exec.finish_remote_exec_task,
    network_probes.claim_probe_task,
    network_probes.submit_probe_result,
    resource_pools.upsert_node_capability,
    resource_pools.remove_node_capability,
    komari.ingest_asset_audit,
)

SERIAL_MANAGED_NODE_MUTATIONS = (
    remote_exec.claim_remote_exec_task,
)


def test_every_node_owned_mutation_has_the_exact_direct_dependency() -> None:
    for endpoint in DIRECT_NODE_MUTATIONS:
        assert (
            _dependencies(endpoint)["principal"]
            is require_direct_node_credential
        ), endpoint.__name__


def test_serial_claims_acquire_the_managed_gate_before_node_authentication() -> None:
    for endpoint in SERIAL_MANAGED_NODE_MUTATIONS:
        assert (
            _dependencies(endpoint)["principal"]
            is require_serial_managed_node_credential
        ), endpoint.__name__


def test_only_intentionally_read_only_node_routes_keep_compat_auth() -> None:
    assert (
        _dependencies(nodes.get_current_node_identity)["principal"]
        is get_node_principal
    )
    assert (
        _dependencies(resource_pools.list_node_capabilities)["principal"]
        is get_node_principal
    )


@pytest.mark.parametrize(
    "principal",
    (
        NodePrincipal(
            node_id="node-a",
            auth_method="scoped_node_api_key",
        ),
        NodePrincipal(
            node_id=None,
            is_admin=True,
            auth_method="admin_session",
        ),
        NodePrincipal(
            node_id=None,
            auth_method="legacy_node_api_key",
        ),
    ),
)
def test_scoped_legacy_and_admin_principals_cannot_enter_direct_channels(
    principal: NodePrincipal,
) -> None:
    with pytest.raises(HTTPException) as raised:
        require_direct_node_credential(principal)
    assert raised.value.status_code == 403


@pytest.mark.asyncio
async def test_legacy_heartbeat_uses_locked_principal_without_token_relookup() -> None:
    heartbeat = NodeHeartbeatUpdate(rtt_ms=12.5)
    expected = SimpleNamespace(node_id="node-a")
    service = SimpleNamespace(
        process_heartbeat=AsyncMock(return_value=expected),
        process_token_heartbeat=AsyncMock(
            side_effect=AssertionError("raw token lookup must not be used")
        ),
    )
    request = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.20"),
        headers={},
    )

    result = await nodes.process_token_heartbeat(
        request,
        heartbeat,
        principal=NodePrincipal(node_id="node-a", auth_method="node_token"),
        service=service,
    )

    assert result is expected
    service.process_heartbeat.assert_awaited_once_with(
        "node-a",
        heartbeat,
        client_ip="198.51.100.20",
    )
    service.process_token_heartbeat.assert_not_awaited()
    assert "x_node_token" not in inspect.signature(
        nodes.process_token_heartbeat
    ).parameters
