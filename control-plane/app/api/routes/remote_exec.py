"""
Remote root execution API routes.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.config import settings
from app.core.db import get_db
from app.core.principal import NodePrincipal, require_node_access
from app.core.rbac import PERMISSION_REMOTE_EXEC, require_permissions
from app.models.remote_exec import (
    RemoteExecAgentTask,
    RemoteExecCreate,
    RemoteExecResult,
    RemoteExecTaskResponse,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from app.services.remote_exec_service import (
    NodeRemoteExecDisabledError,
    RemoteExecConflictError,
    RemoteExecService,
)


async def require_remote_exec_enabled() -> None:
    if not settings.remote_exec.enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


router = APIRouter(
    prefix="/nodes",
    tags=["remote-exec"],
    dependencies=[Depends(require_remote_exec_enabled)],
)


def get_remote_exec_service(db: AsyncSession = Depends(get_db)) -> RemoteExecService:
    return RemoteExecService(RemoteExecRepository(db), NodeRepository(db))


async def _resolve_alias(node_id: str, service: RemoteExecService) -> str | None:
    resolver = getattr(service, "resolve_node_alias", None)
    return await resolver(node_id) if resolver else None


async def resolve_exec_node_id(
    principal: NodePrincipal,
    requested_node_id: str,
    service: RemoteExecService,
) -> str:
    canonical_node_id = await _resolve_alias(requested_node_id, service) or requested_node_id
    if principal.is_admin:
        return canonical_node_id
    if principal.can_access(requested_node_id) or principal.can_access(canonical_node_id):
        return canonical_node_id
    principal_node_id = principal.node_id or ""
    principal_canonical_id = await _resolve_alias(principal_node_id, service)
    if principal_canonical_id and principal_canonical_id == canonical_node_id:
        return canonical_node_id
    require_node_access(principal, requested_node_id)
    raise AssertionError("require_node_access must raise for an unauthorized principal")


async def resolve_admin_node_id(node_id: str, service: RemoteExecService) -> str:
    return await _resolve_alias(node_id, service) or node_id


@router.post("/{node_id}/exec", response_model=RemoteExecTaskResponse, status_code=status.HTTP_201_CREATED)
async def create_remote_exec_task(
    node_id: str,
    payload: RemoteExecCreate,
    principal: AdminPrincipal = Depends(require_permissions(PERMISSION_REMOTE_EXEC)),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    canonical_node_id = await resolve_admin_node_id(node_id, service)
    try:
        task = await service.create_task(canonical_node_id, payload, created_by=principal.actor_id)
    except NodeRemoteExecDisabledError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except RemoteExecConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Node {node_id} not found")
    return task


@router.get("/{node_id}/exec", response_model=List[RemoteExecTaskResponse])
async def list_remote_exec_tasks(
    node_id: str,
    limit: int = Query(20, ge=1, le=100),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_REMOTE_EXEC)),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    return await service.list_tasks(await resolve_admin_node_id(node_id, service), limit=limit)


@router.get("/exec/{task_id}", response_model=RemoteExecTaskResponse)
async def get_remote_exec_task(
    task_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_REMOTE_EXEC)),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    task = await service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Exec task {task_id} not found")
    return task


@router.post("/{node_id}/exec/claim", response_model=Optional[RemoteExecAgentTask])
async def claim_remote_exec_task(
    node_id: str,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    canonical_node_id = await resolve_exec_node_id(principal, node_id, service)
    return await service.claim_next(canonical_node_id)


async def _report_result(
    task_id: str,
    payload: RemoteExecResult,
    principal: NodePrincipal,
    service: RemoteExecService,
    expected_node_id: str | None = None,
) -> RemoteExecTaskResponse:
    task = await service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Exec task {task_id} not found")
    owner = await resolve_exec_node_id(principal, task.node_id, service)
    if expected_node_id is not None and expected_node_id != owner:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Exec task {task_id} not found")
    try:
        finished = await service.finish_task(task_id, payload)
    except RemoteExecConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if finished is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="remote execution task is not running")
    return finished


@router.post("/exec/{task_id}/result", response_model=RemoteExecTaskResponse)
async def report_remote_exec_result(
    task_id: str,
    payload: RemoteExecResult,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    return await _report_result(task_id, payload, principal, service)


@router.post("/{node_id}/exec/{task_id}/result", response_model=RemoteExecTaskResponse)
async def report_remote_exec_result_for_node(
    node_id: str,
    task_id: str,
    payload: RemoteExecResult,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: RemoteExecService = Depends(get_remote_exec_service),
):
    expected = await resolve_exec_node_id(principal, node_id, service)
    return await _report_result(task_id, payload, principal, service, expected_node_id=expected)
