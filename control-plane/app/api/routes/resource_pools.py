"""API routes for normalized resource pools and node capabilities."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.data_plane import require_direct_node_credential
from app.core.auth import AdminPrincipal
from app.core.db import get_db
from app.core.principal import NodePrincipal, get_node_principal, require_node_access
from app.core.rbac import (
    PERMISSION_RESOURCE_POOL_READ,
    PERMISSION_RESOURCE_POOL_WRITE,
    require_permissions,
)
from app.models.resource_pool import (
    NodeCapabilityResponse,
    NodeCapabilityUpsert,
    ResourcePoolCreate,
    ResourcePoolMemberResponse,
    ResourcePoolMemberUpsert,
    ResourcePoolResponse,
    ResourcePoolType,
    ResourcePoolUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import (
    NodeCapabilityRepository,
    ResourcePoolMemberRepository,
    ResourcePoolRepository,
)
from app.services.resource_pool_service import (
    NodeNotFoundError,
    NodePoolPolicyError,
    ResourcePoolNotFoundError,
    ResourcePoolService,
)


router = APIRouter(prefix="/resource-pools", tags=["resource-pools"])
capabilities_router = APIRouter(prefix="/nodes", tags=["node-capabilities"])


def get_resource_pool_service(db: AsyncSession = Depends(get_db)) -> ResourcePoolService:
    return ResourcePoolService(
        ResourcePoolRepository(db),
        ResourcePoolMemberRepository(db),
        NodeCapabilityRepository(db),
        NodeRepository(db),
    )


@router.post("/", response_model=ResourcePoolResponse, status_code=status.HTTP_201_CREATED)
async def create_resource_pool(
    payload: ResourcePoolCreate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_WRITE)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Create a compute, storage, egress, relay, or custom resource pool."""
    try:
        return await service.create_pool(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Resource pool conflicts with an existing pool",
        ) from exc


@router.get("/", response_model=list[ResourcePoolResponse])
async def list_resource_pools(
    pool_type: Optional[ResourcePoolType] = None,
    enabled: Optional[bool] = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_READ)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """List resource pools with optional type and enabled filters."""
    return await service.list_pools(
        pool_type=pool_type,
        enabled=enabled,
        limit=limit,
        offset=offset,
    )


@router.get("/{pool_id}", response_model=ResourcePoolResponse)
async def get_resource_pool(
    pool_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_READ)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Get one resource pool by its stable public ID."""
    pool = await service.get_pool(pool_id)
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Resource pool {pool_id} not found",
        )
    return pool


@router.patch("/{pool_id}", response_model=ResourcePoolResponse)
async def update_resource_pool(
    pool_id: str,
    payload: ResourcePoolUpdate,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_WRITE)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Update mutable resource-pool policy and metadata."""
    try:
        pool = await service.update_pool(pool_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Resource pool conflicts with an existing pool",
        ) from exc
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Resource pool {pool_id} not found",
        )
    return pool


@router.delete("/{pool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_resource_pool(
    pool_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_WRITE)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Delete a resource pool and its memberships."""
    if not await service.delete_pool(pool_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Resource pool {pool_id} not found",
        )


@router.get("/{pool_id}/members", response_model=list[ResourcePoolMemberResponse])
async def list_resource_pool_members(
    pool_id: str,
    enabled: Optional[bool] = None,
    limit: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_READ)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """List nodes assigned to a resource pool."""
    try:
        return await service.list_members(
            pool_id,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
    except ResourcePoolNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{pool_id}/members/{node_id}", response_model=ResourcePoolMemberResponse)
async def upsert_resource_pool_member(
    pool_id: str,
    node_id: str,
    payload: ResourcePoolMemberUpsert,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_WRITE)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Idempotently assign a node to a pool or update its allocation policy."""
    try:
        return await service.upsert_member(pool_id, node_id, payload)
    except NodePoolPolicyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ResourcePoolNotFoundError, NodeNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{pool_id}/members/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_resource_pool_member(
    pool_id: str,
    node_id: str,
    _: AdminPrincipal = Depends(require_permissions(PERMISSION_RESOURCE_POOL_WRITE)),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Remove a node from a resource pool without deleting the node."""
    try:
        removed = await service.remove_member(pool_id, node_id)
    except ResourcePoolNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node {node_id} is not a member of resource pool {pool_id}",
        )


@capabilities_router.get("/{node_id}/capabilities", response_model=list[NodeCapabilityResponse])
async def list_node_capabilities(
    node_id: str,
    capability_type: Optional[ResourcePoolType] = None,
    enabled: Optional[bool] = None,
    limit: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    principal: NodePrincipal = Depends(get_node_principal),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """List normalized capabilities for the authenticated node or an administrator."""
    require_node_access(principal, node_id)
    try:
        return await service.list_capabilities(
            node_id,
            capability_type=capability_type,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
    except NodeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@capabilities_router.put(
    "/{node_id}/capabilities/{capability_type}/{capability_key}",
    response_model=NodeCapabilityResponse,
)
async def upsert_node_capability(
    node_id: str,
    capability_type: ResourcePoolType,
    capability_key: str = Path(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
    ),
    payload: NodeCapabilityUpsert = ...,
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Idempotently report one structured capability for the authenticated node."""
    require_node_access(principal, node_id)
    try:
        return await service.upsert_capability(
            node_id,
            capability_type,
            capability_key,
            payload,
        )
    except NodePoolPolicyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except NodeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@capabilities_router.delete(
    "/{node_id}/capabilities/{capability_type}/{capability_key}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_node_capability(
    node_id: str,
    capability_type: ResourcePoolType,
    capability_key: str = Path(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
    ),
    principal: NodePrincipal = Depends(require_direct_node_credential),
    service: ResourcePoolService = Depends(get_resource_pool_service),
):
    """Remove one structured capability owned by the authenticated node."""
    require_node_access(principal, node_id)
    try:
        removed = await service.remove_capability(node_id, capability_type, capability_key)
    except NodeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Capability {capability_type.value}/{capability_key} not found for node {node_id}",
        )
