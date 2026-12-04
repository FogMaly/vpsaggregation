"""
API routes for node management.
"""
from __future__ import annotations

from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import (
    ProviderCertificateSignResponse,
    require_direct_node_credential,
)
from app.core.auth import (
    AdminPrincipal,
    authenticate_node_api_key,
    authenticate_node_registration_caller,
)
from app.core.config import settings
from app.core.db import get_db
from app.core.enums import NodeStatus
from app.core.principal import NodePrincipal, get_node_principal, require_node_access
from app.core.rbac import (
    PERMISSION_NETWORK_READ,
    PERMISSION_NETWORK_WRITE,
    require_permissions,
)
from app.services.provider_cert_service import ProviderCertificateError, sign_provider_csr
from app.models.lifecycle import LifecycleMutationState, LifecycleOperation
from app.models.node import (
    NodeControlPolicyUpdate,
    NodeCreate,
    NodeHeartbeatUpdate,
    NodeInstallResult,
    NodeMetricHistoryResponse,
    NodeRegistrationResponse,
    NodeResponse,
    NodeUpdate,
)
from app.repositories.event_repo import EventRepository
from app.repositories.lifecycle_repo import LifecycleRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository
from app.services.lifecycle_service import (
    LifecycleConflictError,
    LifecycleNotFoundError,
    LifecycleProviderError,
    LifecycleService,
    expire_overlay_lifecycle_target,
    read_overlay_lifecycle_target,
)
from app.services.node_service import NodeService
from app.services.overlay_service import OverlayService

router = APIRouter(prefix="/nodes", tags=["nodes"])


def _client_ip(request: Request) -> Optional[str]:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    return request.client.host if request.client else None


def get_node_service(db: AsyncSession = Depends(get_db)) -> NodeService:
    return NodeService(NodeRepository(db), EventRepository(db), NodeMetricSampleRepository(db))


def get_node_overlay_service() -> OverlayService:
    return OverlayService()


def get_node_lifecycle_service(
    db: AsyncSession = Depends(get_db),
    overlay: OverlayService = Depends(get_node_overlay_service),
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
    return HTTPException(status_code=400, detail="Node lifecycle mutation failed")


@router.post("/", response_model=NodeRegistrationResponse, status_code=status.HTTP_201_CREATED)
async def register_node(
    node_data: NodeCreate,
    response: Response,
    is_admin_caller: bool = Depends(authenticate_node_registration_caller),
    service: NodeService = Depends(get_node_service),
):
    """Register a new node using enrollment key (unprivileged) or admin credentials."""
    response.headers["Cache-Control"] = "no-store"
    try:
        return await service.register_node(
            node_data,
            allow_privileged_tags=bool(is_admin_caller),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@router.get("/", response_model=List[NodeResponse])
async def list_nodes(
    status_filter: Optional[NodeStatus] = Query(None, alias="status"),
    region: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NodeService = Depends(get_node_service),
):
    return await service.list_nodes(status=status_filter, region=region, limit=limit)


@router.post("/heartbeat", response_model=NodeResponse)
async def process_token_heartbeat(
    request: Request,
    heartbeat: NodeHeartbeatUpdate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NodeService = Depends(get_node_service),
):
    node = await service.process_heartbeat(
        str(principal.node_id),
        heartbeat,
        client_ip=_client_ip(request),
    )
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    return node


@router.get("/self")
async def get_current_node_identity(
    principal: NodePrincipal = Depends(get_node_principal),
):
    if not principal.node_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Node-scoped token required")
    return {"node_id": principal.node_id}


@router.post("/install-result", response_model=NodeResponse)
async def record_install_result(
    result: NodeInstallResult,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NodeService = Depends(get_node_service),
):
    if not principal.node_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Node-scoped token required")
    node = await service.record_install_result(principal.node_id, result)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {principal.node_id} not found")
    return node


@router.get("/eligible/routing", response_model=List[NodeResponse])
async def get_eligible_routing_nodes(
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NodeService = Depends(get_node_service),
):
    return await service.get_eligible_routing_nodes()


@router.get("/{node_id}/token")
async def get_node_token(
    node_id: str,
    response: Response,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NodeService = Depends(get_node_service),
):
    response.headers["Cache-Control"] = "no-store"
    token = await service.get_node_token(node_id)
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Node tokens are shown only at registration or reset",
    )


@router.post("/{node_id}/token")
async def reset_node_token(
    node_id: str,
    response: Response,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NodeService = Depends(get_node_service),
):
    """Regenerate the per-node X-Node-Token."""
    response.headers["Cache-Control"] = "no-store"
    node = await service.get_node(node_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    raw_status = node.status.value if hasattr(node.status, "value") else str(node.status)
    if raw_status == NodeStatus.DISABLED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Disabled node credentials cannot be reset; approve the node first",
        )
    token = await service.reset_node_token(node_id)
    if not token:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return {"status": "success", "token": token}


@router.get("/{node_id}", response_model=NodeResponse)
async def get_node(
    node_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NodeService = Depends(get_node_service),
):
    node = await service.get_node(node_id)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.get("/{node_id}/history", response_model=NodeMetricHistoryResponse)
async def get_node_history(
    node_id: str,
    hours: int = Query(24, ge=1, le=720),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NodeService = Depends(get_node_service),
):
    history = await service.get_metric_history(node_id, hours=hours)
    if history is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return history


@router.patch("/{node_id}", response_model=NodeResponse)
async def update_node(
    node_id: str,
    update_data: NodeUpdate,
    response: Response,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=128)
    ] = None,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NodeService = Depends(get_node_service),
    lifecycle: LifecycleService = Depends(get_node_lifecycle_service),
):
    if update_data.status == NodeStatus.DISABLED:
        try:
            mutation = await lifecycle.mutate_node(
                node_id,
                operation=LifecycleOperation.NODE_DISABLE,
                actor=admin.actor_id,
                idempotency_key=idempotency_key,
            )
            response.headers["X-Lifecycle-Mutation-ID"] = mutation.mutation_id
        except (LifecycleNotFoundError, LifecycleConflictError, LifecycleProviderError) as exc:
            raise _translate_lifecycle_error(exc) from None
    try:
        node = await service.update_node(node_id, update_data)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.patch("/{node_id}/control-policy", response_model=NodeResponse)
async def update_node_control_policy(
    node_id: str,
    policy: NodeControlPolicyUpdate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NodeService = Depends(get_node_service),
):
    payload = policy.model_dump(exclude_none=True, mode="json")
    try:
        node = await service.update_node(node_id, NodeUpdate(**payload))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.delete("/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_node(
    node_id: str,
    response: Response,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=128)
    ] = None,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    lifecycle: LifecycleService = Depends(get_node_lifecycle_service),
):
    try:
        mutation = await lifecycle.mutate_node(
            node_id,
            operation=LifecycleOperation.NODE_DELETE,
            actor=admin.actor_id,
            idempotency_key=idempotency_key,
        )
    except (LifecycleNotFoundError, LifecycleConflictError, LifecycleProviderError) as exc:
        raise _translate_lifecycle_error(exc) from None
    response.headers["X-Lifecycle-Mutation-ID"] = mutation.mutation_id


@router.post("/{node_id}/approve", response_model=NodeResponse)
async def approve_node(
    node_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NodeService = Depends(get_node_service),
    lifecycle: LifecycleService = Depends(get_node_lifecycle_service),
):
    active = await lifecycle.list(node_id=node_id, limit=1)
    if active and active[0].status not in {LifecycleMutationState.COMPLETED}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Node lifecycle mutation {active[0].mutation_id} requires reconciliation",
        )
    node = await service.approve_node(node_id)
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return node


@router.post("/{node_id}/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_node(
    node_id: str,
    response: Response,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=128)
    ] = None,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    lifecycle: LifecycleService = Depends(get_node_lifecycle_service),
):
    try:
        mutation = await lifecycle.mutate_node(
            node_id,
            operation=LifecycleOperation.NODE_REJECT,
            actor=admin.actor_id,
            idempotency_key=idempotency_key,
        )
    except (LifecycleNotFoundError, LifecycleConflictError, LifecycleProviderError) as exc:
        raise _translate_lifecycle_error(exc) from None
    response.headers["X-Lifecycle-Mutation-ID"] = mutation.mutation_id


class AdminProviderCertificateSignRequest(BaseModel):
    csr_pem: str = Field(..., min_length=64, max_length=16384)
    dns_names: list[str] = Field(default_factory=list, max_length=8)


@router.post("/{node_id}/provider-certificate", response_model=ProviderCertificateSignResponse)
async def admin_issue_provider_certificate(
    node_id: str,
    payload: AdminProviderCertificateSignRequest,
    response: Response,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> ProviderCertificateSignResponse:
    """Admin-only CSR signing for any registered provider node (supports optional DNS SANs)."""
    response.headers["Cache-Control"] = "no-store"
    node = await NodeRepository(db).get_by_node_id(node_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    try:
        issued = sign_provider_csr(
            payload.csr_pem,
            node_id=node.node_id,
            registered_ip=str(node.ip_address or ""),
            extra_dns_names=payload.dns_names,
            ca_cert_path=settings.transfer.provider_ca_file,
            ca_key_path=settings.transfer.provider_ca_key_file,
            validity_days=settings.transfer.provider_cert_validity_days,
            allow_non_global_ip=(settings.environment in {"local", "test"}),
        )
    except ProviderCertificateError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from None
    return ProviderCertificateSignResponse(
        node_id=issued.node_id,
        certificate_pem=issued.certificate_pem,
        ca_certificate_pem=issued.ca_certificate_pem,
        san_ips=list(issued.san_ips),
        san_dns=list(issued.san_dns),
        serial_hex=issued.serial_hex,
        not_before=issued.not_before.isoformat(),
        not_after=issued.not_after.isoformat(),
    )


@router.post("/{node_id}/heartbeat", response_model=NodeResponse)
async def process_heartbeat(
    request: Request,
    node_id: str,
    heartbeat: NodeHeartbeatUpdate,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NodeService = Depends(get_node_service),
):
    require_node_access(principal, node_id)
    try:
        node = await service.process_heartbeat(node_id, heartbeat, client_ip=_client_ip(request))
        if not node:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
        return node
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
