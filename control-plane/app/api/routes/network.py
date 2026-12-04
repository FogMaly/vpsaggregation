"""Simplified network-control API (enterprise approvals, SCIM, and enrollment tickets stripped)."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.principal import NodePrincipal, require_node_access
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.models.agent_operation import AgentOperationResponse, AgentOperationState
from app.models.lifecycle import LifecycleMutationResponse, LifecycleMutationState
from app.models.network import (
    NetworkIdentityBind,
    NetworkIdentityResponse,
    NetworkLinkReport,
    NetworkLinkResponse,
    NetworkPolicyActivation,
    NetworkPolicyCreate,
    NetworkPolicyDeploymentResponse,
    NetworkPolicyPreviewResponse,
    NetworkPolicyResponse,
    NetworkRouteCreate,
    NetworkRouteMutationResponse,
    NetworkRouteResponse,
    NetworkServiceCreate,
    NetworkServiceResolvedResponse,
    NetworkServiceResponse,
    NetworkServiceUpdate,
    RelayRegionResponse,
    RelayRegionUpsert,
    RouteMutationState,
    RouteState,
)
from app.repositories.agent_operation_repo import AgentOperationRepository
from app.repositories.lifecycle_repo import LifecycleRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.agent_operation_service import (
    AgentOperationConflict,
    AgentOperationNotFound,
    AgentOperationService,
)
from app.services.lifecycle_service import (
    LifecycleConflictError,
    LifecycleNotFoundError,
    LifecycleProviderError,
    LifecycleService,
    expire_overlay_lifecycle_target,
    read_overlay_lifecycle_target,
)
from app.services.network_service import (
    NetworkAuthorizationError,
    NetworkConflictError,
    NetworkNotFoundError,
    NetworkPolicyDeploymentError,
    NetworkRouteMutationError,
    NetworkService,
)
from app.services.overlay_provider import (
    HeadscaleProvider,
    OverlayCapability,
    OverlayCapabilityError,
)
from app.services.overlay_service import OverlayService, OverlayServiceError


router = APIRouter(prefix="/network", tags=["network"])


def get_network_service(db: AsyncSession = Depends(get_db)) -> NetworkService:
    return NetworkService(NetworkRepository(db), NodeRepository(db))


def get_overlay_service() -> OverlayService:
    return OverlayService()


def get_network_lifecycle_service(
    db: AsyncSession = Depends(get_db),
    overlay: OverlayService = Depends(get_overlay_service),
) -> LifecycleService:
    return LifecycleService(
        LifecycleRepository(db),
        provider_expire=lambda provider, kind, resource_id: expire_overlay_lifecycle_target(
            overlay, provider, kind, resource_id
        ),
        provider_readback=lambda provider, kind, resource_id: read_overlay_lifecycle_target(
            overlay, provider, kind, resource_id
        ),
    )


def get_agent_operation_admin_service(
    db: AsyncSession = Depends(get_db),
    overlay: OverlayService = Depends(get_overlay_service),
) -> AgentOperationService:
    network_service = NetworkService(NetworkRepository(db), NodeRepository(db))
    return AgentOperationService(
        AgentOperationRepository(db),
        network_service,
        route_publisher=lambda provider, provider_node_id, prefix, enabled: _publish_route(
            overlay, provider, provider_node_id, prefix, enabled
        ),
    )


async def _publish_route(
    overlay: OverlayService,
    provider: str,
    provider_node_id: str,
    prefix: str,
    enabled: bool,
) -> list[str]:
    adapter = HeadscaleProvider(overlay)
    if provider != adapter.name or overlay.config.provider != adapter.name:
        raise OverlayServiceError("route provider is not configured")
    try:
        adapter.capabilities.require(adapter.name, OverlayCapability.ROUTE_APPROVAL)
    except OverlayCapabilityError as exc:
        raise OverlayServiceError("route provider cannot approve routes") from exc
    return await adapter.set_route_approval(
        provider_node_id,
        prefix,
        enabled=enabled,
    )


async def _read_route(
    overlay: OverlayService,
    provider: str,
    provider_node_id: str,
    _prefix: str,
) -> list[str]:
    adapter = HeadscaleProvider(overlay)
    if provider != adapter.name or overlay.config.provider != adapter.name:
        raise OverlayServiceError("route provider is not configured")
    try:
        adapter.capabilities.require(adapter.name, OverlayCapability.ROUTE_READBACK)
        observed = await adapter.read_route_state(provider_node_id)
    except OverlayCapabilityError as exc:
        raise OverlayServiceError("route provider cannot read routes") from exc
    return list(observed.enabled_routes)


def _translate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NetworkNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, NetworkAuthorizationError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (NetworkConflictError, IntegrityError)):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


def _translate_lifecycle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LifecycleNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, LifecycleConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, LifecycleProviderError):
        detail = "Overlay lifecycle mutation failed"
        if exc.mutation_id:
            detail = f"{detail}; mutation_id={exc.mutation_id}"
        return HTTPException(status_code=502, detail=detail)
    return HTTPException(status_code=400, detail="Lifecycle mutation failed")


@router.get("/identities/self", response_model=NetworkIdentityResponse)
async def get_current_node_network_identity(
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    now = datetime.utcnow()
    active = [
        item
        for item in await service.list_identities(node_id=principal.node_id, limit=10)
        if item.state.value == "bound"
        and item.revoked_at is None
        and (item.expires_at is None or item.expires_at > now)
    ]
    if not active:
        raise HTTPException(status_code=404, detail="Active network identity not found")
    if len(active) != 1:
        raise HTTPException(status_code=409, detail="Network identity is ambiguous")
    return active[0]


@router.put("/identities/self", response_model=NetworkIdentityResponse)
async def bind_network_identity(
    payload: NetworkIdentityBind,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    """Bind the authenticated node directly to an observed Overlay node."""
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    if payload.provider != "headscale":
        raise HTTPException(status_code=422, detail="Unsupported Overlay identity provider")
    try:
        nodes = await overlay.list_nodes()
    except OverlayServiceError:
        raise HTTPException(status_code=502, detail="Overlay provider is unavailable") from None
    matches = [item for item in nodes if item.id == payload.provider_node_id]
    if len(matches) != 1:
        raise HTTPException(status_code=409, detail="Overlay node is not visible to the control plane")
    observed = matches[0]
    try:
        observed_expiry = (
            datetime.fromisoformat(observed.expiry.replace("Z", "+00:00"))
            if observed.expiry
            else None
        )
        verified_payload = NetworkIdentityBind.model_validate(
            {
                **payload.model_dump(),
                "dns_name": observed.given_name or observed.name,
                "addresses": observed.ip_addresses,
                "provider_node_id": observed.id or payload.provider_node_id,
                "expires_at": observed_expiry,
                "metadata": {
                    "register_method": observed.register_method,
                    "tags": observed.tags,
                },
            }
        )
    except (ValueError, ValidationError):
        raise HTTPException(status_code=502, detail="Overlay provider returned invalid node data") from None
    try:
        return await service.bind_identity_direct(
            node_id=principal.node_id,
            payload=verified_payload,
        )
    except (NetworkNotFoundError, NetworkAuthorizationError, NetworkConflictError) as exc:
        raise _translate_error(exc) from None


@router.get("/identities", response_model=list[NetworkIdentityResponse])
async def list_network_identities(
    node_id: str | None = None,
    limit: int = Query(500, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_identities(node_id=node_id, limit=limit)


@router.post("/identities/{identity_id}/revoke", response_model=NetworkIdentityResponse)
async def revoke_network_identity(
    identity_id: str,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=128)
    ] = None,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    lifecycle: LifecycleService = Depends(get_network_lifecycle_service),
):
    try:
        await lifecycle.revoke_identity(
            identity_id,
            actor=admin.actor_id,
            idempotency_key=idempotency_key,
        )
        return await service.get_identity(identity_id)
    except (LifecycleNotFoundError, LifecycleConflictError, LifecycleProviderError) as exc:
        raise _translate_lifecycle_error(exc) from None
    except NetworkNotFoundError as exc:
        raise _translate_error(exc) from None


@router.get("/lifecycle-mutations", response_model=list[LifecycleMutationResponse])
async def list_lifecycle_mutations(
    state_filter: Annotated[LifecycleMutationState | None, Query(alias="state")] = None,
    node_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    lifecycle: LifecycleService = Depends(get_network_lifecycle_service),
):
    return await lifecycle.list(status=state_filter, node_id=node_id, limit=limit)


@router.get("/lifecycle-mutations/{mutation_id}", response_model=LifecycleMutationResponse)
async def get_lifecycle_mutation(
    mutation_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    lifecycle: LifecycleService = Depends(get_network_lifecycle_service),
):
    try:
        return await lifecycle.get(mutation_id)
    except LifecycleNotFoundError as exc:
        raise _translate_lifecycle_error(exc) from None


@router.post(
    "/lifecycle-mutations/{mutation_id}/reconcile",
    response_model=LifecycleMutationResponse,
)
async def reconcile_lifecycle_mutation(
    mutation_id: str,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    lifecycle: LifecycleService = Depends(get_network_lifecycle_service),
):
    try:
        return await lifecycle.reconcile(mutation_id, actor=admin.actor_id)
    except (LifecycleNotFoundError, LifecycleConflictError, LifecycleProviderError) as exc:
        raise _translate_lifecycle_error(exc) from None


@router.put("/links/{target_node_id}", response_model=NetworkLinkResponse)
async def report_network_link(
    target_node_id: str,
    payload: NetworkLinkReport,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    try:
        return await service.report_link(
            source_node_id=principal.node_id,
            target_node_id=target_node_id,
            payload=payload,
        )
    except (NetworkNotFoundError, NetworkAuthorizationError, NetworkConflictError) as exc:
        raise _translate_error(exc) from None


@router.put(
    "/links/by-provider/{provider}/{provider_node_id}",
    response_model=NetworkLinkResponse,
)
async def report_provider_network_link(
    provider: str,
    provider_node_id: str,
    payload: NetworkLinkReport,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    if provider != "headscale" or not provider_node_id.isdigit():
        raise HTTPException(status_code=422, detail="Unsupported Overlay peer identifier")
    try:
        return await service.report_provider_link(
            source_node_id=principal.node_id,
            provider=provider,
            provider_node_id=provider_node_id,
            payload=payload,
        )
    except (NetworkNotFoundError, NetworkAuthorizationError, NetworkConflictError) as exc:
        raise _translate_error(exc) from None


@router.get("/links", response_model=list[NetworkLinkResponse])
async def list_network_links(
    source_node_id: str | None = None,
    limit: int = Query(1000, ge=1, le=5000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_links(source_node_id=source_node_id, limit=limit)


@router.post("/routes", response_model=NetworkRouteResponse, status_code=status.HTTP_201_CREATED)
async def advertise_network_route(
    payload: NetworkRouteCreate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
):
    require_node_access(principal, payload.advertiser_node_id)
    try:
        return await service.create_route(payload)
    except (NetworkNotFoundError, NetworkAuthorizationError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/routes", response_model=list[NetworkRouteResponse])
async def list_network_routes(
    state_filter: Annotated[RouteState | None, Query(alias="state")] = None,
    limit: int = Query(500, ge=1, le=5000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_routes(state=state_filter, limit=limit)


class RouteStateChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: RouteState
    idempotency_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.:@/-]+$",
    )


@router.post("/routes/{route_id}/state", response_model=NetworkRouteResponse)
async def change_network_route_state(
    route_id: str,
    payload: RouteStateChange,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    try:
        return await service.set_route_state(
            route_id,
            payload.state,
            actor=admin.actor_id,
            idempotency_key=payload.idempotency_key,
            publisher=lambda provider, provider_node_id, prefix, enabled: _publish_route(
                overlay, provider, provider_node_id, prefix, enabled
            ),
        )
    except NetworkRouteMutationError as exc:
        detail = "Overlay route mutation failed"
        if exc.mutation_id:
            detail = f"{detail}; mutation_id={exc.mutation_id}"
        raise HTTPException(status_code=502, detail=detail) from None
    except (NetworkNotFoundError, NetworkAuthorizationError, NetworkConflictError) as exc:
        raise _translate_error(exc) from None


@router.get("/route-mutations", response_model=list[NetworkRouteMutationResponse])
async def list_network_route_mutations(
    state_filter: Annotated[RouteMutationState | None, Query(alias="state")] = None,
    route_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_route_mutations(
        status=state_filter.value if state_filter else None,
        route_id=route_id,
        limit=limit,
    )


@router.get("/route-mutations/{mutation_id}", response_model=NetworkRouteMutationResponse)
async def get_network_route_mutation(
    mutation_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.get_route_mutation(mutation_id)
    except NetworkNotFoundError as exc:
        raise _translate_error(exc) from None


@router.post(
    "/route-mutations/{mutation_id}/reconcile",
    response_model=NetworkRouteMutationResponse,
)
async def reconcile_network_route_mutation(
    mutation_id: str,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    try:
        return await service.reconcile_route_mutation(
            mutation_id,
            actor=admin.actor_id,
            publisher=lambda provider, provider_node_id, prefix, enabled: _publish_route(
                overlay, provider, provider_node_id, prefix, enabled
            ),
            readback=lambda provider, provider_node_id, prefix: _read_route(
                overlay, provider, provider_node_id, prefix
            ),
        )
    except NetworkRouteMutationError as exc:
        detail = str(exc)
        if exc.mutation_id:
            detail = f"{detail} (mutation_id={exc.mutation_id})"
        raise HTTPException(status_code=502, detail=detail) from None
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.put("/relays/{relay_id}", response_model=RelayRegionResponse)
async def upsert_relay_region(
    relay_id: str,
    payload: RelayRegionUpsert,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
):
    if payload.relay_id and payload.relay_id != relay_id:
        raise HTTPException(status_code=409, detail="relay_id in path and payload differ")
    normalized = payload.model_copy(update={"relay_id": relay_id})
    try:
        return await service.upsert_relay(normalized)
    except (NetworkNotFoundError, NetworkAuthorizationError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/relays", response_model=list[RelayRegionResponse])
async def list_relay_regions(
    limit: int = Query(500, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_relays(limit=limit)


@router.post("/services", response_model=NetworkServiceResponse, status_code=status.HTTP_201_CREATED)
async def create_network_service(
    payload: NetworkServiceCreate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.create_service(payload)
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/services", response_model=list[NetworkServiceResponse])
async def list_network_services(
    trust_domain: str | None = None,
    limit: int = Query(500, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_services(trust_domain=trust_domain, limit=limit)


@router.post("/services/self", response_model=list[NetworkServiceResolvedResponse])
async def resolve_network_services_for_self(
    trust_domain: str = "default",
    limit: int = Query(500, ge=1, le=1000),
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkService = Depends(get_network_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    try:
        return await service.resolve_services_for_node(
            principal.node_id,
            trust_domain=trust_domain,
            limit=limit,
        )
    except (NetworkNotFoundError, NetworkAuthorizationError) as exc:
        raise _translate_error(exc) from None


@router.patch("/services/{service_id}", response_model=NetworkServiceResponse)
async def update_network_service(
    service_id: str,
    payload: NetworkServiceUpdate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.update_service(service_id, payload)
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.post("/services/{service_id}/disable", response_model=NetworkServiceResponse)
async def disable_network_service(
    service_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.update_service(
            service_id,
            NetworkServiceUpdate(state="disabled"),
        )
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.post(
    "/policies/candidates",
    response_model=NetworkPolicyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_network_policy_candidate(
    payload: NetworkPolicyCreate,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.create_policy_candidate(payload, actor=admin.actor_id)
    except (NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/policies", response_model=list[NetworkPolicyResponse])
async def list_network_policies(
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_policies(limit=limit)


@router.get("/policies/deployments", response_model=list[NetworkPolicyDeploymentResponse])
async def list_network_policy_deployments(
    state: str | None = Query(default=None, max_length=32),
    policy_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    return await service.list_policy_deployments(status=state, policy_id=policy_id, limit=limit)


@router.get(
    "/policies/deployments/{deployment_id}",
    response_model=NetworkPolicyDeploymentResponse,
)
async def get_network_policy_deployment(
    deployment_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
):
    try:
        return await service.get_policy_deployment(deployment_id)
    except NetworkNotFoundError as exc:
        raise _translate_error(exc) from None


@router.post(
    "/policies/deployments/{deployment_id}/reconcile",
    response_model=NetworkPolicyDeploymentResponse,
)
async def reconcile_network_policy_deployment(
    deployment_id: str,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    if overlay.config.provider != "headscale" or overlay.config.policy_mode != "database":
        raise HTTPException(
            status_code=409,
            detail="Policy reconciliation requires Headscale database policy mode",
        )
    try:
        return await service.reconcile_policy_deployment(
            deployment_id,
            actor=admin.actor_id,
            publisher=overlay.publish_policy,
            readback=overlay.read_policy,
        )
    except NetworkPolicyDeploymentError as exc:
        detail = str(exc)
        if exc.deployment_id:
            detail = f"{detail} (deployment_id={exc.deployment_id})"
        raise HTTPException(status_code=502, detail=detail) from None
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/policies/{policy_id}/preview", response_model=NetworkPolicyPreviewResponse)
async def preview_network_policy(
    policy_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    try:
        preview = await service.preview_policy(
            policy_id,
            provider=overlay.config.provider,
            publish_mode=overlay.config.policy_mode,
        )
    except NetworkNotFoundError as exc:
        raise _translate_error(exc) from None

    validation_status = "not_configured"
    publish_ready = False
    if overlay.config.provider == "headscale":
        try:
            await overlay.check_policy(preview.artifact)
            validation_status = "valid"
            publish_ready = overlay.config.policy_mode == "database"
        except OverlayServiceError:
            validation_status = "provider_rejected_or_unavailable"
    return preview.model_copy(
        update={
            "validation_status": validation_status,
            "publish_ready": publish_ready,
        }
    )


@router.post("/policies/{policy_id}/activate", response_model=NetworkPolicyResponse)
async def activate_network_policy(
    policy_id: str,
    payload: NetworkPolicyActivation,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    if overlay.config.provider != "headscale" or overlay.config.policy_mode != "database":
        raise HTTPException(
            status_code=409,
            detail="Policy publishing requires Headscale database policy mode; use preview artifact in file mode",
        )
    try:
        return await service.activate_policy(
            policy_id,
            actor=admin.actor_id,
            expected_active_revision=payload.expected_active_revision,
            publisher=overlay.publish_policy,
            readback=overlay.read_policy,
            provider=overlay.config.provider,
            publish_mode=overlay.config.policy_mode,
            idempotency_key=payload.idempotency_key,
        )
    except (OverlayServiceError, NetworkPolicyDeploymentError) as exc:
        detail = "Overlay policy publish failed"
        if isinstance(exc, NetworkPolicyDeploymentError) and exc.deployment_id:
            detail = f"{detail}; deployment_id={exc.deployment_id}"
        raise HTTPException(status_code=502, detail=detail) from None
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.post("/policies/{policy_id}/rollback", response_model=NetworkPolicyResponse)
async def rollback_network_policy(
    policy_id: str,
    payload: NetworkPolicyActivation,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkService = Depends(get_network_service),
    overlay: OverlayService = Depends(get_overlay_service),
):
    if overlay.config.provider != "headscale" or overlay.config.policy_mode != "database":
        raise HTTPException(
            status_code=409,
            detail="Policy publishing requires Headscale database policy mode; use preview artifact in file mode",
        )
    try:
        return await service.rollback_policy(
            policy_id,
            actor=admin.actor_id,
            expected_active_revision=payload.expected_active_revision,
            publisher=overlay.publish_policy,
            readback=overlay.read_policy,
            provider=overlay.config.provider,
            publish_mode=overlay.config.policy_mode,
            idempotency_key=payload.idempotency_key,
        )
    except (OverlayServiceError, NetworkPolicyDeploymentError) as exc:
        detail = "Overlay policy rollback failed"
        if isinstance(exc, NetworkPolicyDeploymentError) and exc.deployment_id:
            detail = f"{detail}; deployment_id={exc.deployment_id}"
        raise HTTPException(status_code=502, detail=detail) from None
    except (NetworkNotFoundError, NetworkConflictError, IntegrityError) as exc:
        raise _translate_error(exc) from None


@router.get("/agent-operations", response_model=list[AgentOperationResponse])
async def list_agent_operations(
    state_filter: Annotated[AgentOperationState | None, Query(alias="state")] = None,
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: AgentOperationService = Depends(get_agent_operation_admin_service),
):
    return await service.list(state=state_filter, limit=limit)


@router.post("/agent-operations/{operation_id}/approve", response_model=AgentOperationResponse)
async def approve_agent_operation(
    operation_id: str,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: AgentOperationService = Depends(get_agent_operation_admin_service),
):
    try:
        return await service.approve(operation_id, actor=admin.actor_id)
    except AgentOperationNotFound:
        raise HTTPException(status_code=404, detail="Agent operation not found") from None
    except AgentOperationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/agent-operations/{operation_id}/cancel", response_model=AgentOperationResponse)
async def cancel_agent_operation(
    operation_id: str,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: AgentOperationService = Depends(get_agent_operation_admin_service),
):
    try:
        return await service.cancel(operation_id, actor=admin.actor_id)
    except AgentOperationNotFound:
        raise HTTPException(status_code=404, detail="Agent operation not found") from None
    except AgentOperationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
