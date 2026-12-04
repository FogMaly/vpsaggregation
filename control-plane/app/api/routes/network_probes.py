"""Budgeted active network-probe API."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.principal import NodePrincipal
from app.core.rbac import PERMISSION_NETWORK_READ, PERMISSION_NETWORK_WRITE, require_permissions
from app.models.network_probe import (
    NetworkPathExplanationResponse,
    NetworkProbeResultReport,
    NetworkProbeBootstrapCreate,
    NetworkProbeSampleResponse,
    NetworkProbeTaskClaimResponse,
    NetworkProbeTaskCreate,
    NetworkProbeTaskCreatedResponse,
    NetworkProbeTimeSeriesResponse,
)
from app.repositories.network_probe_repo import NetworkProbeRepository
from app.repositories.network_repo import NetworkRepository
from app.repositories.node_repo import NodeRepository
from app.services.network_probe_service import (
    NetworkProbeAuthorization,
    NetworkProbeBudgetExceeded,
    NetworkProbeConflict,
    NetworkProbeNotFound,
    NetworkProbeService,
)


router = APIRouter(prefix="/network/probes", tags=["network-probes"])


def get_network_probe_service(db: AsyncSession = Depends(get_db)) -> NetworkProbeService:
    return NetworkProbeService(
        NetworkProbeRepository(db),
        NetworkRepository(db),
        NodeRepository(db),
    )


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, NetworkProbeNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, NetworkProbeAuthorization):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, NetworkProbeBudgetExceeded):
        return HTTPException(status_code=429, detail=str(exc))
    if isinstance(exc, NetworkProbeConflict):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail="network probe request failed")


@router.post(
    "/tasks",
    response_model=NetworkProbeTaskCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_probe_task(
    payload: NetworkProbeTaskCreate,
    admin: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_WRITE)),
    service: NetworkProbeService = Depends(get_network_probe_service),
):
    try:
        return await service.create_task(payload, actor=admin.actor_id)
    except (NetworkProbeNotFound, NetworkProbeConflict, NetworkProbeBudgetExceeded) as exc:
        raise _error(exc) from None


@router.post(
    "/bootstrap-tasks",
    status_code=status.HTTP_409_CONFLICT,
)
async def create_bootstrap_probe_task(
    payload: NetworkProbeBootstrapCreate,
    _: AdminPrincipal = Depends(
        require_permissions(PERMISSION_NETWORK_WRITE, step_up=True)
    ),
) -> None:
    """Reject the legacy shell-backed probe path; use structured probe tasks."""
    del payload
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Legacy bootstrap probes are disabled; bind the node identity and use /network/probes/tasks",
    )


@router.post(
    "/tasks/claim",
    response_model=NetworkProbeTaskClaimResponse | None,
    responses={204: {"description": "No eligible probe task"}},
)
async def claim_probe_task(
    response: Response,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkProbeService = Depends(get_network_probe_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    task = await service.claim(principal.node_id)
    if task is None:
        response.status_code = status.HTTP_204_NO_CONTENT
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return task


@router.post("/tasks/{task_id}/result", response_model=NetworkProbeSampleResponse)
async def submit_probe_result(
    task_id: str,
    payload: NetworkProbeResultReport,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: NetworkProbeService = Depends(get_network_probe_service),
):
    if principal.is_admin or not principal.node_id:
        raise HTTPException(status_code=403, detail="Node-scoped token required")
    try:
        return await service.submit(principal.node_id, task_id, payload)
    except (NetworkProbeNotFound, NetworkProbeConflict, NetworkProbeAuthorization) as exc:
        raise _error(exc) from None


@router.get("/timeseries", response_model=NetworkProbeTimeSeriesResponse)
async def get_probe_time_series(
    source_node_id: str,
    target_node_id: str,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(500, ge=1, le=5000),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkProbeService = Depends(get_network_probe_service),
):
    try:
        return await service.time_series(
            source_node_id,
            target_node_id,
            since=since,
            until=until,
            limit=limit,
        )
    except (NetworkProbeConflict, NetworkProbeNotFound) as exc:
        raise _error(exc) from None


@router.get("/explanation", response_model=NetworkPathExplanationResponse)
async def get_path_explanation(
    source_node_id: str,
    target_node_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_NETWORK_READ)),
    service: NetworkProbeService = Depends(get_network_probe_service),
):
    try:
        return await service.path_explanation(source_node_id, target_node_id)
    except (NetworkProbeNotFound, NetworkProbeConflict) as exc:
        raise _error(exc) from None
